"""Тексты и кнопка демо-доступа. Общие для отказа, выдачи и истечения."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.bot.constants import (
    _MENU_ASSISTANTS,
    _MENU_TOPICS,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from app.infra.demo_pass import DEMO_REQUEST_CALLBACK, PassState
from app.infra.settings import get_settings

# Публичные подписи: тесты v1 читают их отсюда, реестр — в demo_policy.
MENU_ASSISTANTS = _MENU_ASSISTANTS
MENU_TOPICS = _MENU_TOPICS

AUTHOR_CONTACT = "@OEShevchenko"
DEMO_MEDIA_DENIED = "В демо медиа не обрабатываются. Можно продолжить текстом."
DEMO_MEMORY_DENIED = "В демо память недоступна: факты и файлы не сохраняются."
DEMO_PERSONA_DENIED = "В демо персона фиксирована, модели и каталог менять нельзя."
DEMO_TOPIC_DENIED = "В демо одна тема, новые создавать нельзя."
DEMO_SETTINGS_TEXT = (
    "Демо-доступ: настройки только для чтения.\n"
    "Персона фиксирована, медиа и память выключены, история короче обычной."
)


def demo_request_markup(*, offer_button: bool) -> InlineKeyboardMarkup | None:
    if not offer_button:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Демо-доступ",
                    callback_data=DEMO_REQUEST_CALLBACK,
                )
            ]
        ]
    )


def _until_clock(expires_in: int) -> str:
    when = datetime.now(UTC) + timedelta(seconds=max(0, expires_in))
    return when.strftime("%H:%M UTC")


def demo_rules_text() -> str:
    settings = get_settings()
    minutes = max(1, settings.demo_pass_ttl_seconds // 60)
    quota = settings.demo_llm_messages
    if quota <= 0:
        chat = "чат показывает готовый пример без вызова модели"
    else:
        chat = f"платных ответов модели: {quota}"
    return (
        f"Демо открыто на {minutes} мин: экраны можно смотреть, {chat}. "
        "Медиа не обрабатываются, запись в память выключена."
    )


def demo_granted_text(state: PassState | None) -> str:
    rules = demo_rules_text()
    if state is None:
        return rules
    return (
        f"{rules}\n"
        f"Осталось {state.messages_left} сообщ., до {_until_clock(state.expires_in)}."
    )


def demo_active_text(state: PassState) -> str:
    return (
        f"Доступ уже открыт: осталось {state.messages_left} сообщ., "
        f"до {_until_clock(state.expires_in)}."
    )


def demo_allowlist_text() -> str:
    return "У вас полный доступ, демо не требуется."


def demo_cooldown_text() -> str:
    return (
        "Повторная заявка будет доступна позже, не раньше чем через сутки.\n"
        f"Автор: {AUTHOR_CONTACT}"
    )


def demo_cap_text() -> str:
    return f"Демо сегодня перегружено. Напишите автору: {AUTHOR_CONTACT}"


def demo_unavailable_text() -> str:
    return f"Демо сейчас недоступно. Напишите автору: {AUTHOR_CONTACT}"


def demo_refusal_text(
    *,
    reason: str,
    remaining: int | None,
    cooldown: bool,
) -> str:
    """Отказ постороннему. Закрытость здесь — граница расхода и данных."""
    if reason == "exhausted":
        head = "Демо-сообщения закончились."
    elif reason == "expired":
        head = "Срок демо-доступа истёк."
    else:
        head = (
            "Бот закрытый: доступ только у авторизованных пользователей. "
            "Так расход и данные остаются под контролем."
        )
    lines = [head]
    if remaining is not None and remaining > 0:
        lines.append(f"Осталось сообщений: {remaining}.")
    if cooldown:
        lines.append("Повторная заявка на демо — позже, в пределах суток.")
    elif get_settings().demo_pass_enabled:
        lines.append("Можно запросить короткий демо-доступ кнопкой ниже.")
    lines.append(f"Автор: {AUTHOR_CONTACT}")
    return "\n".join(lines)


def demo_status_suffix(messages_left: int) -> str:
    return f"демо: осталось {messages_left} сообщ."
