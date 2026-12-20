"""Выдача demo pass по кнопке. user_id берётся из события, не из payload."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import structlog
from aiogram.types import CallbackQuery, Message, User

from app.bot.constants import AssistantStorage, FSMContext, TopicHistoryStorage
from app.bot.screens.demo_pass import (
    demo_active_text,
    demo_allowlist_text,
    demo_cap_text,
    demo_cooldown_text,
    demo_granted_text,
    demo_unavailable_text,
)
from app.infra.access import is_user_allowed, parse_allowed_user_ids
from app.infra.demo_pass import (
    demo_pass_enabled,
    demo_pass_store,
    reset_demo_actor,
    reset_demo_mode,
    set_demo_actor,
    set_demo_mode,
)
from app.infra.metrics import note_demo_pass_denied, note_demo_pass_issued
from app.infra.settings import get_settings

logger = structlog.get_logger("bot.demo_pass")

_LEAD_TIMEOUT_SECONDS = 5.0
_lead_tasks: set[asyncio.Task[None]] = set()


def _username_of(user: User | None) -> str:
    if user is None:
        return ""
    return (user.username or "").strip()


async def on_demo_full(query: CallbackQuery) -> None:
    """Экран «что снимает полная версия». Доступен и без pass."""
    from app.bot.screens.demo_fixtures import (
        contact_markup,
        full_version_text,
        with_demo_banner,
    )

    await query.answer()
    if query.message is None:
        return
    text = full_version_text()
    from app.infra.demo_pass import is_demo_user

    if is_demo_user():
        text = with_demo_banner(text)
    await query.message.answer(text, reply_markup=contact_markup(offer_full=False))


async def _attach_demo_menu(
    query: CallbackQuery,
    user_id: int,
    state: FSMContext | None,
    assistant_storage: AssistantStorage | None,
    topic_storage: TopicHistoryStorage | None,
) -> None:
    """Ставит нижние «Персоны»/«Темы»: до pass их у постороннего не было."""
    message = query.message
    if (
        not isinstance(message, Message)
        or state is None
        or assistant_storage is None
        or topic_storage is None
    ):
        return
    from app.bot import runtime as R

    mode = set_demo_mode(True)
    actor = set_demo_actor(user_id)
    try:
        menu = await R._menu_for(message.chat.id, assistant_storage, topic_storage)
        await R._apply_reply_menu(message, menu, state)
    finally:
        reset_demo_actor(actor)
        reset_demo_mode(mode)


async def on_demo_pass_request(
    query: CallbackQuery,
    state: FSMContext | None = None,
    assistant_storage: AssistantStorage | None = None,
    topic_storage: TopicHistoryStorage | None = None,
) -> None:
    """Кнопка «Демо-доступ». Allowlist-пользователю pass не выдаётся."""
    user = query.from_user
    user_id = user.id if user is not None else None
    if user_id is None:
        await query.answer()
        return
    if not demo_pass_enabled():
        await query.answer("Демо-доступ выключен.", show_alert=True)
        return
    allowed = parse_allowed_user_ids()
    if allowed and is_user_allowed(user_id, allowed):
        await query.answer()
        if query.message is not None:
            await query.message.answer(demo_allowlist_text())
        return

    result = await demo_pass_store.issue(user_id)
    if result == "ok":
        note_demo_pass_issued()
        logger.info("demo_pass_issued", platform="telegram")
        pass_state = await demo_pass_store.state(user_id)
        await query.answer()
        if query.message is not None:
            from app.bot.screens.demo_fixtures import tour_entry_markup

            await query.message.answer(
                demo_granted_text(pass_state),
                reply_markup=tour_entry_markup(offer_demo=False),
            )
            await _attach_demo_menu(
                query, user_id, state, assistant_storage, topic_storage
            )
        _schedule_lead(query, user_id, user)
        return

    note_demo_pass_denied(result)
    logger.info("demo_pass_denied", reason=result)
    if result == "active":
        pass_state = await demo_pass_store.state(user_id)
        text = (
            demo_active_text(pass_state)
            if pass_state is not None
            else demo_unavailable_text()
        )
    elif result == "cooldown":
        text = demo_cooldown_text()
    elif result == "global_cap":
        text = demo_cap_text()
    else:
        text = demo_unavailable_text()
    await query.answer()
    if query.message is not None:
        from app.bot.screens.demo_fixtures import tour_entry_markup

        await query.message.answer(
            text, reply_markup=tour_entry_markup(offer_demo=False)
        )


def _schedule_lead(query: CallbackQuery, user_id: int, user: User | None) -> None:
    """Лид уходит в фон: таймаут отправки не держит callback."""
    task = asyncio.create_task(_notify_lead(query, user_id, user))
    _lead_tasks.add(task)
    task.add_done_callback(_lead_tasks.discard)


async def flush_lead_tasks() -> None:
    """Дождаться фоновых лидов. Нужен тестам и аккуратному shutdown."""
    pending = list(_lead_tasks)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


async def _notify_lead(query: CallbackQuery, user_id: int, user: User | None) -> None:
    """Лид админу. Сбой не роняет выдачу и не ретраится."""
    chat_id = get_settings().demo_lead_notify_chat_id
    if chat_id is None:
        return
    bot = query.bot
    if bot is None:
        logger.warning("demo_lead_notify_failed", reason="no_bot")
        return
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    username = _username_of(user)
    handle = f"@{username}" if username else "без username"
    text = (
        "Демо-доступ выдан\n"
        f"id: {user_id}\n"
        f"username: {handle}\n"
        "площадка: telegram\n"
        f"время: {stamp}"
    )
    try:
        await asyncio.wait_for(
            bot.send_message(chat_id, text),
            timeout=_LEAD_TIMEOUT_SECONDS,
        )
    except Exception:
        logger.warning("demo_lead_notify_failed")
