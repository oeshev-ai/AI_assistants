"""Иконки персон для кнопок и заголовков."""

from __future__ import annotations

PERSONA_ICONS: tuple[str, ...] = (
    "🧓",
    "🧑\u200d💻",
    "✍️",
    "🤵",
    "🧑\u200d🎓",
    "🌍",
    "🧑\u200d🎨",
    "⚡️",
    "🕵️",
    "🧙",
    "🧑🏼\u200d💼",
    "👨\u200d🏫",
    "👨\u200d⚕️",
    "🧑\u200d⚖️",
    "🧑\u200d🍳",
    "🥷",
    "🧑\u200d✈️",
    "🦸",
    "🧑\u200d🎤",
    "🧑\u200d🔧",
)
DEFAULT_ICON = PERSONA_ICONS[0]


def normalize_icon(raw: str | None) -> str:
    """Пустое или неизвестное значение заменяется на первую иконку набора."""
    cleaned = (raw or "").strip()
    if cleaned in PERSONA_ICONS:
        return cleaned
    return DEFAULT_ICON


def persona_label(name: str, icon: str | None) -> str:
    """Строка для кнопок и заголовков: иконка и имя."""
    return f"{normalize_icon(icon)} {name.strip()}".strip()
