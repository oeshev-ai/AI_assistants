"""Временный демо-доступ: Redis-ключи, атомарная выдача и списание сообщений.

TTL ключа ``demo:pass:{user_id}`` — единственный признак истечения.
Проверок ``issued_at`` в Python нет: ключа нет — pass нет.
Без Redis хранилище отказывает, в память процесса pass не пишется.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import structlog

from app.infra.settings import get_settings

logger = structlog.get_logger("demo_pass")

IssueResult = Literal["ok", "active", "cooldown", "global_cap", "unavailable"]

DEMO_REQUEST_CALLBACK = "demo_pass:request"

# Инструменты, которые демо-ход не видит и не выполняет.
DEMO_BLOCKED_TOOLS = frozenset(
    {
        "generate_image",
        "edit_image",
        "generate_video",
        "transcribe_media",
        "synthesize_speech",
        "request_large_media_upload",
        "search_memory",
    }
)

_is_demo: ContextVar[bool] = ContextVar("demo_pass_is_demo", default=False)
_demo_actor: ContextVar[int | None] = ContextVar("demo_pass_actor", default=None)

# KEYS: pass, cooldown, hourly issues.
# ARGV: pass_ttl, messages, max_issues, hour_ttl, issued_at, cooldown_ttl.
_ISSUE_LUA = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  return 'active'
end
if redis.call('EXISTS', KEYS[2]) == 1 then
  return 'cooldown'
end
redis.call('SET', KEYS[3], 0, 'EX', ARGV[4], 'NX')
local n = redis.call('INCR', KEYS[3])
if n > tonumber(ARGV[3]) then
  redis.call('DECR', KEYS[3])
  return 'global_cap'
end
redis.call('HSET', KEYS[1], 'messages_left', ARGV[2], 'issued_at', ARGV[5])
redis.call('EXPIRE', KEYS[1], ARGV[1])
redis.call('SET', KEYS[2], '1', 'EX', ARGV[6])
return 'ok'
"""

# Один round-trip: два параллельных хода на последнем сообщении не спишут дважды.
_CONSUME_LUA = """
local left = redis.call('HGET', KEYS[1], 'messages_left')
if left == false then
  return nil
end
left = tonumber(left)
if left == nil or left <= 0 then
  return nil
end
return redis.call('HINCRBY', KEYS[1], 'messages_left', -1)
"""

# Возврат квоты, если после consume бюджет отказал и хода не было.
_RESTORE_LUA = """
if redis.call('EXISTS', KEYS[1]) == 0 then
  return nil
end
return redis.call('HINCRBY', KEYS[1], 'messages_left', 1)
"""


@dataclass(frozen=True, slots=True)
class PassState:
    messages_left: int
    expires_in: int


def set_demo_mode(enabled: bool) -> Token[bool]:
    """Помечает текущий апдейт как демо-ход."""
    return _is_demo.set(enabled)


def reset_demo_mode(token: Token[bool]) -> None:
    _is_demo.reset(token)


def set_demo_actor(user_id: int | None) -> Token[int | None]:
    """Id пользователя песочницы. В MAX/VK он не равен id чата."""
    return _demo_actor.set(user_id)


def reset_demo_actor(token: Token[int | None]) -> None:
    _demo_actor.reset(token)


def demo_actor_id(*, chat_id: int, user_id: int | None = None) -> int:
    """Ключ песочницы — user_id, не chat_id."""
    if user_id is not None:
        return user_id
    actor = _demo_actor.get()
    if actor is not None:
        return actor
    return chat_id


def is_demo_user() -> bool:
    return _is_demo.get()


def demo_pass_enabled() -> bool:
    settings = get_settings()
    if not settings.demo_pass_enabled:
        return False
    try:
        return bool(settings.capabilities.enabled("demo_pass"))
    except Exception:
        return False


def tool_allowed_for_turn(name: str) -> bool:
    """Демо-ход не исполняет медиа и поиск по памяти."""
    if not is_demo_user():
        return True
    return name not in DEMO_BLOCKED_TOOLS


def require_demo_pass_configured() -> None:
    """При включённом флаге нулевой бюджет или потолок выдач роняет процесс."""
    settings = get_settings()
    if not settings.demo_pass_enabled:
        return
    if not settings.capabilities.enabled("demo_pass"):
        logger.error(
            "demo_pass_profile_conflict",
            profile=settings.capabilities.profile,
            hint="DEMO_PASS_ENABLED=1 conflicts with a profile that turns demo_pass off",
        )
        raise SystemExit(1)
    if settings.demo_user_daily_budget_usd <= 0:
        logger.error(
            "demo_budget_required",
            hint="Set DEMO_USER_DAILY_BUDGET_USD above 0 when DEMO_PASS_ENABLED=1",
        )
        raise SystemExit(1)
    if settings.demo_global_daily_budget_usd <= 0:
        logger.error(
            "demo_global_budget_required",
            hint="Set DEMO_GLOBAL_DAILY_BUDGET_USD above 0 when DEMO_PASS_ENABLED=1",
        )
        raise SystemExit(1)
    if settings.demo_pass_max_issues_per_hour <= 0:
        logger.error(
            "demo_issues_cap_required",
            hint="Set DEMO_PASS_MAX_ISSUES_PER_HOUR above 0 when DEMO_PASS_ENABLED=1",
        )
        raise SystemExit(1)
    from app.storage.assistant_presets import get_preset

    preset = get_preset(settings.demo_persona_id)
    if preset is None:
        logger.error(
            "demo_persona_unknown",
            persona_id=settings.demo_persona_id,
        )
        raise SystemExit(1)
    caps = settings.capabilities
    missing = [name for name in preset.requires if not caps.enabled(name)]
    if missing:
        logger.error(
            "demo_persona_unavailable",
            persona_id=settings.demo_persona_id,
            missing=" ".join(missing),
        )
        raise SystemExit(1)


def _pass_key(user_id: int) -> str:
    return f"demo:pass:{user_id}"


def _cooldown_key(user_id: int) -> str:
    return f"demo:cooldown:{user_id}"


def _issues_key() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d%H")
    return f"demo:issues:{stamp}"


def _as_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode()
    return str(value)


class DemoPassStore:
    """Выдача и учёт demo pass в Redis состояния."""

    def __init__(self) -> None:
        self._redis: Any | None = None

    def attach_redis(self, redis_client: Any | None) -> None:
        self._redis = redis_client
        from app.infra.demo_sandbox import demo_sandbox

        demo_sandbox.attach_redis(redis_client)
        if redis_client is not None:
            logger.info("demo_pass_using_redis")
        else:
            logger.warning("demo_pass_redis_missing")

    def _client(self) -> Any | None:
        return self._redis

    async def issue(self, user_id: int) -> IssueResult:
        """ok | active | cooldown | global_cap. Атомарно через Lua."""
        redis = self._client()
        if redis is None:
            logger.error("demo_pass_issue_no_redis")
            return "unavailable"
        settings = get_settings()
        issued_at = str(int(datetime.now(UTC).timestamp()))
        try:
            raw = await redis.eval(
                _ISSUE_LUA,
                3,
                _pass_key(user_id),
                _cooldown_key(user_id),
                _issues_key(),
                settings.demo_pass_ttl_seconds,
                settings.demo_llm_messages,
                settings.demo_pass_max_issues_per_hour,
                3600,
                issued_at,
                settings.demo_pass_cooldown_seconds,
            )
        except Exception:
            logger.exception("demo_pass_issue_failed")
            return "unavailable"
        result = _as_text(raw)
        if result == "ok":
            from app.infra.demo_sandbox import demo_sandbox

            await demo_sandbox.seed(user_id)
            return "ok"
        if result in {"active", "cooldown", "global_cap"}:
            return result  # type: ignore[return-value]
        logger.error("demo_pass_issue_unexpected", result=result)
        return "unavailable"

    async def consume(self, user_id: int) -> int | None:
        """Списывает одно сообщение. ``None`` — pass нет или сообщения кончились."""
        redis = self._client()
        if redis is None:
            return None
        try:
            raw = await redis.eval(_CONSUME_LUA, 1, _pass_key(user_id))
        except Exception:
            logger.exception("demo_pass_consume_failed")
            return None
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    async def restore(self, user_id: int) -> int | None:
        """Возвращает одно сообщение, если ключ pass ещё жив."""
        redis = self._client()
        if redis is None:
            return None
        try:
            raw = await redis.eval(_RESTORE_LUA, 1, _pass_key(user_id))
        except Exception:
            logger.exception("demo_pass_restore_failed")
            return None
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    async def has_pass(self, user_id: int) -> bool:
        """Один ``EXISTS``: жив ли ключ pass. Для отсечения посторонних."""
        redis = self._client()
        if redis is None:
            return False
        try:
            return bool(await redis.exists(_pass_key(user_id)))
        except Exception:
            logger.exception("demo_pass_exists_failed")
            return False

    async def state(self, user_id: int) -> PassState | None:
        redis = self._client()
        if redis is None:
            return None
        key = _pass_key(user_id)
        try:
            ttl = int(await redis.ttl(key))
            if ttl == -2:
                return None
            raw_left = await redis.hget(key, "messages_left")
        except Exception:
            logger.exception("demo_pass_state_failed")
            return None
        if raw_left is None:
            return None
        try:
            left = int(raw_left)
        except (TypeError, ValueError):
            return None
        expires_in = ttl if ttl > 0 else 0
        return PassState(messages_left=max(0, left), expires_in=expires_in)

    async def cooldown_active(self, user_id: int) -> bool:
        redis = self._client()
        if redis is None:
            return False
        try:
            return bool(await redis.exists(_cooldown_key(user_id)))
        except Exception:
            logger.exception("demo_pass_cooldown_failed")
            return False

    async def cooldown_ttl(self, user_id: int) -> int:
        redis = self._client()
        if redis is None:
            return 0
        try:
            ttl = int(await redis.ttl(_cooldown_key(user_id)))
        except Exception:
            logger.exception("demo_pass_cooldown_ttl_failed")
            return 0
        return ttl if ttl > 0 else 0


demo_pass_store = DemoPassStore()
