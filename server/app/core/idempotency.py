"""Идемпотентность POST /orders и POST /orders/{id}/pay (4.8 ТЗ): повтор с тем же Idempotency-Key
в течение 24 часов возвращает прежний ответ.

Хранилище — в памяти процесса (в схеме БД нет таблицы для ключей); сервер запускается в одном процессе.
Сохраняются только успешные ответы: после ошибки повтор с тем же ключом выполняется заново.
"""
import hashlib
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

from .errors import ApiError, HTTP_TITLES

TTL_SECONDS = 24 * 3600
_KEY_RE = re.compile(r"^[A-Za-z0-9._:\-]{8,128}$")


@dataclass
class _Entry:
    fingerprint: str
    created: float
    done: bool = False
    status: int = 200
    body: Any = None
    headers: Optional[Dict[str, str]] = None


class IdempotencyStore:
    def __init__(self, ttl: int = TTL_SECONDS, clock: Callable[[], float] = time.time):
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._items: Dict[Tuple[int, str, str], _Entry] = {}

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def _purge(self, now: float) -> None:
        for k in [k for k, e in self._items.items() if now - e.created > self._ttl]:
            del self._items[k]

    def begin(self, user_id: int, scope: str, key: str, fingerprint: str) -> Tuple[str, Optional[_Entry]]:
        """Возвращает ("new", None), ("replay", запись), ("busy", None) или ("conflict", None)."""
        now = self._clock()
        ident = (user_id, scope, key)
        with self._lock:
            if len(self._items) > 5000:
                self._purge(now)
            entry = self._items.get(ident)
            if entry is not None and now - entry.created > self._ttl:
                entry = None
            if entry is None:
                self._items[ident] = _Entry(fingerprint, now)
                return "new", None
            if entry.fingerprint != fingerprint:
                return "conflict", None
            if not entry.done:
                return "busy", None
            return "replay", entry

    def finish(self, user_id: int, scope: str, key: str, status: int, body: Any, headers: Optional[Dict[str, str]]) -> None:
        with self._lock:
            entry = self._items.get((user_id, scope, key))
            if entry is not None:
                entry.done, entry.status, entry.body, entry.headers = True, status, body, headers

    def abort(self, user_id: int, scope: str, key: str) -> None:
        with self._lock:
            self._items.pop((user_id, scope, key), None)


store = IdempotencyStore()


def valid_key(key: Optional[str]) -> Optional[str]:
    if key is None:
        return None
    key = key.strip()
    if not _KEY_RE.match(key):
        raise ApiError(400, "bad_idempotency_key", HTTP_TITLES[400],
                       "Idempotency-Key: от 8 до 128 символов (латиница, цифры, . _ : -)")
    return key


def fingerprint(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def execute(user_id: int, scope: str, key: Optional[str], fp: str,
            action: Callable[[], Tuple[int, Any, Dict[str, str]]]) -> Tuple[int, Any, Dict[str, str]]:
    """Выполняет action() один раз на пару «пользователь + ключ». Возвращает (статус, тело, заголовки).

    Без ключа действие выполняется как обычно. Повтор с тем же ключом и теми же данными отдаёт прежний ответ с
    заголовком Idempotent-Replayed: true; тот же ключ с другими данными — 422; повтор, пока первый запрос ещё
    выполняется, — 409 с Retry-After. Ошибочный ответ ключ не занимает."""
    if key is None:
        return action()
    state, entry = store.begin(user_id, scope, key, fp)
    if state == "replay":
        headers = dict(entry.headers or {})
        headers["Idempotent-Replayed"] = "true"
        return entry.status, entry.body, headers
    if state == "conflict":
        raise ApiError(422, "idempotency_key_reused", HTTP_TITLES[422], "Этот Idempotency-Key уже использован с другими данными запроса")
    if state == "busy":
        raise ApiError(409, "idempotency_in_progress", HTTP_TITLES[409],
                       "Запрос с этим Idempotency-Key ещё выполняется; повторите чуть позже", headers={"Retry-After": "1"})
    try:
        status, body, headers = action()
    except BaseException:
        store.abort(user_id, scope, key)
        raise
    store.finish(user_id, scope, key, status, body, headers)
    return status, body, headers
