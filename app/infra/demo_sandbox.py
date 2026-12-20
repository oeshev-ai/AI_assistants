"""Песочница демо-тура: темы и история под ``demo:sandbox:``, TTL pass.

Общие ключи персон и тем не пишутся. Без Redis чтение отдаёт fixture,
запись отказывает.
"""

from __future__ import annotations

import json
from typing import Any

import structlog

from app.infra.settings import get_settings

logger = structlog.get_logger("demo_sandbox")

SANDBOX_TOPICS: tuple[dict[str, str], ...] = (
    {"id": "demo-general", "name": "Общая"},
    {"id": "demo-trip", "name": "План поездки"},
    {"id": "demo-code", "name": "Разбор кода"},
)

SANDBOX_HISTORY: dict[str, list[dict[str, str]]] = {
    "demo-general": [
        {"role": "user", "content": "Что умеет этот бот?"},
        {
            "role": "assistant",
            "content": "Текст, картинки, голос и память. В демо можно пройти экраны.",
        },
    ],
    "demo-trip": [
        {"role": "user", "content": "Собери план на выходные в Казани."},
        {
            "role": "assistant",
            "content": "День 1 — Кремль и Баумана. День 2 — Свияжск.",
        },
    ],
    "demo-code": [
        {"role": "user", "content": "Почему этот цикл квадратичный?"},
        {
            "role": "assistant",
            "content": "Вложенный поиск по списку даёт O(n²). Лучше словарь.",
        },
    ],
}


def _topics_key(user_id: int) -> str:
    return f"demo:sandbox:{user_id}:topics"


def _active_key(user_id: int) -> str:
    return f"demo:sandbox:{user_id}:active"


def _history_key(user_id: int, topic_id: str) -> str:
    return f"demo:sandbox:{user_id}:history:{topic_id}"


class DemoSandbox:
    """Состояние тура одного пользователя. Ключи истекают вместе с pass."""

    def __init__(self) -> None:
        self._redis: Any | None = None

    def attach_redis(self, redis_client: Any | None) -> None:
        self._redis = redis_client

    def _client(self) -> Any | None:
        return self._redis

    async def _ttl(self, user_id: int) -> int:
        """Остаток жизни pass. Полный TTL заново не выдаём."""
        from app.infra.demo_pass import demo_pass_store

        state = await demo_pass_store.state(user_id)
        if state is not None and state.expires_in > 0:
            return state.expires_in
        return max(1, get_settings().demo_pass_ttl_seconds)

    async def seed(self, user_id: int) -> None:
        """Кладёт 3 темы и fixture-историю. Повторный вызов обновляет TTL."""
        redis = self._client()
        if redis is None:
            logger.error("demo_sandbox_seed_no_redis")
            return
        ttl = await self._ttl(user_id)
        try:
            pipe = redis.pipeline(transaction=True)
            pipe.set(_topics_key(user_id), json.dumps(list(SANDBOX_TOPICS)), ex=ttl)
            pipe.set(_active_key(user_id), SANDBOX_TOPICS[0]["id"], ex=ttl)
            for topic_id, history in SANDBOX_HISTORY.items():
                pipe.set(
                    _history_key(user_id, topic_id),
                    json.dumps(history),
                    ex=ttl,
                )
            await pipe.execute()
        except Exception:
            logger.exception("demo_sandbox_seed_failed")

    async def _ensure(self, user_id: int) -> None:
        redis = self._client()
        if redis is None:
            return
        try:
            if not await redis.exists(_topics_key(user_id)):
                await self.seed(user_id)
        except Exception:
            logger.exception("demo_sandbox_ensure_failed")

    async def list_topics(self, user_id: int) -> list[dict[str, str]]:
        await self._ensure(user_id)
        redis = self._client()
        if redis is None:
            return [dict(item) for item in SANDBOX_TOPICS]
        try:
            raw = await redis.get(_topics_key(user_id))
        except Exception:
            logger.exception("demo_sandbox_list_failed")
            return [dict(item) for item in SANDBOX_TOPICS]
        if not raw:
            return [dict(item) for item in SANDBOX_TOPICS]
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return [dict(item) for item in SANDBOX_TOPICS]
        if not isinstance(parsed, list):
            return [dict(item) for item in SANDBOX_TOPICS]
        topics: list[dict[str, str]] = []
        for item in parsed:
            if isinstance(item, dict) and item.get("id") and item.get("name"):
                topics.append({"id": str(item["id"]), "name": str(item["name"])})
        return topics or [dict(item) for item in SANDBOX_TOPICS]

    async def active_topic(self, user_id: int) -> str:
        await self._ensure(user_id)
        redis = self._client()
        fallback = SANDBOX_TOPICS[0]["id"]
        if redis is None:
            return fallback
        try:
            raw = await redis.get(_active_key(user_id))
        except Exception:
            logger.exception("demo_sandbox_active_failed")
            return fallback
        return str(raw) if raw else fallback

    async def set_active_topic(self, user_id: int, topic_id: str) -> None:
        """Пишет только ключ песочницы, не общее хранилище тем."""
        topics = await self.list_topics(user_id)
        known = {item["id"] for item in topics}
        if topic_id not in known:
            raise ValueError("Тема не найдена.")
        redis = self._client()
        if redis is None:
            return
        try:
            await redis.set(_active_key(user_id), topic_id, ex=await self._ttl(user_id))
        except Exception:
            logger.exception("demo_sandbox_set_active_failed")

    async def append_history(
        self, user_id: int, topic_id: str, role: str, content: str
    ) -> None:
        rows = await self.history(user_id, topic_id)
        rows.append({"role": role, "content": content})
        redis = self._client()
        if redis is None:
            return
        try:
            await redis.set(
                _history_key(user_id, topic_id),
                json.dumps(rows[-20:]),
                ex=await self._ttl(user_id),
            )
        except Exception:
            logger.exception("demo_sandbox_append_failed")

    async def history(self, user_id: int, topic_id: str) -> list[dict[str, str]]:
        await self._ensure(user_id)
        redis = self._client()
        fallback = list(SANDBOX_HISTORY.get(topic_id, SANDBOX_HISTORY["demo-general"]))
        if redis is None:
            return fallback
        try:
            raw = await redis.get(_history_key(user_id, topic_id))
        except Exception:
            logger.exception("demo_sandbox_history_failed")
            return fallback
        if not raw:
            return fallback
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return fallback
        if not isinstance(parsed, list):
            return fallback
        rows: list[dict[str, str]] = []
        for item in parsed:
            if isinstance(item, dict) and item.get("role") and item.get("content"):
                rows.append(
                    {"role": str(item["role"]), "content": str(item["content"])}
                )
        return rows or fallback

    async def ttl(self, user_id: int) -> int:
        redis = self._client()
        if redis is None:
            return -2
        try:
            return int(await redis.ttl(_topics_key(user_id)))
        except Exception:
            logger.exception("demo_sandbox_ttl_failed")
            return -2


demo_sandbox = DemoSandbox()
