"""Витрина демо-тура: fixture-тексты без вызова провайдера."""

from __future__ import annotations

from pathlib import Path

from app.bot.constants import (
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from app.bot.screens.assistants import _assistants_text
from app.bot.screens.demo_pass import AUTHOR_CONTACT
from app.infra.demo_pass import DEMO_REQUEST_CALLBACK
from app.infra.demo_sandbox import SANDBOX_HISTORY
from app.storage.assistant_presets import (
    ASSISTANT_PRESETS,
    AssistantPreset,
    preset_profile,
)
from app.storage.assistant_storage import AssistantProfile

DEMO_BANNER = "ДЕМО · просмотр без изменений"

FIXTURE_MEMORY_FACTS = (
    "Любит короткие ответы.",
    "Часовой пояс — UTC+7.",
    "Пишет по-русски.",
)
FIXTURE_MEMORY_STATS = {
    "active": 3,
    "superseded": 1,
    "files_ready": 1,
    "size_bytes": 2048,
    "chunks": 2,
}

FULL_VERSION_LINES = (
    "Выбрать или создать персону",
    "Создать, переименовать и удалить тему",
    "Сменить модель, голос, размер картинки и длину истории",
    "Запомнить факт, загрузить файл, очистить память",
    "Разобрать фото, голос, видео и документы",
    "Получить ответ модели, а не готовый пример",
)


def with_demo_banner(text: str) -> str:
    body = text or ""
    if body.startswith(DEMO_BANNER):
        return body
    return f"{DEMO_BANNER}\n\n{body}"


def fixture_dialog(preset: AssistantPreset) -> str:
    return (
        f"{preset.name}: {preset.summary}\n\n"
        f"— Чем ты полезен?\n"
        f"— {preset.summary}.\n"
        f"— Можно сохранить это как мою персону?\n"
        f"— В полной версии — да. В демо карточка только для просмотра."
    )


def fixture_chat_reply(user_text: str) -> str:
    snippet = (user_text or "").strip()
    if len(snippet) > 80:
        snippet = snippet[:77] + "…"
    asked = f"Вы написали: «{snippet}».\n\n" if snippet else ""
    return (
        f"{asked}"
        "Это готовый пример ответа, не вызов модели.\n"
        "В полной версии ответ генерирует модель.\n"
        f"Автор: {AUTHOR_CONTACT}"
    )


def fixture_topic_history(topic_id: str) -> str:
    rows = SANDBOX_HISTORY.get(topic_id) or SANDBOX_HISTORY["demo-general"]
    lines = ["История темы:"]
    for item in rows:
        who = "Вы" if item["role"] == "user" else "Бот"
        lines.append(f"{who}: {item['content']}")
    return "\n".join(lines)


def media_showcase_text() -> str:
    return (
        "В демо бот не создаёт картинки и не разбирает фото, голос и видео.\n\n"
        "Ниже готовый пример персоны «Художник»: иллюстрация к запросу, "
        "без вызова модели.\n"
        "Если прислать документ, демо покажет готовый пример разбора "
        "от «Аналитика документов».\n\n"
        f"Полная версия — {AUTHOR_CONTACT}"
    )


def media_document_showcase_text(filename: str = "") -> str:
    shown = " ".join((filename or "").split())[:80] or "document.pdf"
    return (
        "В демо документы не разбираются и в память не сохраняются.\n\n"
        f"Пример «Аналитик документов» по файлу «{shown}»:\n"
        "• Документ похож на короткий отчёт: есть заголовок, дата и три раздела.\n"
        "• Главная цифра: план 120, факт 96, отклонение −20%.\n"
        "• В тексте нет подписи ответственного — это стоит уточнить.\n"
        "• Дальше в полной версии можно задать вопросы по этому файлу.\n\n"
        "Это готовый учебный разбор, без чтения вашего файла.\n\n"
        f"Полная версия — {AUTHOR_CONTACT}"
    )


def memory_home_text() -> str:
    facts = "\n".join(f"• {item}" for item in FIXTURE_MEMORY_FACTS)
    return (
        "Память в демо показана на готовых примерах.\n\n"
        f"{facts}\n\n"
        "Запись, файлы и очистка в полной версии."
    )


def memory_stats_text() -> str:
    stats = FIXTURE_MEMORY_STATS
    return (
        "Сводка памяти (пример):\n"
        f"Факты: {stats['active']} активных, {stats['superseded']} замещённых.\n"
        f"Файлы: {stats['files_ready']} готовый, {stats['size_bytes']} байт, "
        f"{stats['chunks']} фрагмента."
    )


def full_version_text() -> str:
    blocked = "\n".join(f"• {item}" for item in FULL_VERSION_LINES)
    return (
        "Полная версия снимает ограничения тура:\n"
        f"{blocked}\n\n"
        f"Написать автору: {AUTHOR_CONTACT}"
    )


def contact_markup(*, offer_full: bool = True) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if offer_full:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Полная версия",
                    callback_data="demo:full",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="Написать автору",
                url="https://t.me/OEShevchenko",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def tour_entry_markup(*, offer_demo: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if offer_demo:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Демо-доступ",
                    callback_data=DEMO_REQUEST_CALLBACK,
                )
            ]
        )
    rows.extend(contact_markup().inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=rows)


_SHOWCASE_JPEG = (
    Path(__file__).resolve().parents[3] / "docs" / "screenshots" / "sample_artist.jpg"
)


def media_showcase_photo() -> FSInputFile | None:
    if not _SHOWCASE_JPEG.is_file() or _SHOWCASE_JPEG.stat().st_size > 200_000:
        return None
    return FSInputFile(_SHOWCASE_JPEG, filename="sample_artist.jpg")


def preset_by_id(preset_id: str) -> AssistantPreset | None:
    for preset in ASSISTANT_PRESETS:
        if preset.id == preset_id:
            return preset
    return None


def demo_catalog_profiles() -> list[AssistantProfile]:
    profiles: list[AssistantProfile] = []
    for preset in ASSISTANT_PRESETS:
        profile = preset_profile(preset, ())
        profiles.append(profile.model_copy(update={"id": preset.id}))
    return profiles


def demo_assistants_markup(
    active_id: str, page: int = 0
) -> tuple[str, InlineKeyboardMarkup]:
    """Список каталога: карточка — preset:view, не asst:use."""
    from app.bot import models as M
    from app.bot.constants import PAGE_SIZE, persona_label

    profiles = demo_catalog_profiles()
    current, total = M._page_bounds(len(profiles), page)
    chunk = profiles[current * PAGE_SIZE : (current + 1) * PAGE_SIZE]
    rows: list[list[InlineKeyboardButton]] = []
    for profile in chunk:
        mark = "✅ " if profile.id == active_id else ""
        rows.append(
            [
                InlineKeyboardButton(
                    text=M._clip_label(mark, persona_label(profile.name, profile.icon)),
                    callback_data=f"preset:view:{profile.id}",
                )
            ]
        )
    pager = M._pager_row(current, total, "asst_page")
    if pager is not None:
        rows.append(pager)
    rows.append(
        [
            InlineKeyboardButton(
                text="Готово", callback_data="asst:done", style="success"
            )
        ]
    )
    return _assistants_text(profiles, active_id, page), InlineKeyboardMarkup(
        inline_keyboard=rows
    )
