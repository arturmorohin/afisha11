"""Фоновые задачи импорта и экспорта: общий пул потоков (ThreadPoolExecutor)."""
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable, Optional

log = logging.getLogger("afisha.jobs")

_pool: Optional[ThreadPoolExecutor] = None


def get_pool() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="afisha-job")
    return _pool


def submit(fn: Callable, *args, **kwargs) -> Future:
    def guarded():
        try:
            return fn(*args, **kwargs)
        except Exception:  # noqa: BLE001 - ошибка задачи пишется в журнал, поток не должен падать
            log.exception("Фоновая задача завершилась ошибкой")
            raise

    return get_pool().submit(guarded)


def shutdown_pool(wait: bool = True) -> None:
    global _pool
    pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=wait, cancel_futures=False)
