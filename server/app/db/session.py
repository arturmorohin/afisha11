"""Подключение к PostgreSQL и транзакции (4.6.3 ТЗ).

Каждая операция изменения выполняется в одной транзакции: фиксация при успехе, откат при ошибке. Перед операцией
в транзакцию передаётся идентификатор пользователя (set_config('afisha.user_id', …, true)) — по нему триггеры
пишут автора в аудит. При сбое сериализации (40001) и взаимной блокировке (40P01) транзакция повторяется до трёх
раз с паузами 50, 150 и 450 мс, затем возвращается 503. Прикладные ошибки (UAxxx, ApiError) не повторяются.
"""
import logging
import threading
import time
from typing import Callable, Optional, TypeVar

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError

from ..core.errors import sqlstate_of

log = logging.getLogger("afisha.db")

T = TypeVar("T")
RETRY_STATES = ("40001", "40P01")
RETRY_DELAYS = (0.05, 0.15, 0.45)

_engine: Optional[Engine] = None
_engine_lock = threading.Lock()


def make_engine(dsn: str, pool_size: int = 10, max_overflow: int = 10, statement_timeout_ms: int = 30000) -> Engine:
    options = "-c search_path=afisha,public -c TimeZone=UTC -c statement_timeout=%d -c idle_in_transaction_session_timeout=120000" % statement_timeout_ms
    return create_engine(
        dsn,
        pool_size=pool_size,
        max_overflow=max_overflow,
        hide_parameters=True,  # SQL может содержать ключи/секреты как связанные параметры

        pool_pre_ping=True,
        pool_recycle=1800,
        pool_timeout=10,
        connect_args={"options": options, "application_name": "afisha11-server"},
    )


def init_engine(dsn: str, **kwargs) -> Engine:
    """Создаёт общий пул соединений (повторный вызов заменяет прежний)."""
    global _engine
    with _engine_lock:
        old, _engine = _engine, make_engine(dsn, **kwargs)
    if old is not None:
        old.dispose()
    return _engine


def get_engine() -> Engine:
    if _engine is None:
        raise RuntimeError("Подключение к БД не инициализировано")
    return _engine


def dispose_engine() -> None:
    global _engine
    with _engine_lock:
        eng, _engine = _engine, None
    if eng is not None:
        eng.dispose()


def run_tx(fn: Callable[[Connection], T], *, user_id: Optional[int] = None, readonly: bool = False,
           isolation: Optional[str] = None, retries: int = 3, timeout_ms: Optional[int] = None,
           ip: Optional[str] = None) -> T:
    """Выполняет fn(conn) в одной транзакции с повтором при 40001/40P01.

    readonly — транзакция только для чтения; isolation — например "REPEATABLE READ" (единый снимок для выгрузок);
    timeout_ms — свой предел времени запросов (импорт и выгрузки); ip — адрес клиента для записей аудита.
    """
    engine = get_engine()
    attempt = 0
    while True:
        try:
            with engine.connect() as conn:
                if readonly or isolation:
                    conn = conn.execution_options(isolation_level=isolation or "READ COMMITTED", postgresql_readonly=readonly)
                with conn.begin():
                    if timeout_ms is not None:
                        conn.execute(text("SELECT set_config('statement_timeout', :v, true)"), {"v": str(timeout_ms)})
                    if user_id is not None:
                        conn.execute(text("SELECT set_config('afisha.user_id', :u, true)"), {"u": str(int(user_id))})
                    if ip:
                        # Основной триггер V007/V013 читает именно afisha.ip.
                        conn.execute(text("SELECT set_config('afisha.ip', :ip, true)"), {"ip": ip})
                    return fn(conn)
        except DBAPIError as exc:
            if sqlstate_of(exc) in RETRY_STATES and attempt < retries:
                delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
                attempt += 1
                log.warning("Транзакция повторена (%d/%d) после %s", attempt, retries, sqlstate_of(exc))
                time.sleep(delay)
                continue
            raise


def read_tx(fn: Callable[[Connection], T]) -> T:
    """Короткая транзакция только для чтения."""
    return run_tx(fn, readonly=True)


def ping() -> bool:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False
