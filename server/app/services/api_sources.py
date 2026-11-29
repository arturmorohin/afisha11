"""Внешние источники данных: настройки, проверка подключения, журнал запросов (методы 111–116; экран F36; АДМ-04, ВНЕ-04…ВНЕ-06).

Что здесь решено и почему.

* Ключ API. Он шифруется средствами БД (`pgp_sym_encrypt`, парольная фраза — переменная окружения AFISHA_SECRET_KEY, она есть только
  у сервера) и расшифровывается один раз — когда клиент внешних API собирает настройки источника для запроса. Ни в ответах, ни в
  журнале аудита, ни в журналах приложения ключа нет: наружу выдаётся только признак `has_key`.
* Журнал аудита. Изменения таблицы `api_source` пишет триггер БД (fn_audit_row), но столбец с ключом он вычёркивает из снимков, чтобы
  секрет не попал в журнал, — и поэтому не видит замену одного лишь ключа (старое и новое значения «одинаковы»: пусты). Замена или
  удаление ключа — самое чувствительное действие раздела, так что запись о нём (без значения ключа) с важностью «security» служба
  пишет сама.
* Версия настроек (ETag). Считается только по тому, что правит администратор, плюс отпечаток зашифрованного ключа. Состояние
  последнего обращения (`last_status`) в неё не входит: клиент внешних API обновляет его после каждого запроса, и открытая у
  администратора форма не должна из-за этого становиться «устаревшей».
* Итоговая проверка. Часть правил зависит от состояния записи целиком, а не от присланных полей: источник с ключом должен иметь
  ключ (ограничение БД, приложение И ТЗ — сообщение «Для включения источника укажите API-ключ»), у Nominatim User-Agent не короче пяти
  символов (условие использования сервиса OpenStreetMap). Поэтому сначала старые и новые значения сливаются, потом проверяется результат.
  Ключ при способе «none» не нужен: смена способа на «none» стирает сохранённый ключ, а присланный вместе с ним — ошибка.
* Проверка подключения (метод 115) обращается к внешнему серверу, поэтому выполняется вне транзакции БД: соединение не должно
  простаивать, пока источник отвечает. Одна попытка без повторов и без кеша, даже для отключённого источника — проверять настройки
  нужно до включения.
"""
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from ..core.context import get_settings
from ..core.errors import conflict, not_found, sqlstate_of
from ..core.etag import etag_of_json
from ..core.pagination import PageParams, order_by, page_of
from ..db import sql as q
from ..db.session import run_tx
from ..integrations import http as external_api
from . import audit
from .external_sync import SUPPORTED
from .organizer import Problems

SETTINGS_FIELDS = ("name", "base_url", "auth_type", "user_agent", "timeout_sec", "retry_count", "retry_delay_ms", "rate_limit_per_sec",
                   "cache_ttl_sec", "auto_sync_enabled", "sync_interval_min", "docs_url", "is_enabled")
ETAG_FIELDS = ("id",) + SETTINGS_FIELDS + ("key_digest",)

NOMINATIM_CODE = "nominatim"
NOMINATIM_UA_MIN = 5
MSG_KEY_TO_ENABLE = "Для включения источника укажите API-ключ"
MSG_USER_AGENT = "User-Agent обязателен (например, afisha11-prototype/0.1)"

# Лёгкий запрос для проверки подключения известных источников; у остальных проверяется базовый адрес.
PING: Dict[str, Tuple[str, Dict[str, Any]]] = {
    "kudago": ("/event-categories/", {"lang": "ru"}),
    "nominatim": ("/status.php", {"format": "json"}),
    "open_meteo": ("/forecast", {"latitude": 55.75, "longitude": 37.62, "current": "temperature_2m"}),
}

STATUSES = ("disabled", "never", "ok", "error")
REQUEST_RESULTS = ("ok", "error", "cache")


def error_cond(alias: str) -> str:
    """Условие «обращение к источнику не удалось» для строки api_request_log: нет ответа, код 4xx/5xx или записана причина.
    Ответы из кеша ошибками не считаются — вызывающий код сам добавляет `NOT from_cache`."""
    return "(%(a)s.http_status IS NULL OR %(a)s.http_status >= 400 OR %(a)s.error_message IS NOT NULL)" % {"a": alias}


STATUS_SQL = "CASE WHEN NOT s.is_enabled THEN 'disabled' ELSE s.last_status END"

SORTS = {"id": "s.id", "code": "s.code", "name": "lower(s.name)", "status": STATUS_SQL, "last_sync_at": "s.last_sync_at",
         "created_at": "s.created_at", "updated_at": "s.updated_at"}

LOG_SORTS = {"id": "l.id", "created_at": "l.created_at", "duration_ms": "l.duration_ms", "http_status": "l.http_status"}

_SELECT = """
    SELECT s.id, s.code, s.name, s.base_url, s.auth_type, (s.api_key_encrypted IS NOT NULL) AS has_key,
           md5(COALESCE(s.api_key_encrypted, ''::bytea)) AS key_digest, s.user_agent, s.timeout_sec, s.retry_count, s.retry_delay_ms,
           CAST(s.rate_limit_per_sec AS float8) AS rate_limit_per_sec, s.cache_ttl_sec, s.auto_sync_enabled, s.sync_interval_min,
           s.last_sync_at,
           CASE WHEN s.auto_sync_enabled AND s.is_enabled
                THEN COALESCE(s.last_sync_at + make_interval(mins => s.sync_interval_min), now()) END AS next_sync_at,
           s.last_status, %(status)s AS status, s.docs_url, s.is_enabled, s.created_at, s.updated_at,
           c.entries AS c_entries, c.size_bytes AS c_size, c.fresh AS c_fresh, c.stale AS c_stale,
           c.invalidated AS c_invalidated, c.error AS c_error,
           t.requests AS t_requests, t.errors AS t_errors, t.cached AS t_cached, t.avg_ms AS t_avg_ms,
           lr.created_at AS lr_at, lr.http_status AS lr_status, lr.duration_ms AS lr_duration, lr.from_cache AS lr_cache,
           lr.error_message AS lr_error
      FROM api_source s
      CROSS JOIN LATERAL (
            SELECT count(*) AS entries, COALESCE(sum(k.size_bytes), 0) AS size_bytes,
                   count(*) FILTER (WHERE k.status = 'ok' AND k.expires_at > now()) AS fresh,
                   count(*) FILTER (WHERE k.status = 'ok' AND k.expires_at <= now()) AS stale,
                   count(*) FILTER (WHERE k.status = 'invalidated') AS invalidated,
                   count(*) FILTER (WHERE k.status = 'error') AS error
              FROM api_cache k WHERE k.api_source_id = s.id) c
      CROSS JOIN LATERAL (
            SELECT count(*) AS requests,
                   count(*) FILTER (WHERE NOT l.from_cache AND %(err)s) AS errors,
                   count(*) FILTER (WHERE l.from_cache) AS cached,
                   CAST(round(avg(l.duration_ms) FILTER (WHERE NOT l.from_cache AND NOT %(err)s)) AS int) AS avg_ms
              FROM api_request_log l
             WHERE l.api_source_id = s.id AND l.created_at >= now() - interval '24 hours') t
      LEFT JOIN LATERAL (
            SELECT l.created_at, l.http_status, l.duration_ms, l.from_cache, l.error_message
              FROM api_request_log l WHERE l.api_source_id = s.id ORDER BY l.created_at DESC, l.id DESC LIMIT 1) lr ON true
""" % {"status": STATUS_SQL, "err": error_cond("l")}


# ---------------------------------------------------------------- представление

def _item(row: Dict[str, Any]) -> Dict[str, Any]:
    item = dict(row)
    item["etag"] = etag_of_json({f: item.get(f) for f in ETAG_FIELDS})
    item.pop("key_digest", None)
    item["supports_sync"] = item["code"] in SUPPORTED
    item["cache"] = {"entries": item.pop("c_entries"), "size_bytes": item.pop("c_size"), "fresh": item.pop("c_fresh"),
                     "stale": item.pop("c_stale"), "invalidated": item.pop("c_invalidated"), "error": item.pop("c_error")}
    item["traffic"] = {"requests": item.pop("t_requests"), "errors": item.pop("t_errors"), "from_cache": item.pop("t_cached"),
                       "avg_ms": item.pop("t_avg_ms")}
    at = item.pop("lr_at")
    last = {"http_status": item.pop("lr_status"), "duration_ms": item.pop("lr_duration"), "from_cache": item.pop("lr_cache"),
            "error": item.pop("lr_error")}
    item["last_request"] = None if at is None else dict(last, at=at)
    return item


def get(conn: Connection, source_id: int) -> Dict[str, Any]:
    row = q.one(conn, _SELECT + " WHERE s.id = :id", {"id": source_id})
    if row is None:
        raise not_found("Источник")
    return _item(row)


# ---------------------------------------------------------------- список (метод 111)

def list_sources(conn: Connection, params: PageParams, q_text: Optional[str], enabled: Optional[bool], statuses: List[str]) -> Dict[str, Any]:
    w = q.Where()
    if q_text and q_text.strip():
        like = w.param(q.ilike_pattern(q_text.strip()))
        w.add("s.code ILIKE %s OR s.name ILIKE %s OR s.base_url ILIKE %s" % (like, like, like))
    if enabled is not None:
        w.add("s.is_enabled = %s" % w.param(enabled))
    if statuses:
        w.add("%s = ANY(%s)" % (STATUS_SQL, w.param(statuses)))
    order = order_by(params, SORTS, "s.id", "s.id")
    total = q.scalar(conn, "SELECT count(*) FROM api_source s" + w.sql(), w.params)
    rows = q.rows(conn, "%s%s ORDER BY %s LIMIT %d OFFSET %d" % (_SELECT, w.sql(), order, params.page_size, params.offset), w.params)
    return page_of([_item(r) for r in rows], total, params)


# ---------------------------------------------------------------- общие проверки

def _check_state(problems: Problems, *, code: str, auth_type: str, has_key: bool, is_enabled: bool, user_agent: Optional[str]) -> None:
    """Правила, зависящие от итогового состояния записи (после слияния старых и новых значений)."""
    if auth_type != "none" and not has_key:
        problems.add("api_key", MSG_KEY_TO_ENABLE if is_enabled else "Для способа аутентификации «%s» укажите API-ключ" % auth_type)
    if code == NOMINATIM_CODE and len((user_agent or "").strip()) < NOMINATIM_UA_MIN:
        problems.add("user_agent", MSG_USER_AGENT)


def _encrypt_params() -> Dict[str, Any]:
    return {"secret": get_settings().secret_key}


def _key_audit(conn: Connection, actor: Any, source_id: int, action: str) -> None:
    """Запись о действии с ключом: что произошло и кто это сделал; значения ключа в записи нет."""
    audit.write(conn, actor.id, "update", "api_source", source_id, "security", None, {"api_key_action": action}, actor.ip)


def _same(old: Any, new: Any) -> bool:
    if isinstance(old, float) or isinstance(new, float):
        return old is not None and new is not None and round(float(old), 2) == round(float(new), 2)
    return old == new


# ---------------------------------------------------------------- добавление (метод 112)

def create(conn: Connection, actor: Any, data: Dict[str, Any]) -> Dict[str, Any]:
    if q.scalar(conn, "SELECT 1 FROM api_source WHERE code = :c", {"c": data["code"]}) is not None:
        raise conflict("Источник с кодом «%s» уже есть" % data["code"], "source_exists")
    key = data.get("api_key")
    problems = Problems()
    if key is not None and data["auth_type"] == "none":
        problems.add("api_key", "При способе аутентификации «none» ключ не нужен")
    _check_state(problems, code=data["code"], auth_type=data["auth_type"], has_key=key is not None, is_enabled=data["is_enabled"],
                 user_agent=data.get("user_agent"))
    problems.raise_if_any()
    params = {f: data.get(f) for f in ("code",) + SETTINGS_FIELDS}
    params.update(key=key, **_encrypt_params())
    try:
        row = q.one(conn, """
            INSERT INTO api_source (code, name, base_url, auth_type, api_key_encrypted, user_agent, timeout_sec, retry_count,
                                    retry_delay_ms, rate_limit_per_sec, cache_ttl_sec, auto_sync_enabled, sync_interval_min,
                                    docs_url, is_enabled)
            VALUES (:code, :name, :base_url, :auth_type,
                    CASE WHEN CAST(:key AS text) IS NULL THEN NULL ELSE pgp_sym_encrypt(CAST(:key AS text), :secret) END,
                    :user_agent, :timeout_sec, :retry_count, :retry_delay_ms, :rate_limit_per_sec, :cache_ttl_sec,
                    :auto_sync_enabled, :sync_interval_min, :docs_url, :is_enabled)
            RETURNING id""", params)
    except DBAPIError as exc:       # два одновременных запроса с одним кодом: проверка выше обоих пропустила, уникальный индекс — нет
        if sqlstate_of(exc) == "23505":
            raise conflict("Источник с кодом «%s» уже есть" % data["code"], "source_exists") from None
        raise
    if key is not None:
        _key_audit(conn, actor, row["id"], "задан")
    return get(conn, row["id"])


# ---------------------------------------------------------------- изменение (метод 114)

def patch(conn: Connection, actor: Any, source_id: int, data: Dict[str, Any], check_etag: Callable[[str], None]) -> Dict[str, Any]:
    """Изменяются только переданные поля. `api_key`: строка — заменить ключ, null — удалить (только при способе «none»)."""
    if q.one(conn, "SELECT id FROM api_source WHERE id = :id FOR UPDATE", {"id": source_id}) is None:
        raise not_found("Источник")
    current = get(conn, source_id)
    check_etag(current["etag"])

    auth_type = data.get("auth_type", current["auth_type"])
    is_enabled = data.get("is_enabled", current["is_enabled"])
    user_agent = data["user_agent"] if "user_agent" in data else current["user_agent"]
    new_key = data.get("api_key")
    problems = Problems()
    key_action: Optional[str] = None                      # "set" | "clear" | None
    if new_key is not None:
        if auth_type == "none":
            problems.add("api_key", "При способе аутентификации «none» ключ не нужен")
        else:
            key_action = "set"
    elif "api_key" in data:                               # явный null: удалить ключ
        if auth_type != "none":
            problems.add("api_key", "Ключ можно удалить, только сменив способ аутентификации на «none»")
        elif current["has_key"]:
            key_action = "clear"
    elif auth_type == "none" and current["has_key"]:      # способ сменён на «none»: ключ больше не используется, его не хранят
        key_action = "clear"
    has_key = key_action == "set" or (current["has_key"] and key_action != "clear")
    _check_state(problems, code=current["code"], auth_type=auth_type, has_key=has_key, is_enabled=is_enabled, user_agent=user_agent)
    problems.raise_if_any()

    changes = {f: data[f] for f in SETTINGS_FIELDS if f in data and not _same(current[f], data[f])}
    sets = ["%s = :v_%s" % (f, f) for f in changes]
    params: Dict[str, Any] = {"v_" + f: v for f, v in changes.items()}
    params["id"] = source_id
    if key_action == "set":
        sets.append("api_key_encrypted = pgp_sym_encrypt(:key, :secret)")
        params.update(key=new_key, **_encrypt_params())
    elif key_action == "clear":
        sets.append("api_key_encrypted = NULL")
    if sets:
        q.execute(conn, "UPDATE api_source SET %s WHERE id = :id" % ", ".join(sets), params)
    if key_action == "set":
        _key_audit(conn, actor, source_id, "заменён" if current["has_key"] else "задан")
    elif key_action == "clear":
        _key_audit(conn, actor, source_id, "удалён")
    return get(conn, source_id)


# ---------------------------------------------------------------- проверка подключения (метод 115)

def probe_message(result: Dict[str, Any]) -> str:
    status, ms, error = result["http_status"], result["duration_ms"], result["error"]
    if result["ok"]:
        return "Источник отвечает: HTTP %s, %s мс" % (status, ms)
    if status is not None:
        return "Источник ответил ошибкой: HTTP %s, %s мс" % (status, ms)
    return "Источник недоступен: %s" % (error or "нет ответа")


def test_connection(source_id: int, user_id: int, path: Optional[str]) -> Dict[str, Any]:
    """Выполняется вне транзакции БД (см. описание модуля). Исход обращения попадает в api_request_log и в last_status источника."""
    code = run_tx(lambda c: q.scalar(c, "SELECT code FROM api_source WHERE id = :id", {"id": source_id}), readonly=True)
    if code is None:
        raise not_found("Источник")
    target, params = (path, {}) if path else PING.get(code, ("", {}))
    result = external_api.probe(code, target, params, user_id=user_id)
    return dict(result, message=probe_message(result), checked_at=datetime.now(timezone.utc))


# ---------------------------------------------------------------- журнал запросов (метод 116)

def requests_page(conn: Connection, source_id: int, params: PageParams, results: List[str], start: Optional[datetime],
                  end: Optional[datetime]) -> Dict[str, Any]:
    if q.scalar(conn, "SELECT 1 FROM api_source WHERE id = :id", {"id": source_id}) is None:
        raise not_found("Источник")
    w = q.Where()
    w.add("l.api_source_id = %s" % w.param(source_id))
    if results:
        conds = {"ok": "(NOT l.from_cache AND NOT %s)" % error_cond("l"), "error": "(NOT l.from_cache AND %s)" % error_cond("l"),
                 "cache": "l.from_cache"}
        w.add(" OR ".join(conds[r] for r in results))
    if start is not None:
        w.add("l.created_at >= %s" % w.param(start))
    if end is not None:
        w.add("l.created_at < %s" % w.param(end))
    order = order_by(params, LOG_SORTS, "l.created_at DESC, l.id DESC", "l.id DESC")
    total = q.scalar(conn, "SELECT count(*) FROM api_request_log l" + w.sql(), w.params)
    rows = q.rows(conn, """
        SELECT l.id, l.created_at, l.request_url, l.http_method, l.http_status, l.duration_ms, l.from_cache, l.attempt,
               l.error_message, l.user_id
          FROM api_request_log l%s ORDER BY %s LIMIT %d OFFSET %d""" % (w.sql(), order, params.page_size, params.offset), w.params)
    return page_of(rows, total, params)
