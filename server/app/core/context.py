"""Общие объекты процесса: настройки, ограничитель частоты. Создаются фабрикой приложения."""
from dataclasses import dataclass, field
from typing import Optional

from .config import Settings
from .ratelimit import SlidingWindowLimiter


@dataclass
class AppContext:
    settings: Settings
    limiter: SlidingWindowLimiter
    auth_limiter: SlidingWindowLimiter
    scheduler: Optional[object] = None
    started_at: float = 0.0
    schema_version: Optional[str] = None
    extra: dict = field(default_factory=dict)


_ctx: Optional[AppContext] = None


def set_context(ctx: AppContext) -> None:
    global _ctx
    _ctx = ctx


def get_context() -> AppContext:
    if _ctx is None:
        raise RuntimeError("Приложение не инициализировано")
    return _ctx


def get_settings() -> Settings:
    return get_context().settings
