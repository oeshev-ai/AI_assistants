"""Bot package constants, ContextVars and shared imports."""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any, Literal

import httpx
import sentry_sdk
import structlog
from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.dispatcher.middlewares.base import BaseMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import BaseStorage
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import SendMessage
from aiogram.methods.base import TelegramMethod
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    MenuButtonCommands,
    Message,
    ReplyKeyboardMarkup,
    TelegramObject,
)
from pydantic import ValidationError
from redis.asyncio import Redis
from sentry_sdk.integrations.aiohttp import AioHttpIntegration
from sentry_sdk.integrations.logging import LoggingIntegration

import app.infra.job_queue as job_queue
from app.bot.telegram_text import TELEGRAM_TEXT_LIMIT, TELEGRAM_TEXT_SAFE
from app.infra.cost_tracker import BudgetExceededError, cost_tracker, set_billing_user
from app.infra.health_server import start_health_server
from app.infra.logging_setup import (
    bind_request_context,
    clear_request_context,
)
from app.infra.metrics import note_active_user, observe_message, start_metrics_server
from app.infra.rate_limiter import rate_limiter
from app.infra.security import security
from app.llm.assist_ai import AssistAIClient, AssistAIConfig
from app.llm.errors import AssistAIError
from app.llm.image_ops import ImageModelScope, image_model_family
from app.llm.models_config import (
    AVAILABLE_IMAGE_MODELS,
    AVAILABLE_TEXT_MODELS,
    AVAILABLE_TTS_MODELS,
    OPENAI_TTS_VOICES,
    model_hint,
)
from app.llm.speechkit_tts import (
    SPEECHKIT_VOICES,
    is_speechkit_tts_model,
    resolve_speechkit_role,
    resolve_speechkit_voice,
    speechkit_roles_for,
)
from app.llm.vision import (
    MAX_IMAGE_SIZE_MB,
    VisionError,
    build_image_content,
    build_multimodal_content,
    download_telegram_file,
    ensure_within_size_limit,
    extract_image_from_message,
    process_pdf,
)
from app.media.media_tools import (
    MediaTurnScope,
    OutboundMedia,
    UserMedia,
    reset_user_media,
    set_user_media,
)
from app.media.media_utils import MediaProcessingError, prepare_audio_for_stt
from app.media.upload_server import (
    is_upload_feature_ready,
    public_upload_url,
    setup_upload_routes,
)
from app.storage.assistant_presets import (
    ASSISTANT_PRESETS,
    AssistantPreset,
    get_preset,
    preset_profile,
    visible_presets,
)
from app.storage.assistant_storage import (
    DEFAULT_ASSISTANT_ID,
    DEFAULT_ASSISTANT_NAME,
    AssistantProfile,
    AssistantStorage,
    AssistantStorageError,
    compose_system_prompt,
    create_assistant_storage,
)
from app.storage.persona_icons import (
    DEFAULT_ICON,
    PERSONA_ICONS,
    normalize_icon,
    persona_label,
)
from app.storage.redis_config import RedisConfig
from app.storage.s3_storage import S3Storage, S3StorageError, get_storage
from app.storage.topic_history import (
    TopicConfig,
    TopicHistoryStorage,
    TopicStorageError,
    create_topic_storage,
)
from app.storage.upload_sessions import (
    UploadMediaKind,
    UploadRequestContext,
    UploadSession,
    UploadSessionStore,
    reset_upload_request_context,
    set_upload_request_context,
)

logger = structlog.get_logger("TelegramBot")

# editMessageText чаще одного раза в секунду на чат упирается в 429.
STREAM_EDIT_INTERVAL = 1.2
# Индикатор typing гаснет через 5 с — обновляем раньше.
STREAM_TYPING_INTERVAL = 4.0
PAGE_SIZE = 10
_VOICE_HELP = (
    "🎚 Озвучка ответа (задаётся в персоне): off — выключена, "
    "auto — только если вы прислали голос, always — всегда."
)
_LIMITS_HELP = (
    "📏 Лимиты\n"
    "• Сообщение — до 4000 символов, промпт картинки — до 3000.\n"
    "• Голосовое — до 10 минут и 20 МБ.\n"
    "• Альбом — до 5 фото и 20 МБ суммарно.\n"
    "• Файл больше ~20 МБ — пришлю одноразовую ссылку на загрузку в облако "
    "(до 512 МБ), затем сам расшифрую.\n"
    "• Картинки: до 15 за раз, запас восстанавливается ~1 каждые 2 мин; "
    "одновременно до 3 на пользователя.\n"
    "• Текст — 10/мин, аудио/видео — 10/час на пользователя."
)


def welcome_text(search_enabled: bool) -> str:
    """Короткое приветствие /start. Память сюда не входит."""
    data = "погоду и курсы валют"
    if search_enabled:
        data = "погоду и курсы валют и ищу в интернете"
    return (
        "Привет! Я AI-персона: отвечаю на вопросы, рисую, делаю короткие видео, "
        f"расшифровываю аудио, озвучиваю, показываю {data}.\n\n"
        "Просто напишите или пришлите файл — я сам пойму, что нужно.\n"
        "Внизу остаются кнопки «Персоны» и «Темы». Настройки — /settings.\n\n"
        "Подробности — /help."
    )


def _memory_help(file_facts_enabled: bool) -> str:
    files = (
        "• Файлы — сохраняются по кнопке под ответом или «Добавить файл»: "
        "PDF, DOCX, текст, расшифровки, фото и сканы."
    )
    if file_facts_enabled:
        files += " Кнопка «Выделить факты» извлекает факты из готового файла."
    return (
        "🧠 Память\n"
        "Запоминаю важное о вас из диалога автоматически. "
        "Память общая для всех персон.\n"
        "Управление: Настройки → Память.\n"
        "• Факты — список, кнопка «Запомни» для явной фразы, "
        "удаление по одному, «Забудь всё».\n"
        f"{files}\n"
        "• Сводка — счётчики, объём, статус очистки.\n"
        "По сохранённым файлам ищу сам, когда вопрос про них."
    )


def _navigation_help(memory_enabled: bool) -> str:
    lines = [
        "🧭 Навигация",
        "Внизу остаются кнопки «Персоны» и «Темы». Настройки — /settings.",
        "🎭 «Персоны» — характер, модель и голос. Каталог готовых — в «Настройках».",
        "💬 «Темы» — отдельные диалоги со своей историей.",
        "⚙️ «Настройки» — параметры персоны.",
    ]
    if memory_enabled:
        lines.append("🧠 «Память» — факты, файлы и сводка (внутри «Настроек»).")
    lines.append("/start — приветствие, /cancel — отменить ввод или ожидающее фото.")
    return "\n".join(lines)


def _limits_help(memory_enabled: bool) -> str:
    if not memory_enabled:
        return _LIMITS_HELP
    from app.infra.settings import get_settings

    settings = get_settings()
    tail = (
        f"• Память: до {settings.memory_files_limit} файлов "
        f"(≤{settings.memory_file_max_mb} МБ каждый), "
        f"до {settings.memory_facts_limit} активных фактов."
    )
    return f"{_LIMITS_HELP}\n{tail}"


def _examples_help(search_enabled: bool, memory_enabled: bool) -> str:
    text = (
        "Попробуйте: «Какая погода в Москве на выходные?» "
        "или «Переведи 200 евро в рубли»"
    )
    if search_enabled:
        text += ", «Найди свежие новости о …»"
    if memory_enabled:
        text += ", «Запомни, что мой проект на Postgres»"
    return text + "."


def help_text(
    memory_enabled: bool,
    search_enabled: bool,
    file_facts_enabled: bool,
) -> str:
    """Справка /help. Выключенный флаг не упоминается вовсе."""
    abilities = [
        "📖 Что я умею",
        "",
        "🗣 Диалог — текст и голосовые. Отвечаю потоком, помню контекст темы. "
        "Если ответ оборвался по длине — напишите „продолжи“.",
        "Длина истории задаётся в настройках персоны; "
        "понижение обрезает старые сообщения.",
        "🎨 Картинки — «нарисуй закат над морем» или фото с подписью «убери фон».",
        "🎬 Видео — короткий ролик по описанию.",
        "🎧 Аудио — пришлите запись, верну расшифровку .txt; ответ могу озвучить.",
        "🌦 Данные — погода, прогноз, качество воздуха, сравнение городов, курсы валют.",
        "📄 Документы — разбираю PDF, DOCX, текст, код, фото и сканы, отвечаю по ним.",
    ]
    if search_enabled:
        abilities.append("🔎 Поиск — ищу в интернете свежие сведения.")
    parts = ["\n".join(abilities)]
    if memory_enabled:
        parts.append(_memory_help(file_facts_enabled))
    parts.append("Команды учить не надо: я сам выбираю нужное действие.")
    parts.append(_navigation_help(memory_enabled))
    parts.append(_VOICE_HELP)
    parts.append(_limits_help(memory_enabled))
    parts.append(_examples_help(search_enabled, memory_enabled))
    return "\n\n".join(parts)


InputKind = Literal["text", "voice"]
MAX_VOICE_DURATION_SECONDS = 600
MAX_VOICE_SIZE_MB = 20
MAX_MEDIA_SIZE_MB = 20  # лимит Telegram Bot API getFile
SHOW_RECOGNIZED_TEXT = True
VOICE_RECOGNIZED_PREVIEW_LIMIT = 500
TTS_MAX_CHARS = 3500
TTS_VOICES: tuple[str, ...] = OPENAI_TTS_VOICES
_MENU_ASSISTANTS = "Персоны"
_MENU_TOPICS = "Темы"
_OPENAI_IMAGE_SIZES: tuple[str, ...] = ("1024x1024", "1024x1792", "1792x1024")
_TIER_IMAGE_SIZES: tuple[str, ...] = ("1K", "2K")
_BANANA_IMAGE_SIZES: tuple[str, ...] = ("1K", "2K", "4K")
_ASPECT_IMAGE_SIZES: tuple[str, ...] = ("1:1", "16:9", "9:16")
IMAGE_SIZES: tuple[str, ...] = (
    *_OPENAI_IMAGE_SIZES,
    *_TIER_IMAGE_SIZES,
    *_BANANA_IMAGE_SIZES,
    *_ASPECT_IMAGE_SIZES,
)
_FLOW_KEYS = (
    "flow_name",
    "flow_id",
    "flow_prompt",
    "flow_edit_id",
    "flow_text_model",
    "flow_image_model",
    "flow_topic_id",
    "flow_topic_name",
    "flow_assistant_id",
    "flow_icon",
    "flow_preset_id",
    "flow_photo_id",
    "image_model",
    "image_size",
)
_SCREEN_ASSISTANTS = "screen_assistants"
_SCREEN_TOPICS = "screen_topics"
_SCREEN_SETTINGS = "screen_settings"
_SCREEN_PICKER = "screen_picker"
_SCREEN_PRESETS = "screen_presets"
_SCREEN_MEMORY = "screen_memory"
_MENU_ANCHOR = "menu_anchor"
_CHROME = "chrome_ids"
_CHROME_BUCKET: ContextVar[list[int] | None] = ContextVar("chrome_bucket", default=None)
_KEEP_OUTGOING: ContextVar[bool] = ContextVar("keep_outgoing", default=False)
_SCREEN_KEYS = (
    _SCREEN_ASSISTANTS,
    _SCREEN_TOPICS,
    _SCREEN_SETTINGS,
    _SCREEN_PICKER,
    _SCREEN_PRESETS,
    _SCREEN_MEMORY,
)
_VOICE_MODE_LABELS: dict[str, str] = {
    "off": "выкл",
    "auto": "авто",
    "always": "всегда",
}
MSG_UNAVAILABLE = "⚠️ Сервис временно недоступен. Попробуйте позже."
MSG_TIMEOUT = "⚠️ Превышено время ожидания."
MSG_INTERNAL = "❌ Произошла внутренняя ошибка."
MSG_UPLOAD_PROCESS_FAILED = "Не удалось обработать загруженный файл."
MSG_HISTORY = "⚠️ Временные проблемы с историей диалога. Попробуйте позже."
MSG_PROFILE = "⚠️ Не удалось прочитать профиль персоны. Попробуйте позже."


from app.bot.states import (
    EditAssistantSG,
    MemoryFileSG,
    NewAssistantSG,
    NewTopicSG,
    RememberSG,
    RenameTopicSG,
)

# Include private screen/menu keys so consumers can import them explicitly.
__all__ = [name for name in globals() if not name.startswith("__")]
