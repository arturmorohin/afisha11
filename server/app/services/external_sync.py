"""Загрузка данных из внешних источников (ВНЕ-07, ПТ-25, метод 124 «Запустить загрузку данных из внешних API»).

Что делает загрузка KudaGo. По каждому выбранному городу читаются площадки (/places/) и мероприятия (/events/ с площадкой внутри),
записи приводятся к общей форме адаптером (integrations/kudago.py) и записываются в таблицы venue и event:

* ключ записи — пара (api_source_id, external_id): повторная загрузка обновляет существующие записи и не создаёт дубликатов;
* мероприятия публикуются от имени источника (organizer_id пуст, статус «Опубликовано»);
* то, что уже изменено вручную, не затирается: мероприятие или площадка из корзины остаются в корзине, статус мероприятия
  (отменено, завершено) загрузка не меняет, обновляются только данные источника (название, описание, даты, возраст, картинка,
  ссылка, площадка, категория);
* площадку, совпавшую по городу, названию и адресу с уже существующей (например, созданной вручную), загрузка не дублирует
  (уникальный индекс БД это бы и не позволил), а использует существующую и не меняет её;
* категория берётся по category.external_slug, неизвестная — «Другое» (список неизвестных попадает в итог, чтобы администратор мог
  завести соответствующую категорию);
* запись, которую нельзя привести к форме (нет названия, дат, площадки, событие уже прошло), пропускается с причиной; сбой
  записи одной строки откатывает только её (точка сохранения), а не страницу.

Загрузка идёт в фоне (запросов много, а частота ограничена — до 5 в секунду), поэтому метод возвращает «запуск» с номером, а ход
виден в GET /admin/sync/status. Состояние запусков хранится в памяти процесса (последние 20); итог каждого запуска пишется в журнал
аудита (действие sync) и в api_source (last_sync_at, last_status). PostgreSQL session lock не допускает параллельные
запуски источника между процессами. История и прогресс остаются локальными для процесса.
"""
import itertools
import json
import logging
import tempfile
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from ..core.applog import mask_secrets
from ..core.errors import ApiError, HTTP_TITLES, conflict
from ..db import sql as q
from ..db.session import get_engine, run_tx
from ..integrations import kudago
from ..integrations.http import ExternalApiError
from ..jobs import runner
from . import audit
from .organizer import Problems

log = logging.getLogger("afisha.sync")

SUPPORTED = ("kudago",)                  # источники, для которых есть адаптер загрузки
MODES = {"incremental": "Обычная: использовать кеш, пока он свеж", "full": "Полная: игнорировать кеш и запросить всё заново"}
DEFAULT_DAYS, MAX_DAYS = 30, 180
DEFAULT_PAGES, MAX_PAGES = 3, 20
HISTORY = 20
MAX_STAGED_BYTES = 64 * 1024 * 1024  # предел временного файла данных одного запуска
MAX_NOTES = 50                           # сколько подробных замечаний (пропущенных записей, ошибок) хранится в запуске


# ---------------------------------------------------------------- запуск в памяти

@dataclass
class SyncRun:
    id: int
    source: str
    mode: str
    cities: List[str]
    days: int
    max_pages: int
    requested_by: Optional[int]
    automatic: bool = False
    status: str = "running"                                   # running → done | failed
    step: str = "Подготовка"
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: Optional[datetime] = None
    counters: Counter = field(default_factory=Counter)
    skipped: Counter = field(default_factory=Counter)         # причина → число пропущенных записей
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    unknown_categories: List[str] = field(default_factory=list)
    requests_from_cache: int = 0
    requests_stale: int = 0
    _lock_connection: Any = field(default=None, repr=False)
    _executing: bool = field(default=False, repr=False)
    _forbidden: bool = field(default=False, repr=False)

    def error(self, text: str) -> None:
        # Ошибка сохраняется и возвращается через API статуса, не только пишется в JSON-журнал.
        text = mask_secrets(text)
        log.warning("Загрузка %s #%d: %s", self.source, self.id, text)
        if len(self.errors) < MAX_NOTES:
            self.errors.append(text)

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            log.warning("Загрузка %s #%d: %s", self.source, self.id, text)
            self.warnings.append(text)

    def skip(self, reason: str) -> None:
        self.skipped[reason] += 1

    def public(self) -> Dict[str, Any]:
        end = self.finished_at or datetime.now(timezone.utc)
        return {
            "id": self.id, "source": self.source, "mode": self.mode, "mode_label": MODES[self.mode], "cities": self.cities,
            "days": self.days, "max_pages": self.max_pages, "automatic": self.automatic, "requested_by": self.requested_by,
            "status": self.status, "step": self.step, "started_at": self.started_at, "finished_at": self.finished_at,
            "duration_sec": round((end - self.started_at).total_seconds(), 1),
            "venues": {"created": self.counters["venues_created"], "updated": self.counters["venues_updated"],
                       "unchanged": self.counters["venues_unchanged"]},
            "events": {"created": self.counters["events_created"], "updated": self.counters["events_updated"],
                       "unchanged": self.counters["events_unchanged"], "skipped": sum(self.skipped.values())},
            "skipped_reasons": dict(self.skipped), "unknown_categories": self.unknown_categories,
            "pages_from_cache": self.requests_from_cache, "pages_stale": self.requests_stale, "warnings": self.warnings,
            "errors": self.errors,
        }


_runs: Dict[int, SyncRun] = {}
_lock = threading.Lock()
_ids = itertools.count(1)


def runs(source: Optional[str] = None) -> List[SyncRun]:
    """Запуски, новые первыми."""
    with _lock:
        items = [r for r in _runs.values() if source is None or r.source == source]
    return sorted(items, key=lambda r: r.id, reverse=True)


def running(source: str) -> Optional[SyncRun]:
    return next((r for r in runs(source) if r.status == "running"), None)


def reset() -> None:
    """Забыть историю тестов; активному потоку нельзя отдать его блокировку."""
    with _lock:
        if any(r._executing for r in _runs.values()):
            raise RuntimeError("Нельзя сбросить историю во время загрузки")
        old = list(_runs.values())
        _runs.clear()
    for run in old:
        _release_lock(run)


def _register(run_factory) -> SyncRun:
    """Создаёт запись о запуске, если для источника нет выполняющегося: проверка и регистрация — под одной блокировкой."""
    with _lock:
        source, run = run_factory()
        if any(r.source == source and r.status == "running" for r in _runs.values()):
            raise conflict("Загрузка из источника «%s» уже выполняется: дождитесь её окончания" % source, "sync_running")
        _runs[run.id] = run
        for old in sorted(_runs)[:-HISTORY]:
            if _runs[old].status != "running":
                del _runs[old]
        return run


# PostgreSQL session lock: общий для всех процессов, не занимает транзакцию во время сети.
# Пространство из двух целых отделено от одноключевых advisory locks и блокировки обслуживания.
_LOCK_NAMESPACE = 1095121110


def _acquire_lock(source: str):
    conn = get_engine().connect()
    try:
        acquired = q.scalar(conn, "SELECT pg_try_advisory_lock(:ns, hashtext(:source))",
                            {"ns": _LOCK_NAMESPACE, "source": source})
        conn.commit()
    except BaseException:
        conn.invalidate()  # сервер мог взять блокировку, а ответ потеряться
        conn.close()
        raise
    if not acquired:
        conn.close()
        raise conflict("Загрузка из источника уже выполняется в другом процессе", "sync_running")
    return conn


def _locked_tx(run: SyncRun, fn, *, user_id=None, readonly=False):
    """Блокировка и запись на одном соединении: после потери lock данные не применяются."""
    conn = run._lock_connection
    if conn is None:
        raise RuntimeError("Блокировка загрузки отсутствует")
    with conn.begin():
        if readonly:
            q.execute(conn, "SET TRANSACTION READ ONLY")
        held = q.scalar(conn, """SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory'
            AND pid=pg_backend_pid() AND granted AND classid=CAST(:ns AS oid)
            AND objid=CAST((hashtext(:source)::bigint & 4294967295) AS oid) AND objsubid=2)""",
                        {"ns": _LOCK_NAMESPACE, "source": run.source})
        if not held:
            raise RuntimeError("Блокировка загрузки потеряна")
        if user_id is not None:
            q.execute(conn, "SELECT set_config('afisha.user_id', :u, true)", {"u": str(user_id)})
        return fn(conn)


def _release_lock(run: SyncRun):
    conn, run._lock_connection = run._lock_connection, None
    if conn is None:
        return
    try:
        ok = q.scalar(conn, "SELECT pg_advisory_unlock(:ns, hashtext(:source))",
                      {"ns": _LOCK_NAMESPACE, "source": run.source})
        conn.commit()
        if not ok:
            raise RuntimeError("Блокировка загрузки потеряна при освобождении")
    except BaseException:
        conn.invalidate()  # блокировка не должна утечь в пул
        log.exception("Не удалось освободить блокировку загрузки %s", run.source)
    finally:
        conn.close()


# ---------------------------------------------------------------- запуск

def _active_cities(conn: Connection, slugs: Optional[List[str]]) -> List[Dict[str, Any]]:
    rows = q.rows(conn, "SELECT id, name, slug FROM city WHERE is_active ORDER BY id")
    if not slugs:
        return rows
    by_slug = {r["slug"]: r for r in rows}
    errors = Problems()
    unknown = [s for s in slugs if s not in by_slug]
    if unknown:
        errors.add("cities", "Неизвестные города: %s. Доступны: %s" % (", ".join(unknown), ", ".join(by_slug)))
    errors.raise_if_any()
    return [by_slug[s] for s in dict.fromkeys(slugs)]


def start(source: str, mode: str = "incremental", cities: Optional[List[str]] = None, days: int = DEFAULT_DAYS,
          max_pages: int = DEFAULT_PAGES, user_id: Optional[int] = None, automatic: bool = False, background: bool = True,
          audit_request: bool = False, ip: Optional[str] = None, scheduled_at: Optional[datetime] = None) -> SyncRun:
    """Проверяет запрос и запускает загрузку. Ошибки запроса: 422 (поля), 404 (источника нет), 409 (отключён или уже выполняется)."""
    errors = Problems()
    if source not in SUPPORTED:
        errors.add("source", "Загрузка для источника «%s» не поддерживается. Доступны: %s" % (source, ", ".join(SUPPORTED)))
    if mode not in MODES:
        errors.add("mode", "Режим: %s" % " или ".join(MODES))
    if not 1 <= days <= MAX_DAYS:
        errors.add("days", "Срок загрузки — от 1 до %d суток" % MAX_DAYS)
    if not 1 <= max_pages <= MAX_PAGES:
        errors.add("max_pages", "Число страниц на город — от 1 до %d" % MAX_PAGES)
    errors.raise_if_any()

    def check(conn: Connection):
        row = q.one(conn, "SELECT id, name, is_enabled FROM api_source WHERE code = :c", {"c": source})
        if row is None:
            raise ApiError(404, "not_found", HTTP_TITLES[404], "Источник «%s» не найден в таблице api_source" % source)
        if not row["is_enabled"]:
            raise conflict("Источник «%s» отключён: включите его на экране «Внешние API»" % row["name"], "source_disabled")
        return _active_cities(conn, cities)

    chosen = run_tx(check, readonly=True)
    conn = _acquire_lock(source)
    run = None
    try:
        if automatic:
            def still_due(c):
                row = q.one(c, "SELECT is_enabled, auto_sync_enabled, last_sync_at, sync_interval_min FROM api_source WHERE code = :c", {"c": source})
                now = scheduled_at or datetime.now(timezone.utc)
                return bool(row and row["is_enabled"] and row["auto_sync_enabled"] and
                            (row["last_sync_at"] is None or now >= row["last_sync_at"] + timedelta(minutes=row["sync_interval_min"])))
            probe = SyncRun(id=0, source=source, mode=mode, cities=[], days=days, max_pages=max_pages,
                            requested_by=user_id, _lock_connection=conn)
            if not _locked_tx(probe, still_due, readonly=True):
                raise conflict("Автосинхронизация уже не требуется", "sync_not_due")
        run = _register(lambda: (source, SyncRun(id=next(_ids), source=source, mode=mode, cities=[c["slug"] for c in chosen], days=days,
                                                 max_pages=max_pages, requested_by=user_id, automatic=automatic, _lock_connection=conn)))
        if audit_request:
            if user_id is None:
                raise ValueError("Для аудита запуска требуется пользователь")
            _locked_tx(run, lambda c: audit.write(c, user_id, "update", "external_sync_request", None, "info",
                       new={"source": source, "mode": mode, "action": "requested"}, ip=ip), user_id=user_id)
        if background:
            runner.submit(execute, run.id)
        return run
    except BaseException:
        if run is None:
            run = SyncRun(id=0, source=source, mode=mode, cities=[], days=days, max_pages=max_pages,
                          requested_by=user_id, _lock_connection=conn)
        else:
            with _lock:
                _runs.pop(run.id, None)
        _release_lock(run)
        raise


def get(run_id: int) -> Optional[SyncRun]:
    with _lock:
        return _runs.get(run_id)


# ---------------------------------------------------------------- запись в БД

_VENUE_FIELDS = "name, address, latitude, longitude, phone, website_url, description"
_EVENT_FIELDS = "title, description, start_at, end_at, age_limit, image_url, source_url, venue_id, category_id"


def upsert_venue(conn: Connection, source_id: int, city_id: int, place: kudago.ExtPlace) -> Dict[str, Any]:
    """{"id", "action"}: created | updated | unchanged | reused (совпала с существующей) | skipped (в корзине)."""
    params = {"s": source_id, "e": place.external_id, "c": city_id, "n": place.name, "a": place.address, "lat": place.latitude,
              "lon": place.longitude, "ph": place.phone, "w": place.website_url, "d": place.description}
    row = q.one(conn, "SELECT id, deleted_at FROM venue WHERE api_source_id = :s AND external_id = :e FOR UPDATE", params)
    if row is not None:
        if row["deleted_at"] is not None:
            return {"id": None, "action": "skipped", "reason": "площадка в корзине"}
        changed = q.scalar(conn, """
            UPDATE venue SET city_id = :c, name = :n, address = :a, latitude = CAST(:lat AS numeric), longitude = CAST(:lon AS numeric),
                   phone = :ph, website_url = :w, description = :d
             WHERE id = :id AND (city_id, name, address, latitude, longitude, phone, website_url, description) IS DISTINCT FROM
                   (:c, :n, :a, CAST(:lat AS numeric), CAST(:lon AS numeric), :ph, :w, :d) RETURNING id""", dict(params, id=row["id"]))
        return {"id": row["id"], "action": "updated" if changed else "unchanged"}
    twin = q.scalar(conn, """
        SELECT id FROM venue WHERE city_id = :c AND lower(name) = lower(:n) AND lower(address) = lower(:a) AND deleted_at IS NULL""", params)
    if twin is not None:
        return {"id": twin, "action": "reused"}
    new_id = q.scalar(conn, """
        INSERT INTO venue (city_id, api_source_id, external_id, name, address, latitude, longitude, phone, website_url, description)
        VALUES (:c, :s, :e, :n, :a, CAST(:lat AS numeric), CAST(:lon AS numeric), :ph, :w, :d) RETURNING id""", params)
    return {"id": new_id, "action": "created"}


def upsert_event(conn: Connection, source_id: int, venue_id: int, category_id: int, ev: kudago.ExtEvent,
                 page: kudago.Page) -> Dict[str, Any]:
    """{"action"}: created | updated | unchanged | skipped (в корзине). Статус существующего мероприятия не меняется."""
    params = {"s": source_id, "e": ev.external_id, "v": venue_id, "cat": category_id, "t": ev.title, "d": ev.description,
              "st": ev.start_at, "en": ev.end_at, "age": ev.age_limit, "img": ev.image_url, "url": ev.source_url}
    row = q.one(conn, "SELECT id, deleted_at, source_fetched_at, source_stale FROM event WHERE api_source_id = :s AND external_id = :e FOR UPDATE", params)
    if row is not None:
        if row["deleted_at"] is not None:
            return {"action": "skipped", "reason": "мероприятие в корзине"}
        # Нельзя перезаписать более новый применённый ответ старой страницей кеша.
        if row["source_fetched_at"] is not None and (page.fetched_at is None or page.fetched_at < row["source_fetched_at"]):
            return {"action": "unchanged"}
        changed = q.scalar(conn, """
            UPDATE event SET title = :t, description = :d, start_at = :st, end_at = :en, age_limit = :age, image_url = :img,
                   source_url = :url, venue_id = :v, category_id = :cat
             WHERE id = :id AND (title, description, start_at, end_at, age_limit, image_url, source_url, venue_id, category_id)
                   IS DISTINCT FROM (:t, :d, :st, :en, :age, :img, :url, :v, :cat) RETURNING id""", dict(params, id=row["id"]))
        # Cache hit не доказывает восстановление источника после предыдущего отказа.
        stale = True if page.stale else row["source_stale"] if page.from_cache else False if page.fetched_at else None
        q.execute(conn, "UPDATE event SET source_fetched_at = :at, source_stale = :stale WHERE id = :id "
                        "AND (source_fetched_at, source_stale) IS DISTINCT FROM (:at, :stale)",
                  {"at": page.fetched_at, "stale": stale, "id": row["id"]})
        return {"action": "updated" if changed else "unchanged"}
    q.execute(conn, """
        INSERT INTO event (venue_id, category_id, api_source_id, external_id, source_url, title, description, start_at, end_at,
                           age_limit, image_url, status, source_fetched_at, source_stale)
        VALUES (:v, :cat, :s, :e, :url, :t, :d, :st, :en, :age, :img, 'published', :fetched, :stale)""",
        dict(params, fetched=page.fetched_at, stale=True if page.stale else None if page.from_cache or not page.fetched_at else False))
    return {"action": "created"}


def _category_map(conn: Connection) -> Dict[str, Any]:
    rows = q.rows(conn, "SELECT id, slug, external_slug FROM category ORDER BY sort_order, id")
    by_external = {r["external_slug"]: r["id"] for r in rows if r["external_slug"]}
    fallback = next((r["id"] for r in rows if r["slug"] == "other"), rows[0]["id"] if rows else None)
    return {"by_external": by_external, "fallback": fallback}


# ---------------------------------------------------------------- выполнение

class _Stop(Exception):
    """Загрузку нельзя продолжать (источник отключён и т. п.)."""


def _page_note(run: SyncRun, page: kudago.Page) -> None:
    run.requests_from_cache += 1 if page.from_cache else 0
    if page.stale:
        run.requests_stale += 1
        run.warn("Источник недоступен: использованы сохранённые ранее (устаревшие) данные")


def _safely(conn: Connection, run: SyncRun, what: str, fn):
    """Запись одной строки в точке сохранения: её сбой не откатывает остальные записи страницы."""
    try:
        with conn.begin_nested():
            return fn()
    except DBAPIError as exc:
        text = mask_secrets(str(getattr(exc, "orig", exc)).strip().splitlines()[0])[:200]
        run.skip("не записано: ошибка БД")
        run.error("%s: %s" % (what, text))
        return None


def _sync_places(run: SyncRun, source_id: int, city: Dict[str, Any], venue_ids: Dict[str, int], pages) -> None:
    for number, page in enumerate(pages, 1):
        run.step = "%s: площадки, страница %d" % (city["name"], number)
        _page_note(run, page)

        def write(conn: Connection):
            for raw in page.items:
                place, reason = kudago.place_from(raw)
                if place is None:
                    run.skip("площадка: " + reason)
                    continue
                res = _safely(conn, run, "площадка %s" % place.external_id, lambda: upsert_venue(conn, source_id, city["id"], place))
                if res is None:
                    continue
                if res["id"] is None:
                    run.skip("площадка: " + res["reason"])
                    continue
                venue_ids[place.external_id] = res["id"]
                key = {"created": "venues_created", "updated": "venues_updated"}.get(res["action"], "venues_unchanged")
                run.counters[key] += 1
        _locked_tx(run, write, user_id=run.requested_by)


def _sync_events(run: SyncRun, source_id: int, city: Dict[str, Any], venue_ids: Dict[str, int], cats: Dict[str, Any],
                 now: datetime, pages) -> None:
    unknown = set(run.unknown_categories)
    for number, page in enumerate(pages, 1):
        run.step = "%s: мероприятия, страница %d" % (city["name"], number)
        _page_note(run, page)

        def write(conn: Connection):
            for raw in page.items:
                ev, reason = kudago.event_from(raw, now)
                if ev is None:
                    run.skip(reason)
                    continue
                venue_id = venue_ids.get(ev.place_external_id)
                if venue_id is None and ev.place is not None:                  # площадка пришла только внутри события
                    res = _safely(conn, run, "площадка %s" % ev.place.external_id, lambda: upsert_venue(conn, source_id, city["id"], ev.place))
                    if res and res["id"] is not None:
                        venue_id = venue_ids[ev.place_external_id] = res["id"]
                        run.counters["venues_" + {"created": "created", "updated": "updated"}.get(res["action"], "unchanged")] += 1
                if venue_id is None:
                    venue_id = q.scalar(conn, "SELECT id FROM venue WHERE api_source_id = :s AND external_id = :e AND deleted_at IS NULL",
                                        {"s": source_id, "e": ev.place_external_id})
                if venue_id is None:
                    run.skip("нет данных площадки")
                    continue
                category_id = next((cats["by_external"][s] for s in ev.category_slugs if s in cats["by_external"]), None)
                if category_id is None:
                    unknown.update(s for s in ev.category_slugs if s not in cats["by_external"])
                    category_id = cats["fallback"]
                res = _safely(conn, run, "мероприятие %s" % ev.external_id, lambda: upsert_event(conn, source_id, venue_id, category_id, ev, page))
                if res is None:
                    continue
                if res["action"] == "skipped":
                    run.skip(res["reason"])
                else:
                    run.counters["events_" + res["action"]] += 1
        _locked_tx(run, write, user_id=run.requested_by)
    run.unknown_categories = sorted(unknown)


def execute(run_id: int) -> None:
    """Рабочая часть запуска (в потоке пула). Ничего не бросает наружу: итог — в состоянии запуска, журнале аудита и api_source."""
    with _lock:
        run = _runs.get(run_id)
        if run is None or run._executing or run.status != "running":
            return
        run._executing = True
    try:
        failed = False
        try:
            now = datetime.now(timezone.utc)
            use_cache = run.mode != "full"
            info = _locked_tx(run, lambda c: {"source": q.one(c, "SELECT id FROM api_source WHERE code = :c", {"c": run.source}),
                                             "cities": [r for r in _active_cities(c, run.cities)], "cats": _category_map(c)}, readonly=True)
            source_id = info["source"]["id"]
            run.step = "Категории KudaGo"
            try:
                remote = kudago.categories(run.requested_by, use_cache, allow_stale=False)
                category_size = len(json.dumps(remote, ensure_ascii=False).encode("utf-8"))
                if category_size > MAX_STAGED_BYTES:
                    raise _Stop("превышен общий предел данных загрузки")
                known = set(info["cats"]["by_external"])
                run.unknown_categories = sorted(c["slug"] for c in remote if isinstance(c.get("slug"), str) and c["slug"] not in known)
                del remote
            except ExternalApiError as exc:
                run.error("категории: %s" % (exc.detail or exc.title))
                run._forbidden = exc.upstream_status == 403
                raise _Stop from exc
            # Сначала собрать все страницы: сетевой отказ не оставляет частично применённые площадки/мероприятия.
            # Временный файл закрывается и удаляется при любом выходе; общий размер ограничен.
            with tempfile.TemporaryFile(mode="w+b") as staged:
                index = {}
                for city in info["cities"]:
                    try:
                        run.step = "%s: получение страниц" % city["name"]
                        for kind, pages in (
                            ("places", kudago.places_pages(city["slug"], max_pages=run.max_pages, user_id=run.requested_by, use_cache=use_cache, allow_stale=False)),
                            ("events", kudago.events_pages(city["slug"], now, now + timedelta(days=run.days), max_pages=run.max_pages,
                                                          user_id=run.requested_by, use_cache=use_cache, allow_stale=False)),
                        ):
                            begin = staged.tell()
                            for page in pages:
                                line = json.dumps([page.items, page.has_next, page.from_cache, page.stale, page.fetched_at.isoformat() if page.fetched_at else None], ensure_ascii=False).encode("utf-8") + b"\n"
                                if category_size + staged.tell() + len(line) > MAX_STAGED_BYTES:
                                    raise _Stop("превышен общий предел данных загрузки")
                                staged.write(line)
                            index[(city["slug"], kind)] = (begin, staged.tell())
                    except ExternalApiError as exc:
                        run.error("%s: %s" % (city["name"], exc.detail or exc.title))
                        run._forbidden = exc.upstream_status == 403
                        raise _Stop from exc

                def read_pages(city, kind):
                    begin, end = index[(city["slug"], kind)]
                    staged.seek(begin)
                    while staged.tell() < end:
                        items, has_next, from_cache, stale, fetched_at = json.loads(staged.readline())
                        yield kudago.Page(items, has_next, from_cache, stale,
                                          datetime.fromisoformat(fetched_at) if fetched_at else None)

                for city in info["cities"]:
                    venue_ids: Dict[str, int] = {}
                    _sync_places(run, source_id, city, venue_ids, read_pages(city, "places"))
                    _sync_events(run, source_id, city, venue_ids, info["cats"], now, read_pages(city, "events"))
        except _Stop as exc:
            failed = True
            if str(exc):
                run.error(str(exc))
        except Exception as exc:  # noqa: BLE001 - загрузка не должна ронять поток пула
            failed = True
            log.exception("Загрузка %s #%d завершилась сбоем", run.source, run.id)
            run.error("непредвиденная ошибка: %s" % (mask_secrets(str(exc).strip().splitlines()[0])[:200] if str(exc).strip() else type(exc).__name__))
        _finish(run, failed)

    finally:
        _release_lock(run)
        with _lock:
            if run.status == "running":
                run.status = "failed"
                run.finished_at = datetime.now(timezone.utc)
                run.step = "Завершено с ошибками"
            run._executing = False


def _finish(run: SyncRun, failed: bool) -> None:
    run.finished_at = datetime.now(timezone.utc)
    run.status = "failed" if failed else "done"
    run.step = ("Завершено" if not failed else
                "Завершено: источник отказал в доступе (HTTP 403)" if run._forbidden else "Завершено с ошибками")
    unhealthy = failed or run.requests_stale > 0                  # источник не отвечал, даже если выручил устаревший кеш
    summary = run.public()
    try:
        def work(conn: Connection):
            row = q.one(conn, "SELECT id FROM api_source WHERE code = :c", {"c": run.source})
            q.execute(conn, "UPDATE api_source SET last_sync_at = CURRENT_TIMESTAMP, last_status = :s WHERE id = :id",
                      {"s": "error" if unhealthy else "ok", "id": row["id"]})
            if unhealthy:
                # Сбой относится только к выбранным городам и источнику; время получения не меняется.
                q.execute(conn, """UPDATE event e SET source_stale = true FROM venue v JOIN city ci ON ci.id = v.city_id
                    WHERE e.venue_id = v.id AND e.api_source_id = :source AND ci.slug = ANY(:cities)
                      AND e.source_stale IS DISTINCT FROM true""", {"source": row["id"], "cities": run.cities})
            audit.write(conn, run.requested_by, "sync", "api_source", row["id"], "warning" if unhealthy else "info", None,
                        {"mode": run.mode, "venues": summary["venues"], "events": summary["events"],
                         "unknown_categories_count": len(run.unknown_categories), "warnings_count": len(run.warnings),
                         "errors_count": len(run.errors), "status": run.status})
        _locked_tx(run, work)
    except Exception:  # noqa: BLE001
        log.exception("Не удалось записать итог загрузки %s #%d", run.source, run.id)
    log.info("Загрузка %s #%d: %s; площадки %s, мероприятия %s", run.source, run.id, run.status, summary["venues"], summary["events"])


# ---------------------------------------------------------------- автозагрузка по расписанию

def auto_tick(now: Optional[datetime] = None) -> List[int]:
    """Проход планировщика: для источников с включённой автосинхронизацией, у которых прошёл sync_interval_min, запускает загрузку."""
    now = now or datetime.now(timezone.utc)
    sources = run_tx(lambda c: q.rows(c, """
        SELECT code, last_sync_at, sync_interval_min FROM api_source WHERE auto_sync_enabled AND is_enabled ORDER BY id"""), readonly=True)
    started: List[int] = []
    for src in sources:
        if src["code"] not in SUPPORTED or running(src["code"]) is not None:
            continue
        if src["last_sync_at"] is not None and now < src["last_sync_at"] + timedelta(minutes=src["sync_interval_min"]):
            continue
        try:
            started.append(start(src["code"], automatic=True, scheduled_at=now).id)
        except ApiError as exc:
            if exc.code != "sync_not_due":
                log.warning("Автозагрузка %s не запущена: %s", src["code"], exc.detail or exc.title)
    return started
