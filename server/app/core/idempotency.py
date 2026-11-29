"""Идемпотентность POST /orders и POST /orders/{id}/pay (4.8 ТЗ): повтор с тем же Idempotency-Key
в течение 24 часов возвращает прежний ответ.

Создание заказа и оплата хранят успешные ответы в PostgreSQL в одной транзакции с операцией;
создание мероприятия использует память процесса. Сохраняются только успешные ответы: после ошибки повтор выполняется заново.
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


def _execute_order_operation(conn, user_id: int, key: str, fp: str, action: Callable, *, creation: bool) -> Tuple[int, Any, Dict[str, str]]:
    """Создание или оплата и успешный ответ атомарны в одной транзакции PostgreSQL.

    Конкурирующий INSERT по тому же ключу ждёт окончания первой транзакции. Откат удаляет
    незавершённую запись; после commit другие процессы читают сохранённый ответ. В БД нет
    открытых значений ключа и токена. Для оплаты вызывается внутри run_tx с retries=0;
    создание заказа может повторять транзакцию только при откате (внешних эффектов нет).
    """
    from ..db import sql as q

    # Имена таблиц только из кода, не из запроса. Они разделяют области ключей операций.
    table = "order_creation_idempotency" if creation else "payment_idempotency"
    key_hash = hashlib.sha256(key.encode('utf-8')).hexdigest()
    params = {'user_id': user_id, 'key_hash': key_hash, 'fingerprint': fp}
    inserted = q.one(conn, f"""
        INSERT INTO {table} (user_id, key_hash, fingerprint, expires_at)
        VALUES (:user_id, :key_hash, :fingerprint, CURRENT_TIMESTAMP + interval '24 hours')
        ON CONFLICT (user_id, key_hash) DO UPDATE
           SET fingerprint = EXCLUDED.fingerprint, expires_at = EXCLUDED.expires_at,
               status_code = NULL, response_body = NULL
         WHERE {table}.expires_at <= CURRENT_TIMESTAMP
        RETURNING user_id
    """, params)
    if inserted is None:
        entry = q.one(conn, f"""
            SELECT fingerprint, status_code, response_body FROM {table}
             WHERE user_id = :user_id AND key_hash = :key_hash
        """, params)
        if entry is None or entry['status_code'] is None or entry['response_body'] is None:
            raise ApiError(503, 'idempotency_unavailable', HTTP_TITLES[503], 'Результат операции временно недоступен')
        if entry['fingerprint'] != fp:
            raise ApiError(422, 'idempotency_key_reused', HTTP_TITLES[422], 'Этот Idempotency-Key уже использован с другими данными запроса')
        headers = {'Idempotent-Replayed': 'true'}
        if creation:
            headers['Location'] = '/api/v1/orders/%d' % entry['response_body']['id']
        return entry['status_code'], entry['response_body'], headers
    status, body, headers = action(conn)
    q.execute(conn, f"""
        UPDATE {table} SET status_code = :status, response_body = CAST(:body AS jsonb)
         {", expires_at = clock_timestamp() + interval '24 hours'" if creation else ""}
         WHERE user_id = :user_id AND key_hash = :key_hash
    """, {**params, 'status': status, 'body': q.jb(body)})
    return status, body, headers


def execute_payment(conn, user_id: int, key: str, fp: str, action: Callable) -> Tuple[int, Any, Dict[str, str]]:
    return _execute_order_operation(conn, user_id, key, fp, action, creation=False)


def execute_order_creation(conn, user_id: int, key: str, fp: str, action: Callable) -> Tuple[int, Any, Dict[str, str]]:
    return _execute_order_operation(conn, user_id, key, fp, action, creation=True)
