"""После /settings и «Готово» нижние кнопки снова на месте."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.bot.handlers.settings import on_menu_settings, on_settings_close
from tests.memory_ui import Chat, Message, User, memory_state


class _Query:
    def __init__(self, message: Message) -> None:
        self.message = message
        self.data = "settings:close"
        self.from_user = User(id=1)

    async def answer(self, *_args: object, **_kwargs: object) -> None:
        return None


@pytest.mark.asyncio
async def test_settings_open_and_close_restore_reply_menu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    applied: list[str] = []

    async def menu_for(*_args: object, **_kwargs: object) -> str:
        return "menu"

    async def apply(_message: object, markup: object, _state: object) -> None:
        applied.append(str(markup))

    monkeypatch.setattr("app.bot.handlers.settings.R._drop_flow", AsyncMock())
    monkeypatch.setattr("app.bot.handlers.settings.R._open_settings", AsyncMock())
    monkeypatch.setattr("app.bot.handlers.settings.R._menu_for", menu_for)
    monkeypatch.setattr("app.bot.handlers.settings.R._apply_reply_menu", apply)
    monkeypatch.setattr("app.bot.handlers.settings.R._dismiss_open_picker", AsyncMock())
    monkeypatch.setattr("app.bot.handlers.settings.R._close_screen", AsyncMock())
    monkeypatch.setattr(
        "app.bot.handlers.settings.R._query_message", lambda query: query.message
    )

    state = memory_state(70, 1)
    message = Message(message_id=5, chat=Chat(id=70), from_user=User(id=1))
    storage = SimpleNamespace()

    await on_menu_settings(
        message,  # type: ignore[arg-type]
        assistant=SimpleNamespace(),  # type: ignore[arg-type]
        assistant_storage=storage,  # type: ignore[arg-type]
        topic_storage=storage,  # type: ignore[arg-type]
        state=state,
    )
    assert applied == ["menu"]

    await on_settings_close(
        _Query(message),  # type: ignore[arg-type]
        state,
        assistant_storage=storage,  # type: ignore[arg-type]
        topic_storage=storage,  # type: ignore[arg-type]
    )
    assert applied == ["menu", "menu"]
