"""Bot-level middlewares (access control)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.bot.screens.demo_pass import (
    DEMO_MEDIA_DENIED,
    DEMO_MEMORY_DENIED,
    DEMO_PERSONA_DENIED,
    DEMO_TOPIC_DENIED,
    MENU_ASSISTANTS,
    MENU_TOPICS,
    demo_refusal_text,
    demo_request_markup,
)
from app.infra.access import is_user_allowed
from app.infra.demo_pass import (
    DEMO_REQUEST_CALLBACK,
    demo_pass_enabled,
    demo_pass_store,
    reset_demo_mode,
    set_demo_mode,
)
from app.infra.metrics import note_demo_pass_denied

logger = structlog.get_logger("bot.middleware")

_DENIED_TEXT = "Бот доступен только авторизованным пользователям."

_MEDIA_ATTRS = (
    "photo",
    "voice",
    "audio",
    "video",
    "video_note",
    "document",
    "animation",
    "sticker",
)

_MEMORY_PREFIXES = ("mem:", "menu:memory")
_PERSONA_PREFIXES = (
    "asst",
    "preset",
    "settings:persona",
    "set_",
    "video:",
    "video_menu",
    "voice_",
    "picker:",
    "history_menu",
    "set_history",
)
_TOPIC_MUTATE_PREFIXES = (
    "topic:new",
    "topic:rename",
    "topic:del",
    "topic:use",
    "topic_del",
)


def _user_id_of(event: TelegramObject, data: dict[str, Any]) -> int | None:
    user = data.get("event_from_user")
    user_id = getattr(user, "id", None) if user is not None else None
    if user_id is not None:
        return int(user_id)
    if isinstance(event, Message) and event.from_user is not None:
        return event.from_user.id
    if isinstance(event, CallbackQuery) and event.from_user is not None:
        return event.from_user.id
    return None


def _is_demo_request(event: TelegramObject) -> bool:
    return (
        isinstance(event, CallbackQuery) and (event.data or "") == DEMO_REQUEST_CALLBACK
    )


def _message_is_media(message: Message) -> bool:
    return any(getattr(message, name, None) for name in _MEDIA_ATTRS)


def _demo_callback_denial(data: str) -> str | None:
    if data == DEMO_REQUEST_CALLBACK:
        return None
    if data in {"settings:open", "settings:close"}:
        return None
    if data.startswith(_MEMORY_PREFIXES) or data == "menu:memory":
        return DEMO_MEMORY_DENIED
    if data.startswith(_TOPIC_MUTATE_PREFIXES):
        return DEMO_TOPIC_DENIED
    if data.startswith(_PERSONA_PREFIXES):
        return DEMO_PERSONA_DENIED
    if data.startswith(("topic:", "topic_page:", "asst_page:", "preset_page:")):
        return DEMO_PERSONA_DENIED if "asst" in data or "preset" in data else None
    return None


class AllowlistMiddleware(BaseMiddleware):
    """Drop updates from users not in ``TELEGRAM_ALLOWED_USER_IDS``.

    Empty allowlist → everyone is allowed (local/dev default).
    When demo pass is on, a live ``demo:pass:{id}`` is an extra path.
    """

    def __init__(self, allowed_ids: frozenset[int]) -> None:
        self._allowed = allowed_ids

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        token = set_demo_mode(False)
        data["is_demo"] = False
        try:
            return await self._dispatch(handler, event, data)
        finally:
            reset_demo_mode(token)

    async def _dispatch(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not self._allowed:
            return await handler(event, data)

        user_id = _user_id_of(event, data)
        if is_user_allowed(user_id, self._allowed):
            return await handler(event, data)

        if demo_pass_enabled() and _is_demo_request(event):
            return await handler(event, data)

        has_pass = False
        if demo_pass_enabled() and user_id is not None:
            has_pass = await demo_pass_store.has_pass(user_id)
            if has_pass:
                state = await demo_pass_store.state(user_id)
                if state is not None:
                    data["is_demo"] = True
                    set_demo_mode(True)
                    return await handler(event, data)

        logger.warning("allowlist_denied", user_id=user_id)
        await self._deny(event, user_id, has_pass=has_pass)
        return None

    async def _deny(
        self,
        event: TelegramObject,
        user_id: int | None,
        *,
        has_pass: bool = False,
    ) -> None:
        if not demo_pass_enabled():
            await self._deny_legacy(event)
            return
        cooldown = False
        remaining = None
        reason = "no_pass"
        if user_id is not None:
            cooldown = await demo_pass_store.cooldown_active(user_id)
            if has_pass:
                state = await demo_pass_store.state(user_id)
                if state is not None:
                    remaining = state.messages_left
                    if state.messages_left <= 0:
                        reason = "exhausted"
                elif cooldown:
                    reason = "expired"
            elif cooldown:
                reason = "expired"
        note_demo_pass_denied(reason)
        text = demo_refusal_text(reason=reason, remaining=remaining, cooldown=cooldown)
        markup = demo_request_markup(offer_button=not cooldown)
        if isinstance(event, Message):
            try:
                await event.answer(text, reply_markup=markup)
            except Exception:
                logger.exception("allowlist_deny_reply_failed")
        elif isinstance(event, CallbackQuery):
            try:
                await event.answer(text, show_alert=True)
                if event.message is not None and hasattr(event.message, "answer"):
                    await event.message.answer(text, reply_markup=markup)
            except Exception:
                logger.exception("allowlist_deny_callback_failed")

    async def _deny_legacy(self, event: TelegramObject) -> None:
        if isinstance(event, Message):
            try:
                await event.answer(_DENIED_TEXT)
            except Exception:
                logger.exception("allowlist_deny_reply_failed")
        elif isinstance(event, CallbackQuery):
            try:
                await event.answer(_DENIED_TEXT, show_alert=True)
            except Exception:
                logger.exception("allowlist_deny_callback_failed")


async def reject_demo_media(message: Message) -> bool:
    """True — демо-пользователю отказано, платный разбор не начинать."""
    from app.infra.demo_pass import is_demo_user

    if not is_demo_user():
        return False
    try:
        await message.answer(DEMO_MEDIA_DENIED)
    except Exception:
        logger.exception("demo_media_deny_failed")
    return True


class DemoLimitMiddleware(BaseMiddleware):
    """Режет медиа, память и смену персоны у демо-пользователя до хендлера."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not data.get("is_demo"):
            return await handler(event, data)
        if isinstance(event, Message):
            if _message_is_media(event):
                try:
                    await event.answer(DEMO_MEDIA_DENIED)
                except Exception:
                    logger.exception("demo_media_deny_failed")
                return None
            text = (event.text or "").strip()
            if text.startswith((f"{MENU_ASSISTANTS} [", f"{MENU_ASSISTANTS} (")):
                try:
                    await event.answer(DEMO_PERSONA_DENIED)
                except Exception:
                    logger.exception("demo_persona_deny_failed")
                return None
            if text.startswith((f"{MENU_TOPICS} [", f"{MENU_TOPICS} (")):
                try:
                    await event.answer(DEMO_TOPIC_DENIED)
                except Exception:
                    logger.exception("demo_topic_deny_failed")
                return None
            if text.startswith("/memory") or text.startswith("/remember"):
                try:
                    await event.answer(DEMO_MEMORY_DENIED)
                except Exception:
                    logger.exception("demo_memory_deny_failed")
                return None
        elif isinstance(event, CallbackQuery):
            denial = _demo_callback_denial(event.data or "")
            if denial is not None:
                try:
                    await event.answer(denial, show_alert=True)
                except Exception:
                    logger.exception("demo_callback_deny_failed")
                return None
        return await handler(event, data)
