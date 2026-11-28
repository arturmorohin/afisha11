"""Ограничение частоты запросов (4.8 ТЗ): скользящее окно в памяти процесса.

100 запросов в минуту на пользователя (для гостя — на адрес), вход и регистрация — 10 в минуту с одного адреса.
Состояние хранится в памяти одного процесса: сервер запускается в одном процессе (см. README).
"""
import time
from collections import deque
from typing import Callable, Deque, Dict, Tuple


class SlidingWindowLimiter:
    def __init__(self, limit: int, window: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.limit = limit
        self.window = window
        self._clock = clock
        self._hits: Dict[str, Deque[float]] = {}
        self._calls = 0

    @property
    def enabled(self) -> bool:
        return self.limit > 0

    def hit(self, key: str) -> Tuple[bool, int, int]:
        """Учитывает запрос. Возвращает (разрешён, осталось, секунд до освобождения)."""
        if not self.enabled:
            return True, 0, 0
        now = self._clock()
        self._calls += 1
        if self._calls % 2000 == 0:
            self._cleanup(now)
        dq = self._hits.get(key)
        if dq is None:
            dq = self._hits[key] = deque()
        edge = now - self.window
        while dq and dq[0] <= edge:
            dq.popleft()
        if len(dq) >= self.limit:
            retry = int(dq[0] + self.window - now) + 1
            return False, 0, max(1, retry)
        dq.append(now)
        return True, self.limit - len(dq), 0

    def reset(self) -> None:
        self._hits.clear()

    def _cleanup(self, now: float) -> None:
        edge = now - self.window
        for key in [k for k, dq in self._hits.items() if not dq or dq[-1] <= edge]:
            del self._hits[key]
