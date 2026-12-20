"""Единственный реестр демо-тура: callback и reply-кнопки.

Неизвестное действие — write и блок. Новые кнопки попадают в тур
только после явной пометки read.
"""

from __future__ import annotations

from typing import Literal

from app.bot.constants import _MENU_ASSISTANTS, _MENU_TOPICS
from app.infra.demo_pass import DEMO_REQUEST_CALLBACK

AUTHOR_CONTACT = "@OEShevchenko"

ActionKind = Literal["read", "write"]
ReplyKind = Literal["read", "write", "chat"]

# Публичные подписи нижнего меню. Middleware и тесты берут их отсюда.
MENU_ASSISTANTS = _MENU_ASSISTANTS
MENU_TOPICS = _MENU_TOPICS
_LEGACY_ASSISTANTS = "Ассистенты"

READ_CALLBACKS = frozenset(
    {
        DEMO_REQUEST_CALLBACK,
        "settings:open",
        "settings:close",
        "settings:persona",
        "asst:done",
        "preset:list",
        "topic:done",
        "set_text_menu",
        "set_image_menu",
        "video_menu",
        "voice_menu",
        "asst_icon_menu",
        "menu:memory",
        "mem:home",
        "mem:settings",
        "mem:list",
        "mem:done",
        "mem:tab:files",
        "mem:tab:facts",
        "mem:tab:stats",
        "mem:facts:cancel",
        "mem:file:cancel",
        "mem:remember:cancel",
        "topic:list",
        "demo:full",
    }
)

READ_PREFIXES = (
    "asst_page:",
    "preset_page:",
    "preset:view:",
    "topic_page:",
    "topic:list:",
    "topic:use:",
    "history_menu:",
    "picker:done",
    "mem:page:",
    "mem:fpage:",
    "mem:tab:",
)

_WRITE_EFFECTS: tuple[tuple[str, str], ...] = (
    ("asst:use:", "выбранная персона станет активной"),
    ("asst:new", "появится новая персона"),
    ("asst:del", "персона будет удалена"),
    ("asst_rename:", "имя персоны изменится"),
    ("asst_edit:", "промпт персоны изменится"),
    ("asst_icon", "иконка персоны изменится"),
    ("preset:apply:", "пресет сохранится как ваша персона"),
    ("preset:edit:", "пресет откроется для правки"),
    ("topic:new", "появится новая тема"),
    ("topic:rename:", "тема будет переименована"),
    ("topic_del", "тема будет удалена"),
    ("set_text:", "сменится текстовая модель"),
    ("set_image:", "сменится модель картинок"),
    ("set_size:", "сменится размер картинки"),
    ("set_bg:", "сменится фон картинки"),
    ("set_file:", "сменится способ отдачи файла"),
    ("set_history:", "сменится длина истории"),
    ("set_tts:", "сменится модель озвучки"),
    ("set_icon:", "сменится иконка"),
    ("voice_", "сменятся голосовые настройки"),
    ("video:", "сменятся параметры ролика"),
    ("mem:remember", "факт запишется в память"),
    ("mem:forget", "память будет очищена"),
    ("mem:file", "файл попадёт в память"),
    ("mem:facts", "из файла выделятся факты"),
    ("mem:del", "факт будет удалён"),
    ("mem:askdel", "факт будет удалён"),
    ("mem:fdel", "файл будет удалён"),
    ("mem:askfdel", "файл будет удалён"),
    ("mem:save", "черновик сохранится в память"),
    ("upload:cancel:", "загрузка будет отменена"),
)


def classify_callback(data: str) -> ActionKind:
    """read — навигация. Всё остальное, включая пустую строку, — write."""
    payload = (data or "").strip()
    if not payload:
        return "write"
    if payload in READ_CALLBACKS:
        return "read"
    if payload.startswith(READ_PREFIXES):
        return "read"
    return "write"


def classify_reply(text: str) -> ReplyKind:
    """Кнопки персон и тем — read. Память — write. Остальной текст — чат."""
    stripped = (text or "").strip()
    if stripped.startswith("/remember"):
        return "write"
    if stripped == "/memory" or stripped.startswith("/memory "):
        return "read"
    for label in (MENU_ASSISTANTS, MENU_TOPICS, _LEGACY_ASSISTANTS):
        if stripped.startswith((f"{label} [", f"{label} (")):
            return "read"
    return "chat"


def write_denial_text(data: str) -> str:
    """Alert на write: экран не меняется, storage не вызывается."""
    payload = data or ""
    effect = "это действие меняет настройки или данные"
    for prefix, described in _WRITE_EFFECTS:
        if payload == prefix or payload.startswith(prefix):
            effect = described
            break
    return (
        "Демо-режим: действие меняет настройки. "
        f"В полной версии: {effect}. "
        f"Хотите так же — {AUTHOR_CONTACT}"
    )


def memory_denial_text() -> str:
    return write_denial_text("mem:remember")


# Метки Prometheus только из этого набора: неизвестный callback → "other".
BLOCKED_METRIC_LABELS = frozenset(
    {prefix.rstrip(":") for prefix, _effect in _WRITE_EFFECTS}
    | {"other", "media", "memory"}
)


def blocked_metric_label(data: str) -> str:
    """Совпавший write-префикс или ``other``. Сырой callback в метрику не идёт."""
    payload = data or ""
    for prefix, _effect in _WRITE_EFFECTS:
        if payload == prefix or payload.startswith(prefix):
            return prefix.rstrip(":")
    return "other"
