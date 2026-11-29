"""Кеш ответов внешних API: просмотр, сводка, инвалидация, очистка, обновление (методы 117–121; экран F37; АДМ-05, ВНЕ-06; ПТ-28).

Что здесь решено и почему.

* Статус записи. В БД у записи три состояния (`ok`, `error`, `invalidated`), а администратору нужны четыре: «свежая» и «устаревшая» —
  это одно и то же состояние `ok` до и после конца срока. Поэтому «fresh» и «stale» не хранятся, а вычисляются по `expires_at` в момент
  запроса: так их не нужно «переключать» заданием по расписанию, и они не могут разойтись с реальным временем.
* Устаревшая запись не бесполезна: если источник недоступен, клиент внешних API отдаёт её с пометкой (ПТ-27). Поэтому обычная очистка
  служебным проходом удаляет инвалидированные записи и записи, срок которых вышел более `api_cache_keep_days` суток назад. Администратор может
  инвалидировать (запись остаётся в таблице, но больше не используется — её загрузят заново при следующем обращении) или удалить
  запись сразу.
* Инвалидируются только записи со статусом `ok`: у записей-ошибок нет тела ответа, а ограничение БД требует тело у любой записи, кроме
  ошибки. Ошибка и так не используется, так что менять там нечего.
* Журнал аудита. На таблицу кеша триггера аудита нет (записей много, и каждое обращение меняет счётчик), поэтому действия
  администратора — инвалидация, очистка, обновление — служба записывает сама, одной записью на действие, без перечисления записей.
* Обновление (метод 121) — запрос к внешнему серверу, поэтому: (1) никакие сетевые вызовы не выполняются внутри транзакции БД; (2) за
  один вызов обрабатывается не более REFRESH_LIMIT записей и не дольше REFRESH_BUDGET_SEC секунд — запрос администратора не должен
  занимать рабочий поток минутами (источники ограничены по частоте: 50 записей по 1 запросу в секунду — это 50 секунд); остаток
  возвращается списком номеров, который клиент передаёт следующим вызовом; (3) обновление идёт через тот же `fetch_json`, что и
  боевые запросы: те же таймаут, повторы, ограничение частоты, запись в журнал запросов, поэтому нагрузка на источник остаётся в
  рамках его настроек.
* Как обновить запись. Адрес запроса и его параметры записаны в самой записи (адрес — без секретов), а ключ кеша — SHA-256 от
  адреса и параметров. Адрес собирается обратно и сверяется с ключом: совпал — обновляется именно эта запись; не совпал (адрес
  источника меняли, адрес был обрезан до 1000 символов) — запись не трогается и попадает в список ошибок. Так обновление никогда
  не создаёт «двойника» записи.
* Автообновление по расписанию для источников без загрузчика (у них `auto_sync_enabled` иначе ничего бы не значил; KudaGo
  обновляется загрузкой мероприятий, см. external_sync): раз в `sync_interval_min` минут обновляются устаревшие записи, которыми
  пользовались после последнего получения. Записи, которыми никто не пользуется, не обновляются и со временем удаляются служебным
  проходом, иначе кеш рос бы бесконечно.
"""
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.engine import Connection

from ..core.errors import ApiError, not_found
from ..core.pagination import PageParams, order_by, page_of
from ..db import sql as q
from ..db.session import run_tx
from ..integrations import http as external_api
from . import audit
from . import settings as sysset
from .external_sync import SUPPORTED

log = logging.getLogger("afisha.cache")

REFRESH_LIMIT = 50
REFRESH_BUDGET_SEC = 20.0
REMAINING_IDS_LIMIT = 1000
ERRORS_LIMIT = 10
AUTO_LIMIT = 30
AUTO_BUDGET_SEC = 30.0

STATUS_SQL = "CASE WHEN c.status = 'ok' THEN CASE WHEN c.expires_at > now() THEN 'fresh' ELSE 'stale' END ELSE c.status END"

SORTS = {"id": "c.id", "fetched_at": "c.fetched_at", "expires_at": "c.expires_at", "size_bytes": "c.size_bytes",
         "hit_count": "c.hit_count", "last_hit_at": "c.last_hit_at", "status": STATUS_SQL, "source": "s.code"}

_COUNTS = """
    count(*) AS entries, COALESCE(sum(c.size_bytes), 0) AS size_bytes,
    count(*) FILTER (WHERE c.status = 'ok' AND c.expires_at > now()) AS fresh,
    count(*) FILTER (WHERE c.status = 'ok' AND c.expires_at <= now()) AS stale,
    count(*) FILTER (WHERE c.status = 'invalidated') AS invalidated,
    count(*) FILTER (WHERE c.status = 'error') AS error,
    COALESCE(sum(c.hit_count), 0) AS hits"""


def _require_source(conn: Connection, source_id: int) -> None:
    if q.scalar(conn, "SELECT 1 FROM api_source WHERE id = :id", {"id": source_id}) is None:
        raise not_found("Источник")


# ---------------------------------------------------------------- список (метод 117)

def list_entries(conn: Connection, params: PageParams, source_id: Optional[int], statuses: List[str], q_text: Optional[str]) -> Dict[str, Any]:
    w = q.Where()
    if source_id is not None:
        w.add("c.api_source_id = %s" % w.param(source_id))
    if statuses:
        w.add("%s = ANY(%s)" % (STATUS_SQL, w.param(statuses)))
    if q_text and q_text.strip():
        w.add("c.request_url ILIKE %s" % w.param(q.ilike_pattern(q_text.strip())))
    order = order_by(params, SORTS, "c.fetched_at DESC, c.id DESC", "c.id DESC")
    total = q.scalar(conn, "SELECT count(*) FROM api_cache c" + w.sql(), w.params)
    rows = q.rows(conn, """
        SELECT c.id, c.api_source_id, s.code, s.name, c.request_url, %s AS status, c.http_status, c.size_bytes, c.hit_count,
               c.fetched_at, c.expires_at, CAST(floor(extract(epoch FROM (c.expires_at - now()))) AS bigint) AS expires_in_sec,
               c.last_hit_at, c.error_message
          FROM api_cache c JOIN api_source s ON s.id = c.api_source_id%s ORDER BY %s LIMIT %d OFFSET %d"""
                  % (STATUS_SQL, w.sql(), order, params.page_size, params.offset), w.params)
    for row in rows:
        row["source"] = {"id": row.pop("api_source_id"), "code": row.pop("code"), "name": row.pop("name")}
    return page_of(rows, total, params)


# ---------------------------------------------------------------- сводка (метод 118)

def keep_days(conn: Connection) -> int:
    return int(sysset.get("api_cache_keep_days", conn))


def stats(conn: Connection) -> Dict[str, Any]:
    totals = q.one(conn, "SELECT %s FROM api_cache c" % _COUNTS) or {}
    by_source = q.rows(conn, """
        SELECT s.id AS source_id, s.code, s.name, s.is_enabled, s.auto_sync_enabled, s.sync_interval_min, s.last_sync_at,
               CASE WHEN s.auto_sync_enabled AND s.is_enabled
                    THEN COALESCE(s.last_sync_at + make_interval(mins => s.sync_interval_min), now()) END AS next_sync_at,
               COALESCE(k.entries, 0) AS entries, COALESCE(k.size_bytes, 0) AS size_bytes, COALESCE(k.fresh, 0) AS fresh,
               COALESCE(k.stale, 0) AS stale, COALESCE(k.invalidated, 0) AS invalidated, COALESCE(k.error, 0) AS error,
               COALESCE(k.hits, 0) AS hits, k.last_fetched_at
          FROM api_source s
          LEFT JOIN (SELECT c.api_source_id, %s, max(c.fetched_at) AS last_fetched_at FROM api_cache c GROUP BY c.api_source_id) k
                 ON k.api_source_id = s.id
         ORDER BY s.id""" % _COUNTS)
    days = keep_days(conn)
    purgeable = q.scalar(conn, "SELECT count(*) FROM api_cache WHERE expires_at < now() - make_interval(days => CAST(:d AS int)) OR status = 'invalidated'", {"d": days})
    return {"totals": totals, "by_source": by_source, "keep_days": days, "purgeable": purgeable}


# ---------------------------------------------------------------- инвалидация (метод 119)

def invalidate(conn: Connection, actor: Any, ids: Optional[List[int]], source_id: Optional[int]) -> Dict[str, Any]:
    if source_id is not None:
        _require_source(conn, source_id)
        where, params = "api_source_id = :s", {"s": source_id}
    else:
        where, params = "id = ANY(:ids)", {"ids": ids}
    matched = q.scalar(conn, "SELECT count(*) FROM api_cache WHERE " + where, params)
    changed = q.execute(conn, "UPDATE api_cache SET status = 'invalidated' WHERE %s AND status = 'ok'" % where, params)
    if changed:
        new: Dict[str, Any] = {"status": "invalidated", "changed": changed}
        if source_id is not None:
            new["source_id"] = source_id
        else:
            new["ids"] = ids[:50]
        audit.write(conn, actor.id, "update", "api_cache", ids[0] if ids and len(ids) == 1 else None, "info", None, new, actor.ip)
    return {"matched": matched, "changed": changed, "freed_bytes": 0}


# ---------------------------------------------------------------- очистка (метод 120)

def clear(conn: Connection, actor: Any, source_id: Optional[int], everything: bool) -> Dict[str, Any]:
    """Удаляет записи источника или все записи. Вместе с ними уходят и устаревшие копии, на которые клиент опирался бы при недоступном
    источнике, поэтому клиент перед вызовом запрашивает подтверждение."""
    if source_id is not None:
        _require_source(conn, source_id)
        where, params = "WHERE api_source_id = :s", {"s": source_id}
    else:
        where, params = "", {}
    row = q.one(conn, "WITH d AS (DELETE FROM api_cache %s RETURNING size_bytes) "
                      "SELECT count(*) AS n, COALESCE(sum(size_bytes), 0) AS freed FROM d" % where, params) or {"n": 0, "freed": 0}
    deleted, freed = int(row["n"]), int(row["freed"])
    if deleted:
        new: Dict[str, Any] = {"deleted": deleted, "freed_bytes": freed, "scope": "all" if everything else "source"}
        if source_id is not None:
            new["source_id"] = source_id
        audit.write(conn, actor.id, "purge", "api_cache", None, "warning" if everything else "info", None, new, actor.ip)
    return {"matched": deleted, "changed": deleted, "freed_bytes": freed}


# ---------------------------------------------------------------- обновление (метод 121)

def derive_request(entry: Dict[str, Any], base_url: str) -> Tuple[str, Dict[str, Any]]:
    """Путь и параметры исходного запроса записи. Если собранный адрес не даёт ключ записи, возбуждает ValueError с причиной."""
    shown = (entry["request_url"] or "").split("?", 1)[0]
    base = base_url.rstrip("/")
    if shown != base and not shown.startswith(base + "/"):
        raise ValueError("адрес источника изменился после получения записи")
    path = shown[len(base):]
    params = entry["request_params"] or {}
    if not isinstance(params, dict):
        raise ValueError("параметры запроса записи не сохранены")
    if external_api.cache_key(base + "/" + path.lstrip("/"), params) != (entry["cache_key"] or "").strip():
        raise ValueError("адрес запроса не удалось восстановить точно (он был обрезан или изменён)")
    return path, params


def _plan(conn: Connection, ids: Optional[List[int]], source_id: Optional[int]) -> Tuple[List[Dict[str, Any]], Dict[int, Dict[str, Any]]]:
    """Что обновлять: записи (по номерам или все неактуальные записи источника) и настройки их источников."""
    columns = "c.id, c.api_source_id, c.cache_key, c.request_url, c.request_params"
    if source_id is not None:
        _require_source(conn, source_id)
        # свежие записи не трогаем: лишний запрос к источнику расходует его лимит и ничего не даёт
        entries = q.rows(conn, "SELECT %s FROM api_cache c WHERE c.api_source_id = :s AND NOT (c.status = 'ok' AND c.expires_at > now()) "
                               "ORDER BY c.expires_at, c.id" % columns, {"s": source_id})
    else:
        entries = q.rows(conn, "SELECT %s FROM api_cache c WHERE c.id = ANY(:ids) ORDER BY c.id" % columns, {"ids": ids})
    source_ids = sorted({e["api_source_id"] for e in entries})
    sources = {s["id"]: s for s in q.rows(conn, "SELECT id, code, name, base_url, cache_ttl_sec FROM api_source WHERE id = ANY(:ids)",
                                          {"ids": source_ids})} if source_ids else {}
    return entries, sources


def _refresh_entry(entry: Dict[str, Any], source: Dict[str, Any], user_id: Optional[int]) -> None:
    """Обновляет одну запись или возбуждает ApiError / ValueError с причиной."""
    if int(source["cache_ttl_sec"]) <= 0:
        raise ValueError("кеширование источника отключено (срок жизни записей 0): обновлять нечего")
    path, params = derive_request(entry, source["base_url"])
    external_api.fetch_json(source["code"], path, params, user_id=user_id, use_cache=False, allow_stale=False)


def _run_batch(entries: List[Dict[str, Any]], sources: Dict[int, Dict[str, Any]], user_id: Optional[int], budget_sec: float
               ) -> Dict[str, Any]:
    started = time.monotonic()
    done = refreshed = 0
    errors: List[Dict[str, Any]] = []
    failed = 0
    for entry in entries:
        if done and time.monotonic() - started >= budget_sec:
            break
        done += 1
        try:
            _refresh_entry(entry, sources[entry["api_source_id"]], user_id)
            refreshed += 1
        except (ApiError, ValueError) as exc:
            failed += 1
            reason = (exc.detail or exc.title) if isinstance(exc, ApiError) else str(exc)
            if len(errors) < ERRORS_LIMIT:
                errors.append({"id": entry["id"], "request_url": (entry["request_url"] or "")[:300], "error": reason})
        except Exception:  # noqa: BLE001 - сбой одной записи не должен останавливать остальные
            log.exception("Не удалось обновить запись кеша %s", entry["id"])
            failed += 1
            if len(errors) < ERRORS_LIMIT:
                errors.append({"id": entry["id"], "request_url": (entry["request_url"] or "")[:300], "error": "внутренняя ошибка сервера"})
    return {"processed": done, "refreshed": refreshed, "failed": failed, "errors": errors,
            "duration_ms": int((time.monotonic() - started) * 1000)}


def refresh(actor: Any, ids: Optional[List[int]], source_id: Optional[int]) -> Dict[str, Any]:
    """Метод 121. Выбор: `ids` — именно эти записи; `source_id` — неактуальные записи источника (срок вышел, инвалидированные, ошибки)."""
    entries, sources = run_tx(lambda c: _plan(c, ids, source_id), readonly=True)
    batch = entries[:REFRESH_LIMIT]
    result = _run_batch(batch, sources, actor.id, REFRESH_BUDGET_SEC)
    rest = [e["id"] for e in entries[result["processed"]:]]
    result.update(selected=len(entries), remaining=len(rest), remaining_ids=rest[:REMAINING_IDS_LIMIT])
    if result["processed"]:
        new: Dict[str, Any] = {"selected": result["selected"], "refreshed": result["refreshed"], "failed": result["failed"]}
        if source_id is not None:
            new["source_id"] = source_id
        else:
            new["ids"] = (ids or [])[:50]
        run_tx(lambda c: audit.write(c, actor.id, "sync", "api_cache", None, "warning" if result["failed"] else "info", None, new, actor.ip))
    return result


# ---------------------------------------------------------------- автообновление по расписанию

def auto_refresh_source(source: Dict[str, Any]) -> Dict[str, Any]:
    """Один проход автообновления кеша источника без загрузчика: устаревшие записи, которыми пользовались после получения."""
    def plan(conn: Connection):
        entries = q.rows(conn, """
            SELECT c.id, c.api_source_id, c.cache_key, c.request_url, c.request_params
              FROM api_cache c
             WHERE c.api_source_id = :s AND c.status = 'ok' AND c.expires_at <= now() AND c.last_hit_at > c.fetched_at
             ORDER BY c.expires_at, c.id LIMIT :n""", {"s": source["id"], "n": AUTO_LIMIT})
        cfg = q.one(conn, "SELECT id, code, name, base_url, cache_ttl_sec FROM api_source WHERE id = :id", {"id": source["id"]})
        return entries, cfg

    entries, cfg = run_tx(plan, readonly=True)
    result = _run_batch(entries, {source["id"]: cfg} if cfg else {}, None, AUTO_BUDGET_SEC) if entries else {
        "processed": 0, "refreshed": 0, "failed": 0, "errors": [], "duration_ms": 0}

    def done(conn: Connection) -> None:
        # расписание «сдвигается» всегда, даже если обновлять было нечего или источник не ответил: иначе недоступный источник
        # опрашивался бы каждую минуту (с повторами), а не раз в интервал
        q.execute(conn, "UPDATE api_source SET last_sync_at = now() WHERE id = :id", {"id": source["id"]})
        if result["processed"]:
            audit.write(conn, None, "sync", "api_cache", None, "warning" if result["failed"] else "info", None,
                        {"source": source["code"], "automatic": True, "refreshed": result["refreshed"], "failed": result["failed"]})

    run_tx(done)
    return result


def auto_refresh_tick(now: Optional[datetime] = None) -> List[str]:
    """Проход планировщика: источники без загрузчика с включённой автосинхронизацией, у которых прошёл sync_interval_min."""
    now = now or datetime.now(timezone.utc)
    sources = run_tx(lambda c: q.rows(c, "SELECT id, code, last_sync_at, sync_interval_min FROM api_source "
                                         "WHERE auto_sync_enabled AND is_enabled ORDER BY id"), readonly=True)
    handled: List[str] = []
    for src in sources:
        if src["code"] in SUPPORTED:
            continue                 # KudaGo обновляется загрузкой мероприятий (external_sync.auto_tick)
        if src["last_sync_at"] is not None and now < src["last_sync_at"] + timedelta(minutes=src["sync_interval_min"]):
            continue
        try:
            auto_refresh_source(src)
            handled.append(src["code"])
        except Exception:  # noqa: BLE001 - один источник не должен останавливать проход по остальным
            log.exception("Автообновление кеша источника %s не выполнено", src["code"])
    return handled
