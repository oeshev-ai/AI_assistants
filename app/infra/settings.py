"""Единое чтение переменных окружения приложения.

Имена, значения по умолчанию и разбор живут здесь. До ``require_valid_settings``
свойства читают ``os.environ`` при обращении, поэтому ``monkeypatch.setenv``
в тестах виден. После успешной проверки старт замораживает снимок, и горячий
цикл больше не трогает окружение. ``load_dotenv`` не перезаписывает уже
заданные переменные и вызывается только со старта процесса, не при импорте.

``REDIS_MAXMEMORY`` и ``APP_IMAGE`` читает только Compose, их здесь нет.
``REDIS_PASSWORD`` нужен процессу: в production пустое значение завершает старт.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from assistant_core.config.capabilities import Capabilities

import structlog
from assistant_core.config.core_settings import (
    CoreSettings,
    _int_at_least,
    _int_between,
    _non_negative_int,
    _optional_float,
    _positive_int,
    _strict_flag,
    _stripped,
    getenv,
)
from dotenv import load_dotenv

logger = structlog.get_logger("settings")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_TELEGRAM_GET_FILE_MAX_MB = 20


def load_project_dotenv() -> None:
    """Подхватывает ``.env`` проекта, затем ``.env`` из текущего каталога."""
    load_dotenv(_PROJECT_ROOT / ".env")
    load_dotenv()


class Settings(CoreSettings):
    """До заморозки свойства читают окружение, после — только снимок."""

    def __getattribute__(self, name: str) -> Any:
        snapshot = _snapshot
        if snapshot is not None and name in snapshot:
            return snapshot[name]
        return object.__getattribute__(self, name)

    @property
    def memory_file_facts_inline(self) -> bool:
        """TG runs file facts inline when the queue is absent."""
        return _strict_flag("MEMORY_FILE_FACTS_INLINE", True)

    @property
    def telegram_bot_token(self) -> str:
        return _stripped("TELEGRAM_BOT_TOKEN")

    @property
    def telegram_allowed_user_ids(self) -> str:
        return getenv("TELEGRAM_ALLOWED_USER_IDS", "") or ""

    @property
    def power_user_ids(self) -> frozenset[int]:
        """Свои пользователи. Пусто — никого. Чужой id вне allowlist роняет старт."""
        raw = _stripped("POWER_USER_IDS")
        if not raw:
            return frozenset()
        from app.infra.access import parse_allowed_user_ids

        parsed = parse_allowed_user_ids(raw)
        allowed = parse_allowed_user_ids(self.telegram_allowed_user_ids)
        extra = parsed - allowed
        if extra:
            logger.error("power_user_ids_outside_allowlist", ids=sorted(extra))
            raise SystemExit(1)
        return parsed

    @property
    def demo_pass_enabled(self) -> bool:
        return _strict_flag("DEMO_PASS_ENABLED", False)

    @property
    def demo_pass_ttl_seconds(self) -> int:
        return _positive_int("DEMO_PASS_TTL_SECONDS", 1800)

    @property
    def demo_pass_messages(self) -> int:
        return _non_negative_int("DEMO_PASS_MESSAGES", 0)

    @property
    def demo_tour_llm_messages(self) -> int:
        """Платные ходы тура. Пусто — min(3, DEMO_PASS_MESSAGES). Потолок 3."""
        raw = _stripped("DEMO_TOUR_LLM_MESSAGES")
        if not raw:
            return min(3, self.demo_pass_messages)
        value = _non_negative_int("DEMO_TOUR_LLM_MESSAGES", 0)
        if value > 3:
            raise ValueError(f"DEMO_TOUR_LLM_MESSAGES={value} должен быть от 0 до 3")
        return value

    @property
    def demo_tour_fixtures(self) -> bool:
        return _strict_flag("DEMO_TOUR_FIXTURES", True)

    @property
    def capabilities(self) -> Capabilities:
        from assistant_core.config.capabilities import (
            TG_CAPABILITY_NAMES,
            load_capabilities,
        )

        return load_capabilities(self, extra_names=TG_CAPABILITY_NAMES)

    @property
    def demo_llm_messages(self) -> int:
        """Квота LLM-ходов на pass. Навигация и fixture её не списывают."""
        return self.demo_tour_llm_messages

    @property
    def demo_pass_cooldown_seconds(self) -> int:
        return _positive_int("DEMO_PASS_COOLDOWN_SECONDS", 86400)

    @property
    def demo_pass_max_issues_per_hour(self) -> int:
        return _non_negative_int("DEMO_PASS_MAX_ISSUES_PER_HOUR", 50)

    @property
    def demo_user_daily_budget_usd(self) -> float:
        return _optional_float("DEMO_USER_DAILY_BUDGET_USD", 0.20)

    @property
    def demo_global_daily_budget_usd(self) -> float:
        return _optional_float("DEMO_GLOBAL_DAILY_BUDGET_USD", 2.0)

    @property
    def demo_text_rate_limit(self) -> int:
        return _int_at_least("DEMO_TEXT_RATE_LIMIT", 5, 1)

    @property
    def demo_text_rate_window_sec(self) -> int:
        return _int_at_least("DEMO_TEXT_RATE_WINDOW_SEC", 60, 1)

    @property
    def demo_lead_notify_chat_id(self) -> int | None:
        raw = _stripped("DEMO_LEAD_NOTIFY_CHAT_ID")
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError as exc:
            raise ValueError(
                f"DEMO_LEAD_NOTIFY_CHAT_ID={raw!r} не целое число"
            ) from exc

    @property
    def demo_persona_id(self) -> str:
        return _stripped("DEMO_PERSONA_ID", "helper") or "helper"

    @property
    def memory_file_max_mb(self) -> int:
        # getFile у Telegram около 20 МБ. Больше бот не скачает, поэтому
        # кнопка сохранения не должна обещать файл крупнее этого потолка.
        configured = _int_between("MEMORY_FILE_MAX_MB", 20, 1, 200)
        if configured <= _TELEGRAM_GET_FILE_MAX_MB:
            return configured
        logger.warning(
            "memory_file_max_mb_clamped",
            configured=configured,
            limit=_TELEGRAM_GET_FILE_MAX_MB,
        )
        return _TELEGRAM_GET_FILE_MAX_MB

    @property
    def upload_legacy_presign(self) -> bool:
        return _strict_flag("UPLOAD_LEGACY_PRESIGN", False)


_SETTINGS = Settings()
_snapshot: dict[str, object] | None = None


def get_settings() -> Settings:
    """Общий объект настроек. После старта отдаёт замороженный снимок."""
    return _SETTINGS


def reset_settings_cache() -> None:
    """Сбрасывает снимок. Нужен тестам между проверками окружения."""
    global _snapshot
    _snapshot = None


def bind_core() -> None:
    """Привязывает синглтон приложения к ядру. Второй инстанс ядро не создаёт."""
    from assistant_core.config import bind
    from assistant_core.config.access import bind_access
    from assistant_core.config.capabilities import bind_capability_profiles
    from assistant_core.config.sandbox import bind_sandbox, bind_sandbox_metrics
    from assistant_core.memory.runtime import bind_memory_runtime
    from assistant_core.prompts import bind_prompts

    from app.infra import access as access_mod
    from app.infra.llm_port import as_llm_port
    from app.infra.metrics import DEMO_GLOBAL_BUDGET_REMAINING, note_demo_spend
    from app.memory.notices import watch_file_facts
    from app.memory.runtime_ports import (
        EXTRACT_GUARD,
        FILE_FACTS_ENQUEUE,
        FILE_FACTS_GUARD,
        SANDBOX,
    )
    from app.prompts import PROMPT_ROOT, overlay_dir

    bind(_SETTINGS)
    bind_prompts(PROMPT_ROOT, overlay_dir())
    overlay = _PROJECT_ROOT / "capability_profiles.json"
    bind_capability_profiles(overlay if overlay.is_file() else None)
    bind_access(access_mod)
    bind_sandbox(SANDBOX)
    bind_memory_runtime(
        extract_guard=EXTRACT_GUARD,
        file_facts_guard=FILE_FACTS_GUARD,
        enqueue=FILE_FACTS_ENQUEUE,
        watch_file_facts=watch_file_facts,
        llm_adapter=as_llm_port,
    )
    bind_sandbox_metrics(
        note_spend=note_demo_spend,
        set_remaining=DEMO_GLOBAL_BUDGET_REMAINING.set,
    )


def _settings_properties() -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for cls in Settings.__mro__:
        for name, attr in vars(cls).items():
            if name in seen or not isinstance(attr, property):
                continue
            seen.add(name)
            names.append(name)
    return names


def require_valid_settings() -> None:
    """Читает все настройки один раз. Опечатка завершает процесс до polling.

    Успешный проход замораживает значения: дальнейшие обращения не читают
    ``os.environ``.
    """
    global _snapshot
    previous = _snapshot
    _snapshot = None
    settings = get_settings()
    loaded: dict[str, object] = {}
    problems: list[str] = []
    for name in _settings_properties():
        try:
            loaded[name] = getattr(settings, name)
        except ValueError as exc:
            problems.append(str(exc))
    if problems:
        _snapshot = previous
        for item in problems:
            logger.error("invalid_setting", error=item)
        raise SystemExit(1)
    from assistant_core.config.capabilities import validate_capabilities

    try:
        validate_capabilities(loaded["capabilities"], settings)
    except SystemExit:
        _snapshot = previous
        raise
    _snapshot = loaded
    from assistant_core.memory.effective import memory_effective_payload

    logger.info("memory_effective", **memory_effective_payload(settings))
    from app.infra.capability_log import log_startup_capabilities

    log_startup_capabilities(settings)
