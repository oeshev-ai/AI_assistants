"""Подставки сообщений для экранов памяти. aiogram FSM, без транспорта MAX."""

from __future__ import annotations

from typing import Any

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage


class User:
    def __init__(self, id: int, **_: object) -> None:
        self.id = id
        self.is_bot = False
        self.first_name = "test"


class Chat:
    def __init__(self, id: int, **_: object) -> None:
        self.id = id
        self.type = "private"


class File:
    def __init__(
        self,
        file_id: str,
        *,
        file_name: str | None = None,
        mime_type: str | None = None,
        file_size: int | None = None,
        **_: object,
    ) -> None:
        self.file_id = file_id
        self.file_name = file_name
        self.mime_type = mime_type
        self.file_size = file_size


class _Sent:
    message_id = 1


class Message:
    def __init__(
        self,
        *,
        message_id: str | int = 1,
        chat: Chat | None = None,
        from_user: User | None = None,
        text: str | None = None,
        caption: str | None = None,
        photo: list[Any] | None = None,
        document: Any = None,
        bot: Any = None,
    ) -> None:
        self.message_id = message_id if isinstance(message_id, int) else 1
        self.chat = chat or Chat(id=0)
        self.from_user = from_user
        self.text = text
        self.caption = caption
        self.photo = photo
        self.document = document
        self.bot = bot
        self.sent: list[str] = []

    async def answer(self, text: str, **kwargs: object) -> Any:
        self.sent.append(text)
        send = getattr(self.bot, "send_message", None)
        if send is not None:
            return await send(self.chat.id, text, **kwargs)
        return _Sent()

    async def edit_text(self, text: str, **_kwargs: object) -> None:
        self.sent.append(text)


def memory_state(chat_id: int, user_id: int) -> FSMContext:
    return FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=1, chat_id=chat_id, user_id=user_id),
    )
