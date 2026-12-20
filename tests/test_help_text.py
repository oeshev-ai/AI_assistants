"""Короткое приветствие и отдельная справка /help."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.bot.constants import help_text, welcome_text
from app.bot.handlers.commands import cmd_help, cmd_start
from app.bot.handlers.register import _register_handlers
from app.bot.screens.memory import _EMPTY
from app.bot.telegram_text import TELEGRAM_TEXT_SAFE, telegram_text_units
from app.infra.settings import get_settings


def test_welcome_and_help_are_different_texts() -> None:
    welcome = welcome_text(False)
    help_body = help_text(False, False, False)
    assert welcome != help_body
    assert len(welcome) < 700
    assert "/cancel" in help_body
    assert "/help" in welcome
    assert "5/час" not in help_body
    assert "до 15 за раз" in help_body
    assert "одновременно до 3" in help_body
    assert "напишите „продолжи“" in help_body
    assert "Команды учить не надо" in help_body
    assert "/menu" not in help_body
    assert "/menu" not in welcome
    assert "Внизу остаются кнопки «Персоны» и «Темы»" in help_body
    assert "в чате само не остаётся" not in help_body
    assert "DOCX" in help_body
    assert "🧠 Память" not in help_body
    assert "🔎 Поиск" not in help_body
    assert "/remember" not in help_body
    assert "/memory" not in help_body


def test_help_omits_disabled_memory_and_search() -> None:
    text = help_text(False, False, True)
    assert "🧠 «Память»" not in text
    assert "Память:" not in text
    assert "Выделить факты" not in text
    assert "Найди свежие новости" not in text


def test_help_includes_memory_limits_from_settings() -> None:
    settings = get_settings()
    text = help_text(True, False, True)
    assert "🧠 Память" in text
    assert "Настройки → Память" in text
    assert "🧠 «Память»" in text
    assert "Выделить факты" in text
    assert (
        f"до {settings.memory_files_limit} файлов "
        f"(≤{settings.memory_file_max_mb} МБ каждый)"
    ) in text
    assert f"до {settings.memory_facts_limit} активных фактов" in text
    assert "/remember" not in text
    assert "/memory" not in text


def test_help_search_example_and_optional_file_facts() -> None:
    with_search = help_text(False, True, False)
    assert "🔎 Поиск — ищу в интернете свежие сведения." in with_search
    assert "«Найди свежие новости о …»" in with_search
    assert "Выделить факты" not in with_search
    assert "Запомни, что мой проект" not in with_search
    remembered = help_text(True, False, False)
    assert "«Запомни, что мой проект на Postgres»" in remembered
    assert "Выделить факты" not in remembered


def test_full_help_fits_telegram_safe_limit() -> None:
    text = help_text(True, True, True)
    assert telegram_text_units(text) + 200 <= TELEGRAM_TEXT_SAFE


def test_empty_memory_screen_does_not_advertise_remember() -> None:
    assert "/remember" not in _EMPTY
    assert "«Запомни»" in _EMPTY


def test_help_command_is_not_wired_to_start() -> None:
    import inspect

    from aiogram import Dispatcher

    source = inspect.getsource(_register_handlers)
    assert 'register(cmd_help, Command("help"))' in source
    assert 'register(cmd_start, Command("help"))' not in source
    assert "CommandStart()" in source
    dispatcher = Dispatcher()
    _register_handlers(dispatcher)


@pytest.mark.asyncio
async def test_cmd_help_answers_help_without_new_topic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict[str, Any] = {}

    async def menu(*args: object, **kwargs: object) -> str:
        sent["menu_args"] = args
        sent["ensure_topic"] = kwargs.get("ensure_topic", False)
        return "menu"

    async def apply(_message: object, markup: object, _state: object) -> None:
        sent["applied"] = markup

    class _Message:
        chat = SimpleNamespace(id=4)

        async def answer(self, text: str, reply_markup: object = None) -> None:
            sent["text"] = text
            sent["markup"] = reply_markup

    monkeypatch.setattr("app.bot.handlers.commands.R._menu_for", menu)
    monkeypatch.setattr("app.bot.handlers.commands.R._apply_reply_menu", apply)
    await cmd_help(
        _Message(),  # type: ignore[arg-type]
        state=None,  # type: ignore[arg-type]
        assistant_storage=None,  # type: ignore[arg-type]
        topic_storage=None,  # type: ignore[arg-type]
    )
    settings = get_settings()
    assert sent["text"] == help_text(
        memory_enabled=settings.memory_enabled,
        search_enabled=bool(settings.tavily_api_key),
        file_facts_enabled=settings.memory_file_facts_enabled,
    )
    assert sent["markup"] is None
    assert sent["applied"] == "menu"
    assert sent["ensure_topic"] is False
    assert sent["menu_args"][0] == 4


@pytest.mark.asyncio
async def test_cmd_start_answers_welcome(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: dict[str, Any] = {}

    async def menu(*_args: object, **kwargs: object) -> str:
        sent["ensure_topic"] = kwargs.get("ensure_topic", False)
        return "menu"

    async def reset(_state: object) -> None:
        sent["reset"] = True

    async def apply(_message: object, markup: object, _state: object) -> None:
        sent["applied"] = markup

    class _Message:
        chat = SimpleNamespace(id=4)

        async def answer(self, text: str, reply_markup: object = None) -> None:
            sent["text"] = text
            sent["markup"] = reply_markup

    monkeypatch.setattr("app.bot.handlers.commands.R._menu_for", menu)
    monkeypatch.setattr("app.bot.handlers.commands.R._reset_flow", reset)
    monkeypatch.setattr("app.bot.handlers.commands.R._apply_reply_menu", apply)
    await cmd_start(
        _Message(),  # type: ignore[arg-type]
        state=None,  # type: ignore[arg-type]
        assistant_storage=None,  # type: ignore[arg-type]
        topic_storage=None,  # type: ignore[arg-type]
    )
    assert sent["text"] == welcome_text(bool(get_settings().tavily_api_key))
    assert sent["markup"] is None
    assert sent["applied"] == "menu"
    assert sent["text"] != help_text(True, True, True)
    assert sent["ensure_topic"] is True
    assert sent["reset"] is True
