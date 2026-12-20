"""Демо-тур: нулевая квота, fixture-стрим, песочница, write-блок."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import respx
from fakeredis import FakeAsyncRedis

from app.bot.middleware import DemoLimitMiddleware
from app.infra.cost_tracker import BudgetExceededError, CostTracker, set_billing_user
from app.infra.demo_pass import (
    DemoPassStore,
    demo_pass_store,
    reset_demo_mode,
    set_demo_mode,
)
from app.infra.demo_sandbox import demo_sandbox
from app.infra.settings import get_settings, reset_settings_cache
from tests.test_demo_pass import _Message, _tg_callback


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
    monkeypatch.setenv("DEMO_PASS_MESSAGES", "20")
    monkeypatch.setenv("DEMO_PASS_COOLDOWN_SECONDS", "86400")
    monkeypatch.setenv("DEMO_PASS_MAX_ISSUES_PER_HOUR", "50")
    monkeypatch.setenv("DEMO_USER_DAILY_BUDGET_USD", "0.20")
    monkeypatch.setenv("DEMO_GLOBAL_DAILY_BUDGET_USD", "2.0")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "1")
    reset_settings_cache()


class _Status:
    def __init__(self) -> None:
        self.edits: list[str] = []
        self.message_id = 7

    async def edit_text(self, text: str | None = None, **_kwargs: Any) -> _Status:
        if text:
            self.edits.append(text)
        return self


class _StreamMessage(_Message):
    def __init__(self, user_id: int, text: str = "привет") -> None:
        super().__init__(user_id, text)
        self.status = _Status()
        self.bot = None

    async def answer(
        self, text: str, reply_markup: Any = None, **_kwargs: Any
    ) -> _Status:
        self.answers.append((text, reply_markup))
        return self.status


def test_demo_pass_messages_accepts_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_PASS_MESSAGES", "0")
    reset_settings_cache()
    assert get_settings().demo_pass_messages == 0
    assert get_settings().demo_llm_messages == 0


@pytest.mark.asyncio
async def test_zero_quota_issues_pass(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEMO_TOUR_LLM_MESSAGES", "0")
    reset_settings_cache()
    store = DemoPassStore()
    store.attach_redis(redis_client)
    assert await store.issue(21) == "ok"
    state = await store.state(21)
    assert state is not None
    assert state.messages_left == 0
    assert await store.has_pass(21)
    topics = await demo_sandbox.list_topics(21)
    assert len(topics) == 3
    ttl = await demo_sandbox.ttl(21)
    assert 0 < ttl <= 1800
    keys = [key async for key in redis_client.scan_iter("chat:21*")]
    assert keys == []


@pytest.mark.asyncio
async def test_fixture_stream_makes_zero_provider_calls(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.bot import runtime as R

    monkeypatch.setenv("DEMO_TOUR_LLM_MESSAGES", "0")
    monkeypatch.setattr(R, "STREAM_EDIT_INTERVAL", 0)
    reset_settings_cache()
    store = DemoPassStore()
    store.attach_redis(redis_client)
    assert await store.issue(22) == "ok"

    reserved: list[float] = []

    async def _spy(*_args: object, **kwargs: object) -> None:
        estimated = kwargs.get("estimated", 0.0)
        reserved.append(
            float(estimated) if isinstance(estimated, (int, float)) else 0.0
        )

    monkeypatch.setattr(R.cost_tracker, "check_budget", _spy)
    message = _StreamMessage(22, "что ты умеешь?")
    token = set_demo_mode(True)
    try:
        with respx.mock(assert_all_called=False) as router:
            await R._process_user_message_locked(
                message,  # type: ignore[arg-type]
                SimpleNamespace(),  # type: ignore[arg-type]
                SimpleNamespace(),  # type: ignore[arg-type]
                SimpleNamespace(),  # type: ignore[arg-type]
                SimpleNamespace(),  # type: ignore[arg-type]
                user_text="что ты умеешь?",
            )
            assert router.calls.call_count == 0
    finally:
        reset_demo_mode(token)

    assert reserved == []
    assert message.status.edits
    assert "полной версии" in message.status.edits[-1]
    state = await store.state(22)
    assert state is not None
    assert state.messages_left == 0


@pytest.mark.asyncio
async def test_tour_quota_two_then_third_denied(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.bot import runtime as R

    monkeypatch.setenv("DEMO_TOUR_LLM_MESSAGES", "2")
    reset_settings_cache()
    store = DemoPassStore()
    store.attach_redis(redis_client)
    assert await store.issue(23) == "ok"
    assert await store.consume(23) == 1
    assert await store.consume(23) == 0
    message = _Message(23, "третий")
    token = set_demo_mode(True)
    try:
        await R._process_user_message_locked(
            message,  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            user_text="третий",
        )
    finally:
        reset_demo_mode(token)
    assert message.answers
    assert "закончились" in message.answers[0][0]


@pytest.mark.asyncio
async def test_paid_tour_turn_hits_personal_and_global_budget(
    redis_client: Any, demo_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEMO_TOUR_LLM_MESSAGES", "2")
    monkeypatch.setenv("DEMO_USER_DAILY_BUDGET_USD", "0.05")
    monkeypatch.setenv("DEMO_GLOBAL_DAILY_BUDGET_USD", "0.05")
    reset_settings_cache()
    tracker = CostTracker()
    tracker.attach_redis(redis_client)
    token = set_demo_mode(True)
    set_billing_user(24)
    try:
        await tracker.check_budget(24, estimated=0.04)
        await tracker.record(kind="chat", amount_usd=0.04, user_id=24)
        await tracker.release_reservation(24)
        with pytest.raises(BudgetExceededError):
            await tracker.check_budget(24, estimated=0.04)
    finally:
        reset_demo_mode(token)
        set_billing_user(None)
    day = tracker._day_key()
    assert float(await redis_client.get(f"demo:budget:24:{day}")) == pytest.approx(0.04)
    assert float(await redis_client.get(f"demo:global:{day}")) == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_write_callback_blocked_before_handler(demo_env: None) -> None:
    middleware = DemoLimitMiddleware()
    seen: list[str] = []

    async def _handler(event: object, data: dict[str, Any]) -> str:
        seen.append("ok")
        return "ok"

    query = _tg_callback(5, "asst:use:helper")
    assert await middleware(_handler, query, {"is_demo": True}) is None
    assert seen == []
    assert query.answers
    assert query.answers[0][1] is True
    unknown = _tg_callback(5, "brand:new:action")
    assert await middleware(_handler, unknown, {"is_demo": True}) is None
    read = _tg_callback(5, "preset:view:helper")
    assert await middleware(_handler, read, {"is_demo": True}) == "ok"
    assert seen == ["ok"]


@pytest.mark.asyncio
async def test_allowlist_write_still_reaches_handler(demo_env: None) -> None:
    middleware = DemoLimitMiddleware()
    seen: list[str] = []

    async def _handler(event: object, data: dict[str, Any]) -> str:
        seen.append("ok")
        return "ok"

    query = _tg_callback(1, "asst:use:helper")
    assert await middleware(_handler, query, {"is_demo": False}) == "ok"
    assert seen == ["ok"]
