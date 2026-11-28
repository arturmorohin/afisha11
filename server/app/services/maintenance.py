"""Служебный проход (АДМ-10, ПТ-28): регулярная уборка и плановые переходы состояний.

Что делает проход (каждый шаг — отдельная короткая транзакция, поэтому сбой одного шага не откатывает и не останавливает остальные;
так записано в таблице блокировок ТЗ, строка «Служебный проход»):

* orders           — просроченные заказы «Новый» отменяются, билеты возвращаются в продажу (БП-01);
* events           — мероприятия, которые закончились, становятся «Завершено», а их оплаченные заказы — «Завершён» (МЕР-07);
* api_cache        — записи кеша внешних API, срок которых истёк более api_cache_keep_days суток назад, удаляются (ПТ-28);
* sessions         — сессии, истёкшие или отозванные более SESSION_KEEP_DAYS суток назад, удаляются;
* recommendations  — просроченные и не скрытые пользователем рекомендации старше суток удаляются (при открытии они пересчитаются);
* trash            — мероприятия из корзины старше trash_keep_days суток удаляются окончательно, если по ним нет заказов и отзывов (БП-16);
* job_files        — файлы выгрузок и «осиротевшие» каталоги задач старше EXPORT_KEEP_DAYS суток удаляются, временные файлы загрузки
                     старше суток тоже.

Журнал аудита здесь не чистится намеренно: у роли приложения нет права удалять из audit_log (триггер UA030 и REVOKE), по ТЗ
срок хранения audit_retention_days применяет владелец схемы (fn_purge_audit).

Те же шаги вызывает ручной запуск администратором (метод 135), поэтому результат — понятный JSON: по каждому шагу «ок / ошибка»,
число обработанных записей и длительность.
"""
import logging
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.exc import DBAPIError

from ..core.context import get_settings
from ..core.errors import sqlstate_of
from ..db import sql as q
from ..db.session import run_tx
from . import audit, orders, recommendations
from . import settings as sysset
from .exporter import EXPORT_KEEP_DAYS

log = logging.getLogger("afisha.maintenance")

SESSION_KEEP_DAYS = 30        # сколько суток хранить истёкшие и отозванные сессии (для разбора инцидентов)
TEMP_KEEP_HOURS = 24          # временные файлы загрузки в data/tmp
TRASH_BATCH = 200             # мероприятий за один проход при окончательном удалении (остальные — в следующую минуту)


# ---------------------------------------------------------------- шаги, работающие с БД

def expire_orders() -> Dict[str, Any]:
    return {"count": run_tx(lambda c: orders.expire_orders(c))}


def finish_events() -> Dict[str, Any]:
    done = run_tx(lambda c: orders.finish_events(c))
    return {"count": done["events"] + done["orders"], "events": done["events"], "orders": done["orders"]}


def purge_api_cache() -> Dict[str, Any]:
    """ПТ-28: удаляются записи, срок которых истёк раньше, чем api_cache_keep_days суток назад; свежие и недавно устаревшие остаются
    (они нужны для показа «устаревших» данных, если источник недоступен)."""
    def work(conn) -> Dict[str, Any]:
        days = int(sysset.get("api_cache_keep_days", conn))
        deleted = q.execute(conn, "DELETE FROM api_cache WHERE expires_at < CURRENT_TIMESTAMP - make_interval(days => CAST(:d AS int))", {"d": days})
        if deleted:
            audit.write(conn, None, "purge", "api_cache", None, "info", None, {"deleted": deleted, "older_than_days": days})
        return {"count": deleted, "keep_days": days}
    return run_tx(work)


def purge_sessions() -> Dict[str, Any]:
    deleted = run_tx(lambda c: q.execute(c, """
        DELETE FROM user_session
         WHERE LEAST(expires_at, COALESCE(revoked_at, expires_at)) < CURRENT_TIMESTAMP - make_interval(days => CAST(:d AS int))""",
                                         {"d": SESSION_KEEP_DAYS}))
    return {"count": deleted}


def purge_recommendations() -> Dict[str, Any]:
    return {"count": run_tx(lambda c: recommendations.purge_stale(c))}


def purge_trash() -> Dict[str, Any]:
    """БП-16: окончательно удаляются мероприятия из корзины старше trash_keep_days суток без заказов и отзывов. Каждое — в своей точке
    сохранения: если за время прохода появилась ссылка (внешний ключ не даст удалить), пропускается только это мероприятие."""
    def work(conn) -> Dict[str, Any]:
        days = int(sysset.get("trash_keep_days", conn))
        ids = [r["id"] for r in q.rows(conn, """
            SELECT e.id FROM event e
             WHERE e.deleted_at IS NOT NULL AND e.deleted_at < CURRENT_TIMESTAMP - make_interval(days => CAST(:d AS int))
               AND NOT EXISTS (SELECT 1 FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id WHERE tt.event_id = e.id)
               AND NOT EXISTS (SELECT 1 FROM review r WHERE r.event_id = e.id)
             ORDER BY e.id LIMIT :n FOR UPDATE OF e SKIP LOCKED""", {"d": days, "n": TRASH_BATCH})]
        deleted = 0
        for event_id in ids:
            try:
                with conn.begin_nested():
                    deleted += q.execute(conn, "DELETE FROM event WHERE id = :id", {"id": event_id})
            except DBAPIError as exc:
                if sqlstate_of(exc) != "23503":          # foreign_key_violation: ссылка появилась только что
                    raise
                log.info("Мероприятие %s осталось в корзине: появились связанные записи", event_id)
        return {"count": deleted, "keep_days": days}
    return run_tx(work)


# ---------------------------------------------------------------- шаг, работающий с файлами

def _older_than(path: Path, moment: datetime) -> bool:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < moment
    except OSError:
        return False


def purge_files() -> Dict[str, Any]:
    """Файлы выгрузок хранятся EXPORT_KEEP_DAYS суток (потом скачивание отвечает 404 file_expired), каталоги задач в очереди и в
    работе не трогаются. Временные файлы загрузки (data/tmp) остаются только на случай обрыва загрузки — их уборка через сутки."""
    root = Path(get_settings().data_dir)
    now = datetime.now(timezone.utc)
    removed_jobs, removed_tmp = 0, 0

    job_root = root / "jobs"
    if job_root.is_dir():
        cutoff = now - timedelta(days=EXPORT_KEEP_DAYS)
        old = [p for p in job_root.iterdir() if p.is_dir() and p.name.isdigit() and _older_than(p, cutoff)]
        if old:
            ids = [int(p.name) for p in old]
            busy = {r["id"] for r in run_tx(lambda c: q.rows(
                c, "SELECT id FROM import_job WHERE id = ANY(:ids) AND status IN ('queued', 'running')", {"ids": ids}), readonly=True)}
            for path in old:
                if int(path.name) not in busy:
                    shutil.rmtree(path, ignore_errors=True)
                    removed_jobs += 1

    tmp_root = root / "tmp"
    if tmp_root.is_dir():
        cutoff = now - timedelta(hours=TEMP_KEEP_HOURS)
        for path in tmp_root.iterdir():
            if path.is_file() and _older_than(path, cutoff):
                try:
                    path.unlink()
                    removed_tmp += 1
                except OSError:
                    pass
    return {"count": removed_jobs + removed_tmp, "job_dirs": removed_jobs, "temp_files": removed_tmp}


# ---------------------------------------------------------------- проход целиком

STEPS: List[Tuple[str, str, Callable[[], Dict[str, Any]]]] = [
    ("orders", "Просроченные заказы", expire_orders),
    ("events", "Завершение мероприятий", finish_events),
    ("api_cache", "Очистка кеша внешних API", purge_api_cache),
    ("sessions", "Очистка сессий", purge_sessions),
    ("recommendations", "Очистка рекомендаций", purge_recommendations),
    ("trash", "Окончательное удаление из корзины", purge_trash),
    ("job_files", "Очистка файлов задач", purge_files),
]


def run_all(steps: Optional[List[str]] = None) -> Dict[str, Any]:
    """Выполняет шаги по очереди; ошибка шага записывается в результат и в журнал, остальные шаги выполняются.
    steps — выполнить только перечисленные шаги (ключи из STEPS); по умолчанию все."""
    started = datetime.now(timezone.utc)
    result: Dict[str, Any] = {}
    failed = 0
    for key, title, fn in STEPS:
        if steps is not None and key not in steps:
            continue
        t0 = time.monotonic()
        try:
            item = {"ok": True, **fn()}
        except Exception as exc:  # noqa: BLE001 - сбой шага не должен останавливать остальные
            failed += 1
            log.exception("Служебный проход: шаг «%s» завершился ошибкой", title)
            item = {"ok": False, "count": 0, "error": str(exc).strip().splitlines()[0][:300] if str(exc).strip() else type(exc).__name__}
        item["title"] = title
        item["ms"] = int((time.monotonic() - t0) * 1000)
        result[key] = item
    total = sum(int(i.get("count") or 0) for i in result.values())
    summary = {"started_at": started.isoformat(), "duration_ms": int((datetime.now(timezone.utc) - started).total_seconds() * 1000),
               "steps": result, "failed": failed, "processed": total}
    if failed or total:
        log.info("Служебный проход: обработано записей %d, ошибок %d (%s)", total, failed,
                 ", ".join("%s=%s" % (k, v["count"] if v["ok"] else "ошибка") for k, v in result.items() if v["count"] or not v["ok"]))
    return summary
