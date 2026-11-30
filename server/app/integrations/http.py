"""Общий клиент внешних API (глава 4.9 ТЗ).

Настройки источника берутся из таблицы api_source: адрес, таймаут, число повторов и пауза между ними, ограничение
частоты (запросов в секунду), срок хранения кеша, User-Agent. Ответ сохраняется в api_cache, каждая попытка
записывается в api_request_log. Если источник недоступен, а в кеше есть устаревший ответ, возвращается он
(с пометкой stale), иначе — ошибка 503 в формате problem+json.

Запись в кеш и журнал выполняется отдельными короткими транзакциями: сбой записи журнала не должен ломать запрос
пользователя, а долгий HTTP-запрос не должен держать соединение с БД.
"""
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Mapping, Optional
from urllib.parse import urlencode

from sqlalchemy.exc import SQLAlchemyError

from ..core.errors import ApiError
from ..db import session
from ..db.sql import execute, jb, one

log = logging.getLogger("afisha.integrations")

MAX_BODY_BYTES = 8 * 1024 * 1024
SOURCE_CONFIG_SECONDS = 30
MAX_RETRY_PAUSE_SEC = 10.0
MAX_RETRY_AFTER_SEC = 5.0


class TransportError(Exception):
    """Сбой передачи данных (таймаут, обрыв соединения, слишком большой ответ)."""

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class TransportResponse:
    status: int
    body: bytes = b""
    headers: Dict[str, str] = field(default_factory=dict)


# Транспорт: (url, params, headers, timeout_sec) -> TransportResponse. В тестах подменяется функцией без сети.
Transport = Callable[[str, Mapping[str, Any], Mapping[str, str], float], TransportResponse]


class ExternalApiError(ApiError):
    """Внешний источник не дал годного ответа."""

    def __init__(self, source: str, name: str, reason: str, status: int = 503, upstream_status: Optional[int] = None):
        code = "external_unavailable" if status == 503 else "external_bad_response"
        title = "Внешний источник недоступен" if status == 503 else "Внешний источник вернул некорректный ответ"
        super().__init__(status, code, title, "Источник «%s»: %s" % (name, reason),
                         extra={"source": source, "upstream_status": upstream_status})
        self.source = source
        self.upstream_status = upstream_status


@dataclass(frozen=True)
class SourceConfig:
    id: int
    code: str
    name: str
    base_url: str
    auth_type: str
    api_key: Optional[str]
    user_agent: Optional[str]
    timeout_sec: int
    retry_count: int
    retry_delay_ms: int
    rate_limit_per_sec: float
    cache_ttl_sec: int
    is_enabled: bool


@dataclass
class ApiResult:
    data: Any
    source: str
    from_cache: bool = False
    stale: bool = False
    fetched_at: Optional[datetime] = None
    http_status: Optional[int] = 200


# ---------------------------------------------------------------- транспорт requests

_session = None
_session_lock = threading.Lock()


def _requests_session():
    global _session
    with _session_lock:
        if _session is None:
            import requests
            from requests.adapters import HTTPAdapter

            s = requests.Session()
            adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
            s.mount("https://", adapter)
            s.mount("http://", adapter)
            _session = s
        return _session


def requests_transport(url: str, params: Mapping[str, Any], headers: Mapping[str, str], timeout: float) -> TransportResponse:
    import requests

    try:
        with _requests_session().get(url, params=dict(params), headers=dict(headers),
                                      timeout=(min(5.0, float(timeout)), float(timeout)), stream=True) as resp:
            chunks, size = [], 0
            for chunk in resp.iter_content(chunk_size=65536):
                size += len(chunk)
                if size > MAX_BODY_BYTES:
                    raise TransportError("ответ больше %d МиБ" % (MAX_BODY_BYTES // 1048576), retryable=False)
                chunks.append(chunk)
            return TransportResponse(resp.status_code, b"".join(chunks), {k.lower(): v for k, v in resp.headers.items()})
    except requests.Timeout as exc:
        raise TransportError("таймаут %s с" % timeout) from exc
    except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as exc:
        raise TransportError("нет соединения (%s)" % exc.__class__.__name__) from exc
    except requests.RequestException as exc:
        raise TransportError("ошибка запроса (%s)" % exc.__class__.__name__, retryable=False) from exc


# ---------------------------------------------------------------- настройка и ограничитель частоты

_secret_key: Optional[str] = None
_transport: Transport = requests_transport
_sleep: Callable[[float], None] = time.sleep


def configure(secret_key: Optional[str] = None, transport: Optional[Transport] = None,
              sleep: Optional[Callable[[float], None]] = None) -> None:
    """Задаёт ключ шифрования (для API-ключей источников), транспорт и функцию паузы (подменяются в тестах)."""
    global _secret_key, _transport, _sleep
    if secret_key is not None:
        _secret_key = secret_key
    if transport is not None:
        _transport = transport
    if sleep is not None:
        _sleep = sleep


def reset() -> None:
    """Возвращает боевые значения транспорта и паузы, сбрасывает кеш настроек и ограничитель."""
    global _transport, _sleep
    _transport, _sleep = requests_transport, time.sleep
    invalidate_sources()
    gate.reset()


class RateGate:
    """Выдаёт временные «слоты» запросов: между запросами к одному источнику проходит не меньше 1/rate секунд."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._lock = threading.Lock()
        self._next: Dict[str, float] = {}
        self._clock = clock

    def wait(self, code: str, per_sec: float) -> float:
        interval = (1.0 / per_sec) if per_sec and per_sec > 0 else 0.0
        with self._lock:
            now = self._clock()
            slot = max(now, self._next.get(code, 0.0))
            self._next[code] = slot + interval
        delay = slot - now
        if delay > 0:
            _sleep(delay)
        return max(delay, 0.0)

    def reset(self) -> None:
        with self._lock:
            self._next.clear()


gate = RateGate()

_sources: Dict[str, "tuple[float, SourceConfig]"] = {}
_sources_lock = threading.Lock()


def invalidate_sources() -> None:
    with _sources_lock:
        _sources.clear()


def load_source(code: str, fresh: bool = False) -> SourceConfig:
    now = time.monotonic()
    if not fresh:
        with _sources_lock:
            hit = _sources.get(code)
            if hit and now - hit[0] < SOURCE_CONFIG_SECONDS:
                return hit[1]

    def work(conn):
        return one(conn, """
            SELECT id, code, name, base_url, auth_type, user_agent, timeout_sec, retry_count, retry_delay_ms,
                   rate_limit_per_sec, cache_ttl_sec, is_enabled,
                   CASE WHEN api_key_encrypted IS NOT NULL AND :secret <> ''
                        THEN pgp_sym_decrypt(api_key_encrypted, :secret) END AS api_key
              FROM api_source WHERE code = :code""", {"code": code, "secret": _secret_key or ""})

    try:
        row = session.read_tx(work)
    except SQLAlchemyError:
        log.warning("Не удалось расшифровать ключ источника %s, запрос выполняется без ключа", code)
        row = session.read_tx(lambda c: one(c, """
            SELECT id, code, name, base_url, auth_type, user_agent, timeout_sec, retry_count, retry_delay_ms,
                   rate_limit_per_sec, cache_ttl_sec, is_enabled, NULL AS api_key FROM api_source WHERE code = :code""",
                                            {"code": code}))
    if row is None:
        raise ApiError(503, "source_unknown", "Внешний источник не настроен", "Источник %r не найден в таблице api_source" % code)
    cfg = SourceConfig(
        id=row["id"], code=row["code"], name=row["name"], base_url=row["base_url"].rstrip("/"), auth_type=row["auth_type"],
        api_key=row.get("api_key"), user_agent=row.get("user_agent"), timeout_sec=int(row["timeout_sec"]),
        retry_count=int(row["retry_count"]), retry_delay_ms=int(row["retry_delay_ms"]),
        rate_limit_per_sec=float(row["rate_limit_per_sec"]), cache_ttl_sec=int(row["cache_ttl_sec"]),
        is_enabled=bool(row["is_enabled"]),
    )
    with _sources_lock:
        _sources[code] = (now, cfg)
    return cfg


# ---------------------------------------------------------------- кеш и журнал

def cache_key(url: str, params: Mapping[str, Any]) -> str:
    """Ключ кеша: SHA-256 от метода, адреса и упорядоченных параметров (ключи API в него не входят)."""
    canon = json.dumps(sorted((str(k), str(v)) for k, v in params.items() if v is not None), ensure_ascii=False)
    return hashlib.sha256(("GET\n%s\n%s" % (url, canon)).encode("utf-8")).hexdigest()


def _public_url(url: str, params: Mapping[str, Any]) -> str:
    query = urlencode(sorted((str(k), str(v)) for k, v in params.items() if v is not None))
    return (url + ("?" + query if query else ""))[:1000]


def _write_log(src: SourceConfig, user_id: Optional[int], url: str, status: Optional[int], duration_ms: Optional[int],
               from_cache: bool, attempt: int, error: Optional[str]) -> None:
    def work(conn):
        execute(conn, """
            INSERT INTO api_request_log (api_source_id, user_id, request_url, http_method, http_status, duration_ms,
                                         from_cache, attempt, error_message)
            VALUES (:s, :u, :url, 'GET', :st, :d, :fc, :a, :e)""",
                {"s": src.id, "u": user_id, "url": url, "st": status, "d": duration_ms, "fc": from_cache, "a": attempt,
                 "e": (error or None) and error[:500]})

    try:
        session.run_tx(work)
    except SQLAlchemyError:
        log.exception("Не удалось записать api_request_log (источник %s)", src.code)


def _cache_hit(src: SourceConfig, key: str, user_id: Optional[int], url: str) -> Optional[Dict[str, Any]]:
    """Свежая запись кеша: увеличивает счётчик обращений и пишет строку журнала (from_cache = true)."""
    def work(conn):
        row = one(conn, """
            UPDATE api_cache SET hit_count = hit_count + 1, last_hit_at = now()
             WHERE api_source_id = :s AND cache_key = :k AND status = 'ok' AND expires_at > now()
         RETURNING response_body, http_status, fetched_at""", {"s": src.id, "k": key})
        if row is not None:
            execute(conn, """
                INSERT INTO api_request_log (api_source_id, user_id, request_url, http_method, http_status, from_cache, attempt)
                VALUES (:s, :u, :url, 'GET', :st, true, 1)""", {"s": src.id, "u": user_id, "url": url, "st": row["http_status"]})
        return row

    try:
        return session.run_tx(work)
    except SQLAlchemyError:
        log.exception("Ошибка чтения кеша (источник %s)", src.code)
        return None


def _cache_stale(src: SourceConfig, key: str) -> Optional[Dict[str, Any]]:
    try:
        return session.read_tx(lambda c: one(c, """
            SELECT response_body, http_status, fetched_at FROM api_cache
             WHERE api_source_id = :s AND cache_key = :k AND status = 'ok' AND response_body IS NOT NULL""",
                                             {"s": src.id, "k": key}))
    except SQLAlchemyError:
        return None


def _cache_put(src: SourceConfig, key: str, url: str, params: Mapping[str, Any], data: Any, status: int, ttl: int) -> datetime:
    body = jb(data)

    def work(conn):
        row = one(conn, """
            INSERT INTO api_cache (api_source_id, cache_key, request_url, request_params, response_body, http_status,
                                   status, error_message, size_bytes, fetched_at, expires_at)
            VALUES (:s, :k, :url, CAST(:p AS jsonb), CAST(:b AS jsonb), :st, 'ok', NULL, :size, now(),
                    now() + make_interval(secs => CAST(:ttl AS double precision)))
            ON CONFLICT (api_source_id, cache_key) DO UPDATE
               SET request_url = EXCLUDED.request_url, request_params = EXCLUDED.request_params,
                   response_body = EXCLUDED.response_body, http_status = EXCLUDED.http_status, status = 'ok',
                   error_message = NULL, size_bytes = EXCLUDED.size_bytes, fetched_at = EXCLUDED.fetched_at,
                   expires_at = EXCLUDED.expires_at
            RETURNING fetched_at""",
                  {"s": src.id, "k": key, "url": url[:1000], "p": jb({k: v for k, v in params.items() if v is not None}),
                   "b": body, "st": status, "size": len(body.encode("utf-8")), "ttl": max(0, ttl)})
        return row["fetched_at"]

    return session.run_tx(work)


def _set_status(src: SourceConfig, ok: bool) -> None:
    try:
        session.run_tx(lambda c: execute(c, "UPDATE api_source SET last_status = :s WHERE id = :id AND last_status <> :s",
                                         {"s": "ok" if ok else "error", "id": src.id}))
    except SQLAlchemyError:
        log.exception("Не удалось обновить last_status источника %s", src.code)


# ---------------------------------------------------------------- основной вызов

def _retry_pause(src: SourceConfig, attempt: int, resp: Optional[TransportResponse]) -> float:
    pause = (src.retry_delay_ms / 1000.0) * (2 ** (attempt - 1))
    if resp is not None and resp.status in (429, 503):
        try:
            pause = max(pause, min(float(resp.headers.get("retry-after", "0")), MAX_RETRY_AFTER_SEC))
        except ValueError:
            pass
    return min(pause, MAX_RETRY_PAUSE_SEC)


def fetch_json(code: str, path: str, params: Optional[Mapping[str, Any]] = None, *, user_id: Optional[int] = None,
               ttl_sec: Optional[int] = None, use_cache: bool = True, allow_stale: bool = True) -> ApiResult:
    """GET-запрос к источнику `code`: кеш → ограничитель частоты → запрос с повторами → запись в кеш и журнал.

    use_cache=False пропускает чтение кеша (ручная синхронизация), но свежий ответ в кеш всё равно записывается.
    ttl_sec переопределяет api_source.cache_ttl_sec для этого запроса.
    """
    src = load_source(code)
    if not src.is_enabled:
        raise ApiError(503, "source_disabled", "Внешний источник отключён",
                       "Источник «%s» отключён администратором" % src.name)
    if src.auth_type == "oauth2":
        raise ApiError(503, "source_unsupported", "Тип авторизации источника не поддерживается", "Источник «%s»: OAuth 2.0" % src.name)

    clean = {k: v for k, v in (params or {}).items() if v is not None}
    url = src.base_url + "/" + path.lstrip("/")
    key = cache_key(url, clean)
    shown_url = _public_url(url, clean)
    ttl = src.cache_ttl_sec if ttl_sec is None else int(ttl_sec)

    if use_cache and ttl > 0:
        hit = _cache_hit(src, key, user_id, shown_url)
        if hit is not None:
            return ApiResult(hit["response_body"], code, from_cache=True, fetched_at=hit["fetched_at"], http_status=hit["http_status"])

    headers = {"Accept": "application/json"}
    if src.user_agent:
        headers["User-Agent"] = src.user_agent
    call_params = dict(clean)
    if src.auth_type == "api_key" and src.api_key:
        call_params["apikey"] = src.api_key

    attempts = max(0, src.retry_count) + 1
    failure, failure_status, bad_answer = "нет ответа", None, False
    for attempt in range(1, attempts + 1):
        gate.wait(code, src.rate_limit_per_sec)
        started = time.monotonic()
        resp: Optional[TransportResponse] = None
        retry, error, parsed = True, None, None
        try:
            resp = _transport(url, call_params, headers, float(src.timeout_sec))
            if 200 <= resp.status < 300:
                try:
                    parsed = json.loads(resp.body.decode("utf-8")) if resp.body else None
                except (ValueError, UnicodeDecodeError):
                    error, retry, bad_answer = "ответ не является JSON", False, True
                else:
                    if parsed is None:
                        error, retry, bad_answer = "пустой ответ", False, True
            else:
                error = "HTTP %d" % resp.status
                retry = resp.status == 429 or resp.status >= 500  # 4xx, кроме 429, не повторяются (4.9 ТЗ)
                bad_answer = not retry
        except TransportError as exc:
            error, retry = str(exc), exc.retryable
        duration = int((time.monotonic() - started) * 1000)
        _write_log(src, user_id, shown_url, resp.status if resp else None, duration, False, attempt, error)

        if error is None:
            fetched = _cache_put(src, key, shown_url, clean, parsed, resp.status, ttl) if ttl > 0 else datetime.now(timezone.utc)
            _set_status(src, True)
            return ApiResult(parsed, code, fetched_at=fetched, http_status=resp.status)

        failure, failure_status = error, (resp.status if resp else None)
        if not retry or attempt == attempts:
            break
        _sleep(_retry_pause(src, attempt, resp))

    _set_status(src, False)
    # Отказ в доступе KudaGo нельзя скрывать устаревшим кешем.
    if allow_stale and not (code == "kudago" and failure_status == 403):
        old = _cache_stale(src, key)
        if old is not None:
            log.warning("Источник %s недоступен (%s), отдан устаревший ответ от %s", code, failure, old["fetched_at"])
            return ApiResult(old["response_body"], code, from_cache=True, stale=True, fetched_at=old["fetched_at"],
                             http_status=old["http_status"])
    raise ExternalApiError(code, src.name, failure, status=502 if bad_answer else 503, upstream_status=failure_status)


# ---------------------------------------------------------------- проверка подключения

def probe(code: str, path: str = "", params: Optional[Mapping[str, Any]] = None, *, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Одна пробная попытка запроса к источнику (метод 115 «Проверить подключение»).

    Отличия от fetch_json: без чтения и записи кеша, без повторов (администратор хочет увидеть, что происходит прямо сейчас, а не
    результат трёх попыток) и даже для отключённого источника (проверять настройки нужно до включения). Остальное — как в боевом
    запросе: настройки источника (адрес, таймаут, User-Agent, ключ), ограничение частоты, запись в api_request_log и last_status.
    Успех — любой ответ 2xx. Ключ в адрес, журнал и сообщения об ошибках не попадает.
    """
    src = load_source(code, fresh=True)
    url = src.base_url + ("/" + path.lstrip("/") if path else "")
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    shown = _public_url(url, clean)
    result: Dict[str, Any] = {"ok": False, "http_status": None, "duration_ms": None, "error": None, "url": shown}
    if src.auth_type == "oauth2":
        result["error"] = "Тип авторизации oauth2 не поддерживается"
        return result
    headers = {"Accept": "application/json"}
    if src.user_agent:
        headers["User-Agent"] = src.user_agent
    call_params = dict(clean)
    if src.auth_type == "api_key" and src.api_key:
        call_params["apikey"] = src.api_key
    gate.wait(code, src.rate_limit_per_sec)
    started = time.monotonic()
    try:
        resp = _transport(url, call_params, headers, float(src.timeout_sec))
        result["http_status"] = resp.status
        if not 200 <= resp.status < 300:
            result["error"] = "HTTP %d" % resp.status
    except TransportError as exc:
        result["error"] = str(exc)
    result["duration_ms"] = int((time.monotonic() - started) * 1000)
    result["ok"] = result["error"] is None
    _write_log(src, user_id, shown, result["http_status"], result["duration_ms"], False, 1, result["error"])
    _set_status(src, result["ok"])
    return result
