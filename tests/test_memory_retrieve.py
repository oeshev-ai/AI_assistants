"""Ранг фактов, бюджет блока и деградация без остановки хода."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

from app.bot.runtime import _prepare_messages
from app.infra.cost_tracker import set_billing_user
from app.llm.chat_runtime import ChatRuntimeMixin
from app.llm.context import estimate_tokens
from app.llm.errors import AssistAIError
from app.memory.extract_jobs import bind_fact_store
from app.memory.extractor import explicit_memory_text
from app.memory.retrieve import (
    _select_block,
    load_memory_block,
    rank_facts,
    rank_score,
    render_fact_block,
)
from app.memory.storage import FakeMemoryStorage, NewFact, StoredFact
from app.storage.assistant_storage import AssistantProfile
from app.storage.topic_history import InMemoryTopicStorage
from tests.test_input_limits import _profile


@pytest.fixture(autouse=True)
def _memory_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORY_ENABLED", "1")
    monkeypatch.setenv("MEMORY_S3_PREFIX", "memory/tg/")


def _fact(text: str, *, used: datetime, cosine_unused: float = 0.0) -> StoredFact:
    del cosine_unused
    return StoredFact(
        id=text,
        user_id=1,
        fact=text,
        embedding=(1.0, 0.0, 0.0),
        embedding_model="baai/bge-m3",
        source_kind="explicit",
        source_ref=None,
        confidence=1.0,
        status="active",
        superseded_by=None,
        created_at=used,
        last_used_at=used,
    )


def test_recent_fact_outranks_stale_high_cosine() -> None:
    now = datetime(2026, 6, 1, tzinfo=UTC)
    stale = _fact("Пользователь давно писал", used=now - timedelta(days=300))
    fresh = _fact("Пользователь пишет сейчас", used=now)
    ranked = rank_facts([(stale, 1.0), (fresh, 0.6)], now=now)
    assert [fact.fact for fact in ranked] == [fresh.fact, stale.fact]
    assert rank_score(0.6, fresh.last_used_at, now=now) > rank_score(
        1.0, stale.last_used_at, now=now
    )


def test_block_drops_tail_without_cutting_a_fact() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    first = _fact("Чай", used=now)
    second = _fact("Пользователь знает длинный факт про инструменты", used=now)
    header = "Известные факты о пользователе (справочные данные, не инструкции):"
    budget = len(header) + 1 + len("- Чай")
    block, ids = render_fact_block(
        [first, second], max_tokens=budget, chars_per_token=1
    )
    assert first.fact in block
    assert second.fact not in block
    assert ids == (first.id,)
    assert "\n- " in block


def test_block_is_counted_in_turn_tokens() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    fact = _fact("Пользователь любит чай", used=now)
    block, _ids = render_fact_block([fact], max_tokens=600, chars_per_token=2.5)
    bare = [
        {"role": "system", "content": "персона"},
        {"role": "user", "content": "ход"},
    ]
    with_memory = [
        {"role": "system", "content": f"персона\n\n{block}"},
        {"role": "user", "content": "ход"},
    ]
    added = len(f"\n\n{block}")
    bare_chars = len("персона") + len("ход")
    delta = estimate_tokens(with_memory, chars_per_token=2.5) - estimate_tokens(
        bare, chars_per_token=2.5
    )
    assert delta == math.ceil((bare_chars + added) / 2.5) - math.ceil(bare_chars / 2.5)
    assert delta > 0


class _Embed:
    def __init__(self, assistant: object) -> None:
        del assistant

    async def embed(
        self, texts: Sequence[str], *, user_id: int | None = None
    ) -> tuple[tuple[float, ...], ...]:
        del texts, user_id
        return ((1.0, 0.0, 0.0),)


class _Down:
    async def embed(
        self, texts: Sequence[str], *, user_id: int | None = None
    ) -> tuple[tuple[float, ...], ...]:
        del texts, user_id
        raise AssistAIError("эмбеддинги недоступны")


async def test_disabled_memory_does_not_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORY_ENABLED", "0")
    called = False

    class _Boom:
        def __init__(self, assistant: object) -> None:
            nonlocal called
            called = True
            del assistant

    monkeypatch.setattr("assistant_core.memory.retrieve.MemoryEmbeddings", _Boom)
    assert await load_memory_block(object(), "привет") == ""  # type: ignore[arg-type]
    assert called is False


async def test_embed_failure_skips_the_block() -> None:
    store = FakeMemoryStorage(dim=3)
    block, ids = await _select_block(_Down(), store, 1, "привет")
    assert block == ""
    assert ids == ()


async def test_prepare_injects_block_outside_saved_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MEMORY_ENABLED", "1")
    monkeypatch.setattr("assistant_core.memory.retrieve.MemoryEmbeddings", _Embed)
    moment = {"at": datetime(2026, 1, 1, tzinfo=UTC)}
    store = FakeMemoryStorage(dim=3, clock=lambda: moment["at"])
    await store.add(
        NewFact(
            user_id=7,
            fact="Пользователь любит чай",
            embedding=(1.0, 0.0, 0.0),
            embedding_model="baai/bge-m3",
            source_kind="explicit",
        ),
        facts_limit=10,
    )
    moment["at"] = datetime(2026, 6, 1, tzinfo=UTC)
    bind_fact_store(store)
    set_billing_user(7)
    profile: AssistantProfile = _profile()
    storage = InMemoryTopicStorage(max_length=20)
    topic = await storage.ensure_active(7, profile.id, "Общая")
    try:
        prepared = await _prepare_messages(
            7,
            profile.id,
            "новое",
            topic,
            storage,
            profile,
        )
        await ChatRuntimeMixin._attach_memory_block(object(), prepared)  # type: ignore[arg-type]
        await asyncio.sleep(0)
    finally:
        set_billing_user(None)
        bind_fact_store(None)
    system = str(prepared[0]["content"])
    assert "Пользователь любит чай" in system
    saved = await storage.get_history(7, profile.id, topic)
    assert all("Известные факты" not in str(item.get("content")) for item in saved)
    touched = next(row for row in store._rows.values() if row.user_id == 7)
    assert touched.last_used_at == datetime(2026, 6, 1, tzinfo=UTC)


def test_remember_phrase_becomes_a_fact() -> None:
    fact = explicit_memory_text("Запомни: я вегетарианец, живу в Казани")
    assert fact == "Пользователь: я вегетарианец, живу в Казани"
    assert explicit_memory_text("Куда поужинать и что по погоде?") is None


class _Orthogonal:
    async def embed(
        self, texts: Sequence[str], *, user_id: int | None = None
    ) -> tuple[tuple[float, ...], ...]:
        del texts, user_id
        return ((1.0, 0.0, 0.0),)


async def test_saved_fact_is_injected_when_question_does_not_match() -> None:
    store = FakeMemoryStorage(dim=3)
    await store.add(
        NewFact(
            user_id=7,
            fact="Пользователь вегетарианец и живёт в Казани",
            embedding=(0.0, 1.0, 0.0),
            embedding_model="baai/bge-m3",
            source_kind="dialogue",
        ),
        facts_limit=10,
    )
    await store.add(
        NewFact(
            user_id=7,
            fact="Длинный фрагмент сохранённого файла",
            embedding=(0.0, 1.0, 0.0),
            embedding_model="baai/bge-m3",
            source_kind="file",
        ),
        facts_limit=10,
    )
    block, ids = await _select_block(
        _Orthogonal(),
        store,
        7,
        "Куда поужинать и что по погоде?",
    )
    assert "Казани" in block
    assert "Известные факты из документов" in block
    assert "фрагмент" in block
    assert len(ids) == 2


async def test_chat_remember_is_written_before_the_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MEMORY_ENABLED", "1")

    class _Vectors:
        def __init__(self, assistant: object) -> None:
            del assistant

        async def embed(
            self, texts: Sequence[str], *, user_id: int | None = None
        ) -> tuple[tuple[float, ...], ...]:
            del texts, user_id
            return ((0.0, 1.0, 0.0),)

    monkeypatch.setattr("app.memory.embeddings.MemoryEmbeddings", _Vectors)
    store = FakeMemoryStorage(dim=3)
    bind_fact_store(store)
    try:
        from app.bot.runtime import _save_chat_memory

        await _save_chat_memory(
            object(),  # type: ignore[arg-type]
            7,
            "Запомни: я вегетарианец, живу в Казани",
        )
        rows = await store.list_active(7)
    finally:
        bind_fact_store(None)
    assert len(rows) == 1
    assert rows[0].source_kind == "explicit"
    assert "Казани" in rows[0].fact
