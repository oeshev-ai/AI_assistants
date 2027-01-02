"""Демо-доступ: выдача, списание, guard, гейты, бюджет, fail-fast, лид."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
import respx
from aiogram.types import CallbackQuery, Message
from fakeredis import FakeAsyncRedis

from app.bot.handlers.demo_pass import flush_lead_tasks, on_demo_pass_request
from app.bot.handlers.media import handle_photo
from app.bot.middleware import AllowlistMiddleware, DemoLimitMiddleware
from app.infra.cost_tracker import BudgetExceededError, CostTracker, set_billing_user
from app.infra.demo_pass import (
    DemoPassStore,
    demo_pass_store,
    require_demo_pass_configured,
    reset_demo_mode,
    set_demo_mode,
)
from app.infra.metrics import (
    DEMO_PASS_DENIED,
    DEMO_PASS_ISSUED,
    DEMO_TURNS,
)
from app.infra.settings import reset_settings_cache
from app.llm.assist_ai import AssistAIClient, AssistAIConfig


class _User:
    def __init__(self, user_id: int, username: str = "guest") -> None:
        self.id = user_id
        self.username = username


class _Message:
    def __init__(self, user_id: int, text: str = "привет") -> None:
        self.from_user = _User(user_id)
        self.chat = type("Chat", (), {"id": user_id})()
        self.text = text
        self.photo = None
        self.voice = None
        self.audio = None
        self.video = None
        self.video_note = None
        self.document = None
        self.animation = None
        self.sticker = None
        self.answers: list[tuple[str, Any]] = []

    async def answer(self, text: str, reply_markup: Any = None, **_kwargs: Any) -> None:
        self.answers.append((text, reply_markup))


def _tg_message(user_id: int, text: str = "привет") -> Any:
    """Настоящий ``isinstance(..., Message)`` для middleware."""
    message = MagicMock(spec=Message)
    inner = _Message(user_id, text)
    message.from_user = inner.from_user
    message.chat = inner.chat
    message.text = text
    message.photo = None
    message.voice = None
    message.audio = None
    message.video = None
    message.video_note = None
    message.document = None
    message.animation = None
    message.sticker = None
    message.answers = inner.answers
    message.answer = inner.answer
    return message


class _Callback:
    def __init__(
        self, user_id: int, data: str, message: _Message | None = None
    ) -> None:
        self.from_user = _User(user_id)
        self.data = data
        self.message = message or _Message(user_id)
        self.bot = _Bot()
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))


def _tg_callback(user_id: int, data: str) -> Any:
    query = MagicMock(spec=CallbackQuery)
    inner = _Callback(user_id, data)
    query.from_user = inner.from_user
    query.data = data
    query.message = inner.message
    query.bot = inner.bot
    query.answers = inner.answers
    query.answer = inner.answer
    return query


class _Bot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []
        self.fail = False

    async def send_message(self, chat_id: int, text: str) -> None:
        if self.fail:
            raise RuntimeError("lead down")
        self.sent.append((chat_id, text))


@pytest.fixture
async def redis_client() -> Any:
    client = FakeAsyncRedis(decode_responses=True)
    demo_pass_store.attach_redis(client)
    yield client
    demo_pass_store.attach_redis(None)
    await client.aclose()


@pytest.fixture
def demo_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_PASS_ENABLED", "1")
    monkeypatch.setenv("DEMO_PASS_TTL_SECONDS", "1800")
    monkeypatch.setenv("DEMO_PASS_MESSAGES", "0")
    monkeypatch.setenv("DEMO_TOUR_LLM_MESSAGES", "3")
    monkeypatch.setenv("DEMO_PASS_COOLDOWN_SECONDS", "86400")
    monkeypatch.setenv("DEMO_PASS_MAX_ISSUES_PER_HOUR", "50")
    monkeypatch.setenv("DEMO_USER_DAILY_BUDGET_USD", "0.20")
    monkeypatch.setenv("DEMO_GLOBAL_DAILY_BUDGET_USD", "2.0")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "1")
    reset_settings_cache()


def _counter(metric: Any, **labels: str) -> float:
    if labels:
        return float(metric.labels(**labels)._value.get())
    return float(metric._value.get())


@pytest.mark.asyncio
async def test_issue_ok_creates_pass_with_ttl_and_counter(
    redis_client: Any, demo_env: None
) -> None:
    store = DemoPassStore()
    store.attach_redis(redis_client)
    assert await store.issue(42) == "ok"
    state = await store.state(42)
    assert state is not None
    assert state.messages_left == 3
    assert 0 < state.expires_in <= 1800
    assert await redis_client.ttl("demo:pass:42") > 0
    hour_key = f"demo:issues:{datetime.now(UTC).strftime('%Y%m%d%H')}"
    assert await redis_client.ttl(hour_key) > 0
    assert await store.issue(42) == "active"
    assert await store.cooldown_active(42)


@pytest.mark.asyncio
async def test_issue_cooldown_and_global_cap(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = DemoPassStore()
    store.attach_redis(redis_client)
    assert await store.issue(7) == "ok"
    await redis_client.delete("demo:pass:7")
    assert await store.issue(7) == "cooldown"

    monkeypatch.setenv("DEMO_PASS_MAX_ISSUES_PER_HOUR", "1")
    reset_settings_cache()
    store_b = DemoPassStore()
    store_b.attach_redis(redis_client)
    # Часовой ключ уже содержит выдачу пользователя 7.
    assert await store_b.issue(8) == "global_cap"
    assert await store_b.state(8) is None


@pytest.mark.asyncio
async def test_concurrent_consume_exactly_quota(
    redis_client: Any, demo_env: None
) -> None:
    store = DemoPassStore()
    store.attach_redis(redis_client)
    assert await store.issue(3) == "ok"
    results = await asyncio.gather(*[store.consume(3) for _ in range(30)])
    successes = [item for item in results if item is not None]
    assert len(successes) == 3
    assert sorted(successes) == list(range(3))
    assert await store.consume(3) is None
    state = await store.state(3)
    assert state is not None
    assert state.messages_left == 0


@pytest.mark.asyncio
async def test_expiry_mid_turn_finishes_then_denies(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "1")
    reset_settings_cache()
    store = DemoPassStore()
    store.attach_redis(redis_client)
    assert await store.issue(11) == "ok"
    token = set_demo_mode(True)
    set_billing_user(11)
    tracker = CostTracker()
    tracker.attach_redis(redis_client)
    try:
        left = await store.consume(11)
        assert left == 2
        await tracker.check_budget(11, estimated=0.01)
        await redis_client.delete("demo:pass:11")
        await tracker.record(kind="chat", amount_usd=0.01, user_id=11)
        await tracker.release_reservation(11)
        spent = await redis_client.get(f"demo:budget:11:{tracker._day_key()}")
        assert spent is not None
        assert float(spent) == pytest.approx(0.01)
        assert await store.consume(11) is None
        assert await store.state(11) is None
    finally:
        reset_demo_mode(token)
        set_billing_user(None)

    denied: list[str] = []

    async def _handler(event: object, data: dict[str, Any]) -> str:
        denied.append("passed")
        return "ok"

    middleware = AllowlistMiddleware(frozenset({1}))
    message = _tg_message(11)
    result = await middleware(_handler, message, {"event_from_user": message.from_user})
    assert result is None
    assert denied == []
    assert message.answers
    assert "истёк" in message.answers[0][0] or "закрытый" in message.answers[0][0]


@pytest.mark.asyncio
async def test_guard_stranger_request_and_other_callbacks(
    redis_client: Any, demo_env: None
) -> None:
    middleware = AllowlistMiddleware(frozenset({1}))
    seen: list[str] = []

    async def _handler(event: object, data: dict[str, Any]) -> str:
        seen.append("ok")
        return "ok"

    stranger = _tg_message(99, "hello")
    assert (
        await middleware(_handler, stranger, {"event_from_user": stranger.from_user})
        is None
    )
    assert seen == []
    assert stranger.answers
    markup = stranger.answers[0][1]
    assert markup is not None
    assert markup.inline_keyboard[0][0].callback_data == "demo_pass:request"
    assert "user_id" not in (markup.inline_keyboard[0][0].callback_data or "")

    request = _tg_callback(99, "demo_pass:request")
    assert (
        await middleware(_handler, request, {"event_from_user": request.from_user})
        == "ok"
    )

    other = _tg_callback(99, "settings:open")
    assert (
        await middleware(_handler, other, {"event_from_user": other.from_user}) is None
    )


@pytest.mark.asyncio
async def test_demo_tools_hide_media_and_memory(
    demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    monkeypatch.setenv("OPENWEATHER_API_KEY", "owm-test")
    monkeypatch.setenv("EXCHANGERATE_API_KEY", "fx-test")
    reset_settings_cache()
    client = AssistAIClient(
        AssistAIConfig(
            proxyapi_key="proxy-test",
            tavily_api_key="tvly-test",
            openweather_api_key="owm-test",
            exchangerate_api_key="fx-test",
        )
    )
    from app.llm.capability_registry import register_capability_tools
    from app.memory.search_tool import SearchMemoryTool

    register_capability_tools(client)
    client.register_tool(SearchMemoryTool(client))
    try:
        token = set_demo_mode(True)
        try:
            names = {item["function"]["name"] for item in client.get_tools_schema()}
        finally:
            reset_demo_mode(token)
        for blocked in (
            "generate_image",
            "edit_image",
            "generate_video",
            "transcribe_media",
            "synthesize_speech",
            "request_large_media_upload",
            "search_memory",
        ):
            assert blocked not in names
        assert "web_search" in names
        assert any(name.startswith("get_weather") for name in names)
        assert "convert_currency" in names
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_demo_photo_and_voice_skip_upstream(demo_env: None) -> None:
    token = set_demo_mode(True)
    photo = _Message(55)
    photo.photo = [type("P", (), {"file_id": "x", "file_size": 10})()]
    voice = _Message(55)
    voice.voice = type("V", (), {"duration": 1, "file_size": 10})()
    try:
        with respx.mock(assert_all_called=False) as router:
            await handle_photo(
                photo,  # type: ignore[arg-type]
                assistant=None,  # type: ignore[arg-type]
                topic_storage=None,  # type: ignore[arg-type]
                assistant_storage=None,  # type: ignore[arg-type]
                state=None,  # type: ignore[arg-type]
                pending_media=None,  # type: ignore[arg-type]
            )
            from app.bot.handlers.chat import handle_voice

            await handle_voice(
                voice,  # type: ignore[arg-type]
                assistant=None,  # type: ignore[arg-type]
                topic_storage=None,  # type: ignore[arg-type]
                assistant_storage=None,  # type: ignore[arg-type]
                state=None,  # type: ignore[arg-type]
            )
            assert router.calls.call_count == 0
        assert "не разбирает" in photo.answers[0][0].casefold()
        assert "не разбирает" in voice.answers[0][0].casefold()
        assert "Полная версия" in photo.answers[0][0]
    finally:
        reset_demo_mode(token)


@pytest.mark.asyncio
async def test_demo_memory_write_not_called(demo_env: None) -> None:
    from app.memory.extractor import remember_explicit

    class _Boom:
        async def embed(self, *_args: Any, **_kwargs: Any) -> list[list[float]]:
            raise AssertionError("embed must not run for demo")

    token = set_demo_mode(True)
    try:
        outcome = await remember_explicit(
            store=None,  # type: ignore[arg-type]
            embedder=_Boom(),  # type: ignore[arg-type]
            user_id=5,
            text="меня зовут тест",
        )
        assert outcome == "invalid"
    finally:
        reset_demo_mode(token)


@pytest.mark.asyncio
async def test_demo_budget_independent_and_release(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "10")
    monkeypatch.setenv("LLM_USER_DAILY_BUDGET_USD", "10")
    monkeypatch.setenv("DEMO_USER_DAILY_BUDGET_USD", "0.05")
    reset_settings_cache()
    tracker = CostTracker()
    tracker.attach_redis(redis_client)
    token = set_demo_mode(True)
    set_billing_user(21)
    try:
        await tracker.check_budget(21, estimated=0.04)
        with pytest.raises(BudgetExceededError):
            await tracker.check_budget(21, estimated=0.02)
        await tracker.release_reservation(21)
        await tracker.check_budget(21, estimated=0.04)
        await tracker.release_reservation(21)
        user_key = f"cost:user:21:day:{tracker._day_key()}"
        assert await redis_client.get(user_key) is None
        assert await redis_client.get(f"cost:day:{tracker._day_key()}") is None
    finally:
        reset_demo_mode(token)
        set_billing_user(None)

    reset_demo_mode(set_demo_mode(False))
    await tracker.record(kind="chat", amount_usd=0.01, user_id=21)
    # Обычный пользовательский ключ по-прежнему пишется вне демо.
    assert await redis_client.get(f"cost:user:21:day:{tracker._day_key()}") is not None


@pytest.mark.asyncio
async def test_allowlist_user_not_marked_demo(
    redis_client: Any, demo_env: None
) -> None:
    middleware = AllowlistMiddleware(frozenset({1}))
    captured: dict[str, Any] = {}

    async def _handler(event: object, data: dict[str, Any]) -> str:
        captured.update(data)
        return "ok"

    owner = _Message(1)
    assert (
        await middleware(_handler, owner, {"event_from_user": owner.from_user}) == "ok"
    )
    assert captured.get("is_demo") is False

    client = AssistAIClient(AssistAIConfig(proxyapi_key="proxy-test"))
    from app.llm.capability_registry import register_capability_tools

    register_capability_tools(client)
    try:
        names = {item["function"]["name"] for item in client.get_tools_schema()}
        assert "generate_image" in names
    finally:
        await client.close()


def test_fail_fast_zero_demo_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEMO_PASS_ENABLED", "1")
    monkeypatch.setenv("DEMO_USER_DAILY_BUDGET_USD", "0")
    reset_settings_cache()
    with pytest.raises(SystemExit):
        require_demo_pass_configured()


def test_fail_fast_zero_demo_global_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEMO_PASS_ENABLED", "1")
    monkeypatch.setenv("DEMO_USER_DAILY_BUDGET_USD", "0.20")
    monkeypatch.setenv("DEMO_GLOBAL_DAILY_BUDGET_USD", "0")
    monkeypatch.setenv("DEMO_PASS_MAX_ISSUES_PER_HOUR", "50")
    reset_settings_cache()
    with pytest.raises(SystemExit):
        require_demo_pass_configured()


def test_flag_off_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_PASS_ENABLED", "0")
    monkeypatch.setenv("DEMO_USER_DAILY_BUDGET_USD", "0")
    reset_settings_cache()
    require_demo_pass_configured()


@pytest.mark.asyncio
async def test_metrics_issue_deny_turn(redis_client: Any, demo_env: None) -> None:
    issued_before = _counter(DEMO_PASS_ISSUED)
    turns_before = _counter(DEMO_TURNS)
    denied_before = _counter(DEMO_PASS_DENIED, reason="cooldown")
    query = _Callback(77, "demo_pass:request")
    await on_demo_pass_request(query)  # type: ignore[arg-type]
    await flush_lead_tasks()
    assert _counter(DEMO_PASS_ISSUED) == issued_before + 1
    store = demo_pass_store
    left = await store.consume(77)
    assert left == 2
    from app.infra.metrics import note_demo_turn

    note_demo_turn()
    assert _counter(DEMO_TURNS) == turns_before + 1
    await redis_client.delete("demo:pass:77")
    query2 = _Callback(77, "demo_pass:request")
    await on_demo_pass_request(query2)  # type: ignore[arg-type]
    await flush_lead_tasks()
    assert _counter(DEMO_PASS_DENIED, reason="cooldown") == denied_before + 1


@pytest.mark.asyncio
async def test_lead_once_and_send_failure_does_not_break(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEMO_LEAD_NOTIFY_CHAT_ID", "555")
    reset_settings_cache()
    query = _Callback(88, "demo_pass:request")
    await on_demo_pass_request(query)  # type: ignore[arg-type]
    await flush_lead_tasks()
    assert query.bot.sent
    assert query.bot.sent[0][0] == 555
    assert "id: 88" in query.bot.sent[0][1]
    query_again = _Callback(88, "demo_pass:request")
    query_again.bot = query.bot
    await on_demo_pass_request(query_again)  # type: ignore[arg-type]
    await flush_lead_tasks()
    assert len(query.bot.sent) == 1

    monkeypatch.setenv("DEMO_LEAD_NOTIFY_CHAT_ID", "555")
    reset_settings_cache()
    failing = _Callback(89, "demo_pass:request")
    failing.bot.fail = True
    await on_demo_pass_request(failing)  # type: ignore[arg-type]
    await flush_lead_tasks()
    assert failing.message.answers
    assert "Демо открыто" in failing.message.answers[0][0]


@pytest.mark.asyncio
async def test_flag_off_guard_matches_legacy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_PASS_ENABLED", "0")
    monkeypatch.delenv("TELEGRAM_ALLOWED_USER_IDS", raising=False)
    reset_settings_cache()
    middleware = AllowlistMiddleware(frozenset({1}))
    message = _tg_message(99)
    seen: list[str] = []

    async def _handler(event: object, data: dict[str, Any]) -> str:
        seen.append("ok")
        return "ok"

    assert (
        await middleware(_handler, message, {"event_from_user": message.from_user})
        is None
    )
    assert seen == []
    assert message.answers[0][0] == "Бот доступен только авторизованным пользователям."
    assert message.answers[0][1] is None


@pytest.mark.asyncio
async def test_demo_limit_blocks_media_callback(demo_env: None) -> None:
    middleware = DemoLimitMiddleware()
    photo = _tg_message(5)
    photo.photo = [object()]
    seen: list[str] = []

    async def _handler(event: object, data: dict[str, Any]) -> str:
        seen.append("ok")
        return "ok"

    assert await middleware(_handler, photo, {"is_demo": True}) is None
    assert seen == []
    query = _tg_callback(5, "asst:use:helper")
    assert await middleware(_handler, query, {"is_demo": True}) is None


@pytest.mark.asyncio
async def test_demo_spend_does_not_eat_client_daily_budget(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "0.05")
    monkeypatch.setenv("LLM_USER_DAILY_BUDGET_USD", "10")
    monkeypatch.setenv("DEMO_USER_DAILY_BUDGET_USD", "0.20")
    reset_settings_cache()
    tracker = CostTracker()
    tracker.attach_redis(redis_client)
    await tracker.record(kind="chat", amount_usd=0.05, user_id=1)
    day = tracker._day_key()
    assert float(await redis_client.get(f"cost:day:{day}")) == pytest.approx(0.05)

    token = set_demo_mode(True)
    set_billing_user(31)
    try:
        await tracker.check_budget(31, estimated=0.04)
        await tracker.record(kind="chat", amount_usd=0.04, user_id=31)
        await tracker.release_reservation(31)
    finally:
        reset_demo_mode(token)
        set_billing_user(None)

    assert float(await redis_client.get(f"cost:day:{day}")) == pytest.approx(0.05)
    assert float(await redis_client.get(f"demo:global:{day}")) == pytest.approx(0.04)
    assert await redis_client.get(f"cost:user:31:day:{day}") is None
    with pytest.raises(BudgetExceededError):
        await tracker.check_budget(1, estimated=0.01)


@pytest.mark.asyncio
async def test_second_demo_user_blocked_by_global_cap(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEMO_GLOBAL_DAILY_BUDGET_USD", "0.05")
    monkeypatch.setenv("DEMO_USER_DAILY_BUDGET_USD", "0.20")
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "10")
    reset_settings_cache()
    tracker = CostTracker()
    tracker.attach_redis(redis_client)
    day = tracker._day_key()

    token = set_demo_mode(True)
    set_billing_user(51)
    try:
        await tracker.check_budget(51, estimated=0.04)
        await tracker.record(kind="chat", amount_usd=0.04, user_id=51)
        await tracker.release_reservation(51)
    finally:
        reset_demo_mode(token)
        set_billing_user(None)

    token = set_demo_mode(True)
    set_billing_user(52)
    try:
        with pytest.raises(BudgetExceededError, match="Демо-лимит"):
            await tracker.check_budget(52, estimated=0.04)
        assert await redis_client.get(f"demo:budget:52:{day}") is None
        personal = await redis_client.get(f"demo:budget:51:{day}")
        assert personal is not None
        assert float(personal) == pytest.approx(0.04)
        assert float(personal) < 0.20
    finally:
        reset_demo_mode(token)
        set_billing_user(None)

    assert float(await redis_client.get(f"demo:global:{day}")) == pytest.approx(0.04)
    assert await redis_client.get(f"cost:day:{day}") is None
    from app.infra.metrics import DEMO_GLOBAL_BUDGET_REMAINING

    assert DEMO_GLOBAL_BUDGET_REMAINING._value.get() == pytest.approx(0.01)


@pytest.mark.asyncio
async def test_exhausted_pass_skips_budget_reserve(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from app.bot import runtime as R
    from app.infra.cost_tracker import cost_tracker

    store = DemoPassStore()
    store.attach_redis(redis_client)
    demo_pass_store.attach_redis(redis_client)
    assert await store.issue(41) == "ok"
    for _ in range(3):
        assert await store.consume(41) is not None
    assert await store.consume(41) is None

    reserved: list[float] = []

    async def _spy(*_args: object, **kwargs: object) -> None:
        estimated = kwargs.get("estimated", 0.0)
        reserved.append(
            float(estimated) if isinstance(estimated, (int, float)) else 0.0
        )

    monkeypatch.setattr(R.cost_tracker, "check_budget", _spy)
    monkeypatch.setattr(cost_tracker, "check_budget", _spy)
    cost_tracker.attach_redis(redis_client)

    message = _Message(41, "ещё вопрос")
    token = set_demo_mode(True)
    set_billing_user(41)
    try:
        await R._process_user_message_locked(
            message,  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            user_text="ещё вопрос",
        )
    finally:
        reset_demo_mode(token)
        set_billing_user(None)
        cost_tracker.attach_redis(None)

    assert reserved == []
    day = cost_tracker._day_key()
    assert await redis_client.get(f"demo:budget:41:{day}") is None
    assert await redis_client.get(f"cost:day:{day}") is None
    assert message.answers
    assert "закончились" in message.answers[0][0]


@pytest.mark.asyncio
async def test_budget_refusal_restores_demo_quota(
    redis_client: Any, demo_env: None
) -> None:
    from types import SimpleNamespace

    from app.bot import runtime as R
    from app.infra.cost_tracker import cost_tracker

    store = DemoPassStore()
    store.attach_redis(redis_client)
    demo_pass_store.attach_redis(redis_client)
    cost_tracker.attach_redis(redis_client)
    assert await store.issue(42) == "ok"
    day = cost_tracker._day_key()
    await redis_client.set(f"demo:budget:42:{day}", "0.20")

    message = _Message(42, "вопрос")
    token = set_demo_mode(True)
    set_billing_user(42)
    try:
        await R._process_user_message_locked(
            message,  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            user_text="вопрос",
        )
    finally:
        reset_demo_mode(token)
        set_billing_user(None)
        cost_tracker.attach_redis(None)

    state = await store.state(42)
    assert state is not None
    assert state.messages_left == 3
    assert message.answers
    assert "Демо-лимит" in message.answers[0][0]


@pytest.mark.asyncio
async def test_deny_expired_when_pass_dies_after_exists(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = DemoPassStore()
    store.attach_redis(redis_client)
    demo_pass_store.attach_redis(redis_client)
    assert await store.issue(43) == "ok"
    await redis_client.delete("demo:pass:43")

    async def _still_has(_user_id: int) -> bool:
        return True

    monkeypatch.setattr(demo_pass_store, "has_pass", _still_has)
    denied_before = _counter(DEMO_PASS_DENIED, reason="expired")
    middleware = AllowlistMiddleware(frozenset({1}))
    seen: list[str] = []

    async def _handler(event: object, data: dict[str, Any]) -> str:
        seen.append("ok")
        return "ok"

    message = _tg_message(43)
    assert (
        await middleware(_handler, message, {"event_from_user": message.from_user})
        is None
    )
    assert seen == []
    assert message.answers
    assert "истёк" in message.answers[0][0]
    assert _counter(DEMO_PASS_DENIED, reason="expired") == denied_before + 1


@pytest.mark.asyncio
async def test_reply_menu_labels_are_denied_for_demo(demo_env: None) -> None:
    from app.bot import models as M
    from app.bot.screens.demo_pass import MENU_ASSISTANTS, MENU_TOPICS

    markup = M._reply_menu("Помощник", "Общая")
    labels = [button.text for row in markup.keyboard for button in row]
    assert any(text.startswith(f"{MENU_ASSISTANTS} [") for text in labels)
    assert any(text.startswith(f"{MENU_TOPICS} [") for text in labels)

    middleware = DemoLimitMiddleware()
    seen: list[str] = []

    async def _handler(event: object, data: dict[str, Any]) -> str:
        seen.append("ok")
        return "ok"

    persona = _tg_message(5, labels[0])
    assert await middleware(_handler, persona, {"is_demo": True}) == "ok"
    topics = _tg_message(5, labels[1])
    assert await middleware(_handler, topics, {"is_demo": True}) == "ok"
    assert seen == ["ok", "ok"]
    assert persona.answers == []
    assert topics.answers == []


def _markup_callbacks(markup: Any) -> list[str]:
    found: list[str] = []
    rows = getattr(markup, "inline_keyboard", None) or []
    for row in rows:
        for button in row:
            data = getattr(button, "callback_data", None)
            if data:
                found.append(str(data))
    return found


async def _screen_factory_callbacks() -> set[str]:
    from datetime import UTC, datetime

    from app.bot.screens.assistants import _assistants_keyboard
    from app.bot.screens.demo_fixtures import (
        contact_markup,
        demo_assistants_markup,
        tour_entry_markup,
    )
    from app.bot.screens.demo_pass import demo_request_markup
    from app.bot.screens.draft import _draft_models_keyboard, _icons_keyboard
    from app.bot.screens.memory import (
        _delete_confirm_markup,
        _files_markup,
        _memory_forget_markup,
        _memory_home_markup,
        _memory_markup,
        _stats_markup,
    )
    from app.bot.screens.presets import _preset_preview_parts, _presets_keyboard
    from app.bot.screens.settings import (
        _model_picker_parts,
        _settings_hub_view,
        _settings_persona_view,
    )
    from app.bot.screens.topics import _topics_keyboard
    from app.llm.assist_ai import AssistAIClient, AssistAIConfig
    from app.memory.storage import StoredFact
    from app.storage.assistant_presets import ASSISTANT_PRESETS
    from app.storage.assistant_storage import AssistantProfile

    profile = AssistantProfile(
        id="persona",
        name="Стандартный",
        system_prompt="Ты тестовый помощник.",
        voice_mode="off",
    )
    profiles = [
        AssistantProfile(
            id=f"p{index:02d}",
            name=f"Персона {index}",
            system_prompt="Ты тестовый помощник.",
        )
        for index in range(12)
    ]
    topics = [{"id": f"t{index:02d}", "name": f"Тема {index}"} for index in range(12)]
    now = datetime.now(UTC)
    fact = StoredFact(
        id="fact1",
        user_id=1,
        fact="любит чай",
        embedding=(0.1, 0.2),
        embedding_model="test",
        source_kind="chat",
        source_ref=None,
        confidence=1.0,
        status="active",
        superseded_by=None,
        created_at=now,
        last_used_at=now,
    )
    files = [
        type(
            "FileRow",
            (),
            {
                "id": f"f{index}",
                "filename": f"doc{index}.txt",
                "size_bytes": 12,
                "status": "ready",
                "error_code": None,
                "created_at": now,
            },
        )()
        for index in range(12)
    ]
    client = AssistAIClient(AssistAIConfig(proxyapi_key="proxy-test"))
    callbacks: set[str] = set()
    try:
        markups: list[Any] = [
            _assistants_keyboard(profiles, "p00", 0),
            _assistants_keyboard(profiles, "p00", 1),
            _topics_keyboard(topics, "t00", 0, assistant_id="persona"),
            _topics_keyboard(topics, "t00", 1, assistant_id="persona"),
            _presets_keyboard(0),
            _presets_keyboard(1),
            _settings_hub_view(profile)[1],
            _settings_persona_view(profile, client)[1],
            _model_picker_parts(profile, client, "text")[1],
            _model_picker_parts(profile, client, "image")[1],
            _model_picker_parts(profile, client, "tts")[1],
            _model_picker_parts(profile, client, "video")[1],
            _model_picker_parts(profile, client, "chat")[1],
            _memory_home_markup()[1],
            _memory_markup([fact] * 12, 0)[1],
            _memory_markup([fact] * 12, 1)[1],
            _files_markup(files, 0, limit=50)[1],
            _files_markup(files, 1, limit=50)[1],
            _stats_markup(
                active=1,
                superseded=0,
                files_by_status={"ready": 1},
                size_bytes=12,
                chunks=1,
                cleaned="сегодня",
            )[1],
            _memory_forget_markup()[1],
            _delete_confirm_markup("удалить?", "mem:del:0:fact1", "mem:list")[1],
            _draft_models_keyboard({}),
            _icons_keyboard("set_icon", "🙂", done="picker:done:persona"),
            _icons_keyboard("asst:new_icon", "🙂", done="asst:new_icon_back"),
            demo_request_markup(offer_button=True),
            _preset_preview_parts(ASSISTANT_PRESETS[0], client)[1],
            demo_assistants_markup("helper")[1],
            contact_markup(),
            tour_entry_markup(offer_demo=True),
        ]
        for markup in markups:
            if markup is not None:
                callbacks.update(_markup_callbacks(markup))
        return callbacks
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_screen_factory_callbacks_are_classified(demo_env: None) -> None:
    from app.bot.demo_policy import classify_callback, classify_reply
    from app.bot.middleware import _demo_callback_denial

    callbacks = await _screen_factory_callbacks()
    assert callbacks
    drifted: list[str] = []
    for data in sorted(callbacks):
        kind = classify_callback(data)
        denial = _demo_callback_denial(data)
        if kind == "read" and denial is not None:
            drifted.append(f"{data} expected read, got {denial!r}")
        if kind == "write" and denial is None:
            drifted.append(f"{data} expected write")
        if kind not in {"read", "write"}:
            drifted.append(f"{data} unclassified")
    assert drifted == []
    assert classify_callback("asst_page:1") == "read"
    assert classify_callback("preset_page:1") == "read"
    assert classify_callback("preset:view:helper") == "read"
    assert classify_callback("asst:use:helper") == "write"
    assert classify_callback("topic:use:persona:t00") == "read"
    assert classify_callback("topic:new:persona") == "write"
    assert classify_callback("totally:unknown") == "write"
    assert classify_callback("demo:full") == "read"
    assert "demo:full" in callbacks
    assert classify_reply("Персоны [Помощник]") == "read"
    assert classify_reply("Темы [Общая]") == "read"
    from app.bot.demo_policy import (
        BLOCKED_METRIC_LABELS,
        MENU_ASSISTANTS,
        MENU_TOPICS,
        blocked_metric_label,
    )
    from app.bot.models import _reply_menu

    assert classify_reply(f"{MENU_ASSISTANTS} [Помощник]") == "read"
    assert classify_reply(f"{MENU_TOPICS} (Общая)") == "read"
    assert blocked_metric_label("brand:new:action") == "other"
    assert blocked_metric_label("asst:use:helper") == "asst:use"
    assert blocked_metric_label("brand:new:action") in BLOCKED_METRIC_LABELS
    assert blocked_metric_label("asst:use:helper") in BLOCKED_METRIC_LABELS
    markup = _reply_menu("Помощник", "Общая")
    labels = [button.text for row in markup.keyboard for button in row]
    assert classify_reply(labels[0]) == "read"
    assert classify_reply(labels[1]) == "read"


@pytest.mark.asyncio
async def test_demo_limit_flag_off_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_PASS_ENABLED", "0")
    reset_settings_cache()
    middleware = DemoLimitMiddleware()
    photo = _tg_message(5)
    photo.photo = [object()]
    seen: list[str] = []

    async def _handler(event: object, data: dict[str, Any]) -> str:
        seen.append("ok")
        return "ok"

    assert await middleware(_handler, photo, {"is_demo": False}) == "ok"
    assert seen == ["ok"]
    assert photo.answers == []


def test_demo_history_capped_at_ten(
    demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.bot import models as M
    from app.storage.assistant_storage import AssistantProfile

    monkeypatch.setenv("MAX_HISTORY_LENGTH", "20")
    reset_settings_cache()
    profile = AssistantProfile(
        id="persona",
        name="Стандартный",
        system_prompt="Ты тестовый помощник.",
    )
    token = set_demo_mode(True)
    try:
        assert M._history_limit(profile) == 10
    finally:
        reset_demo_mode(token)
    assert M._history_limit(profile) == 20


@pytest.mark.asyncio
async def test_demo_voice_does_not_consume_quota(
    redis_client: Any, demo_env: None
) -> None:
    store = DemoPassStore()
    store.attach_redis(redis_client)
    assert await store.issue(61) == "ok"
    token = set_demo_mode(True)
    voice = _Message(61)
    voice.voice = type("V", (), {"duration": 1, "file_size": 10})()
    try:
        from app.bot.handlers.chat import handle_voice

        await handle_voice(
            voice,  # type: ignore[arg-type]
            assistant=None,  # type: ignore[arg-type]
            topic_storage=None,  # type: ignore[arg-type]
            assistant_storage=None,  # type: ignore[arg-type]
            state=None,  # type: ignore[arg-type]
        )
        state = await store.state(61)
        assert state is not None
        assert state.messages_left == 3
        left = await store.consume(61)
        assert left == 2
    finally:
        reset_demo_mode(token)


def test_until_clock_is_utc() -> None:
    from app.bot.screens.demo_pass import demo_granted_text
    from app.infra.demo_pass import PassState

    text = demo_granted_text(PassState(messages_left=3, expires_in=60))
    assert "UTC" in text
