"""Aiogram handlers."""

from __future__ import annotations

from app.bot import runtime as R
from app.bot.album import get_album_hub
from app.bot.constants import (
    Any,
    AssistAIClient,
    AssistantStorage,
    Awaitable,
    BaseMiddleware,
    Callable,
    FSMContext,
    Message,
    TelegramObject,
    TopicHistoryStorage,
    help_text,
    welcome_text,
)
from app.bot.handlers.memory import open_memory
from app.bot.handlers.memory_files import open_files
from app.bot.states import (
    EditAssistantSG,
    MemoryFileSG,
    NewAssistantSG,
    NewTopicSG,
    RememberSG,
    RenameTopicSG,
)
from app.infra.settings import get_settings
from app.storage.pending_media import PendingMediaStorage


async def cmd_start(
    message: Message,
    state: FSMContext,
    assistant_storage: AssistantStorage,
    topic_storage: TopicHistoryStorage,
) -> None:
    """Приветствие, список возможностей и постоянное меню.

    Клавиатуру держит отдельный якорь ``_apply_reply_menu``: welcome уходит в
    chrome и удалится на следующем сообщении — если кнопки на нём, клиент
    спрячет «Персоны»/«Темы» (типично после /settings).
    """
    await R._reset_flow(state)
    menu = await R._menu_for(
        message.chat.id,
        assistant_storage,
        topic_storage,
        ensure_topic=True,
    )
    text = welcome_text(search_enabled=bool(get_settings().tavily_api_key))
    from app.infra.demo_pass import is_demo_user

    if is_demo_user():
        from app.bot.screens.demo_fixtures import with_demo_banner

        text = with_demo_banner(text)
    await message.answer(text)
    await R._apply_reply_menu(message, menu, state)


async def cmd_help(
    message: Message,
    state: FSMContext,
    assistant_storage: AssistantStorage,
    topic_storage: TopicHistoryStorage,
) -> None:
    """Справка. Мастер сбрасывает middleware, тему справка не создаёт."""
    menu = await R._menu_for(message.chat.id, assistant_storage, topic_storage)
    settings = get_settings()
    text = help_text(
        memory_enabled=settings.memory_enabled,
        search_enabled=bool(settings.tavily_api_key),
        file_facts_enabled=settings.memory_file_facts_enabled,
    )
    from app.infra.demo_pass import is_demo_user

    if is_demo_user():
        from app.bot.screens.demo_fixtures import with_demo_banner

        text = with_demo_banner(text)
    await message.answer(text)
    await R._apply_reply_menu(message, menu, state)


async def cmd_cancel(
    message: Message,
    state: FSMContext,
    assistant: AssistAIClient,
    assistant_storage: AssistantStorage,
    topic_storage: TopicHistoryStorage,
    pending_media: PendingMediaStorage,
    memory_store: Any = None,
    memory_files: Any = None,
) -> None:
    """Сбрасывает текущий пошаговый ввод. Без шага отвечает, что отменять нечего."""
    user_id = message.from_user.id if message.from_user else message.chat.id
    had_album = await get_album_hub().cancel_chat(message.chat.id, user_id)
    had_pending = False
    try:
        # Pending ключуется по persona — чистим все слоты пользователя в чате.
        had_pending = await pending_media.clear_user(message.chat.id, user_id)
    except Exception:
        had_pending = False
    menu = await R._menu_for(message.chat.id, assistant_storage, topic_storage)
    current = await state.get_state()
    if current is None and not had_album and not had_pending:
        await R._apply_reply_menu(message, menu, state)
        await message.answer(_demo_command_text("Нечего отменять."))
        return
    if current is None:
        await R._apply_reply_menu(message, menu, state)
        await message.answer(_demo_command_text("Отменено."))
        return
    return_to_settings = current in {
        EditAssistantSG.name.state,
        EditAssistantSG.prompt.state,
        NewAssistantSG.name.state,
        NewAssistantSG.prompt.state,
        NewAssistantSG.models.state,
    }
    return_to_topics = current in {
        RenameTopicSG.name.state,
        NewTopicSG.name.state,
    }
    return_to_memory = current == RememberSG.text.state
    return_to_files = current in {
        MemoryFileSG.upload.state,
        MemoryFileSG.facts_number.state,
    }
    await R._reset_flow(state)
    await R._apply_reply_menu(message, menu, state)
    if return_to_settings:
        await R._open_settings(message, assistant, assistant_storage, state)
    elif return_to_topics:
        await R._open_topics(message, topic_storage, assistant_storage, state)
    elif return_to_memory:
        opened = await open_memory(message, state, memory_store)
        if not opened:
            await message.answer(_demo_command_text("Отменено."))
    elif return_to_files:
        user_id = message.from_user.id if message.from_user else message.chat.id
        if memory_files is not None:
            await open_files(message, state, memory_files, user_id=user_id)
        else:
            await message.answer(_demo_command_text("Отменено."))


def _demo_command_text(text: str) -> str:
    from app.infra.demo_pass import is_demo_user

    if not is_demo_user():
        return text
    from app.bot.screens.demo_fixtures import with_demo_banner

    return with_demo_banner(text)


async def cmd_unknown(message: Message) -> None:
    """Отвечает на команду, для которой нет отдельного хендлера."""
    await message.answer(
        _demo_command_text("Команды убраны. Пользуйтесь кнопками внизу или /help.")
    )


class _CommandLeavesWizard(BaseMiddleware):
    """Любая команда, кроме /cancel, выходит из мастера до своего хендлера."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Message):
            text = event.text or ""
            state = data.get("state")
            if (
                isinstance(state, FSMContext)
                and text.startswith("/")
                and not text.startswith("/cancel")
            ):
                await R._drop_flow(state)
        return await handler(event, data)
