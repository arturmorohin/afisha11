"""Служебный проход (АДМ-10, ПТ-28): регулярная уборка и плановые переходы состояний.

Что делает проход (каждый шаг — отдельная короткая транзакция, поэтому сбой одного шага не откатывает и не останавливает остальные;
так записано в таблице блокировок ТЗ, строка «Служебный проход»):

* orders           — просроченные заказы «Новый» отменяются, билеты возвращаются в продажу (БП-01);
* events           — мероприятия, которые закончились, становятся «Завершено», а их оплаченные заказы — «Завершён» (МЕР-07);
* api_cache        — инвалидированные записи и записи, истёкшие более api_cache_keep_days суток назад, удаляются (ПТ-28);
* sessions         — сессии старше SESSION_KEEP_DAYS и просроченные результаты идемпотентной оплаты удаляются;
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
from contextvars import ContextVar
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.engine import Connection
from filelock import Timeout

from ..core.context import get_settings
from ..core import fslocks
from ..db import sql as q
from ..db.session import get_engine, run_tx
from . import audit, recommendations
from .exporter import EXPORT_KEEP_DAYS

log = logging.getLogger("afisha.maintenance")

SESSION_KEEP_DAYS = 30        # сколько суток хранить истёкшие и отозванные сессии (для разбора инцидентов)
TEMP_KEEP_HOURS = 24          # временные файлы загрузки в data/tmp


# Во время защищённого прохода все транзакции используют соединение, удерживающее
# session lock: потеря соединения останавливает последующие шаги, а не запускает их
# без блокировки. При самостоятельном вызове шага используется обычный run_tx.
_pass_connection: ContextVar[Optional[Connection]] = ContextVar("maintenance_connection", default=None)


def _step_tx(fn, *, readonly=False):
    conn = _pass_connection.get()
    if conn is None:
        return run_tx(fn, readonly=readonly)
    with conn.begin():
        if readonly:
            q.execute(conn, "SET TRANSACTION READ ONLY")
        return fn(conn)


def expire_orders() -> Dict[str, Any]:
    return {"count": _step_tx(lambda c: q.scalar(c, "SELECT fn_expire_orders()"))}


def finish_events() -> Dict[str, Any]:
    # SQL-функция возвращает только число мероприятий (заказы завершаются внутри неё).
    return {"count": _step_tx(lambda c: q.scalar(c, "SELECT fn_finish_events()"))}


def purge_api_cache() -> Dict[str, Any]:
    """Применяет правило основной БД: старые и все инвалидированные записи."""
    def work(conn) -> Dict[str, Any]:
        days = q.scalar(conn, "SELECT fn_setting_int('api_cache_keep_days', 7)")
        deleted = q.scalar(conn, "SELECT fn_purge_api_cache(:days)", {"days": days})
        if deleted:
            audit.write(conn, None, "purge", "api_cache", None, "info", None, {"deleted": deleted, "older_than_days": days, "invalidated_included": True})
        return {"count": deleted, "keep_days": days}
    return _step_tx(work)


def purge_sessions() -> Dict[str, Any]:
    def work(conn):
        count = q.scalar(conn, "SELECT fn_purge_sessions(:days)", {"days": SESSION_KEEP_DAYS})
        # Просроченные сохранённые ответы содержат личные данные; не ждём занятую запись оплаты.
        q.execute(conn, """DELETE FROM payment_idempotency WHERE ctid IN
            (SELECT ctid FROM payment_idempotency WHERE expires_at <= CURRENT_TIMESTAMP
             ORDER BY expires_at LIMIT 1000 FOR UPDATE SKIP LOCKED)""")
        q.execute(conn, """DELETE FROM order_creation_idempotency WHERE ctid IN
            (SELECT ctid FROM order_creation_idempotency WHERE expires_at <= CURRENT_TIMESTAMP
             ORDER BY expires_at LIMIT 1000 FOR UPDATE SKIP LOCKED)""")
        return count
    return {"count": _step_tx(work)}


def purge_recommendations() -> Dict[str, Any]:
    # В fn_run_maintenance это DELETE, а не самостоятельная SQL-функция.
    return {"count": _step_tx(lambda c: recommendations.purge_stale(c))}


def purge_trash() -> Dict[str, Any]:
    def work(conn) -> Dict[str, Any]:
        days = q.scalar(conn, "SELECT fn_setting_int('trash_keep_days', 30)")
        return {"count": q.scalar(conn, "SELECT fn_purge_trash(:days)", {"days": days}), "keep_days": days}
    return _step_tx(work)


# ---------------------------------------------------------------- шаг, работающий с файлами

def _older_than(path: Path, moment: datetime) -> bool:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < moment
    except OSError:
        return False


def purge_files() -> Dict[str, Any]:
    """Очистка только после повторной проверки состояния и срока под файловой блокировкой.

    Писатель задачи/загрузки и скачивание используют те же файловые блокировки.
    Каталоги без строки БД считаются сиротами только после повторной проверки;
    строки активных задач и недавно завершённых задач никогда не удаляются.
    """
    root = Path(get_settings().data_dir)
    now = datetime.now(timezone.utc)
    removed_jobs, removed_tmp = 0, 0
    job_root = root / "jobs"
    cutoff = now - timedelta(days=EXPORT_KEEP_DAYS)
    if job_root.is_dir():
        for path in job_root.iterdir():
            if not path.name.isdigit() or path.is_symlink() or not path.is_dir() or not _older_than(path, cutoff):
                continue
            try:
                with fslocks.job_lock(int(path.name)).acquire(timeout=0):
                    if path.is_symlink() or not path.is_dir() or not _older_than(path, cutoff):
                        continue
                    row = _step_tx(lambda c: q.one(c, """SELECT status::text AS status,
                        finished_at < CURRENT_TIMESTAMP - make_interval(days => CAST(:days AS int)) AS expired
                        FROM import_job WHERE id = :id""", {"id": int(path.name), "days": EXPORT_KEEP_DAYS}), readonly=True)
                    if row is not None and (row["status"] in ("queued", "running") or not row["expired"]):
                        continue
                    try:
                        shutil.rmtree(path)
                        removed_jobs += 1
                    except FileNotFoundError:
                        pass  # другой уборщик уже удалил каталог
            except Timeout:
                continue  # файл создаётся, обрабатывается или скачивается

    tmp_root = root / "tmp"
    if tmp_root.is_dir():
        cutoff = now - timedelta(hours=TEMP_KEEP_HOURS)
        for path in tmp_root.iterdir():
            if not path.name.startswith("upload-") or not path.name.endswith(".part") or not path.is_file() or not _older_than(path, cutoff):
                continue
            try:
                with fslocks.upload_lock(path.name).acquire(timeout=0):
                    if path.is_file() and _older_than(path, cutoff):
                        try:
                            path.unlink()
                            removed_tmp += 1
                        except FileNotFoundError:
                            pass
            except Timeout:
                continue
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
        _check_lock()
        t0 = time.monotonic()
        try:
            item = {"ok": True, **fn()}
        except Exception as exc:  # noqa: BLE001 - сбой шага не должен останавливать остальные
            failed += 1
            log.exception("Служебный проход: шаг «%s» завершился ошибкой", title)
            item = {"ok": False, "count": 0, "error": str(exc).strip().splitlines()[0][:300] if str(exc).strip() else type(exc).__name__}
        _check_lock()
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


class MaintenanceBusy(Exception):
    """Проход уже выполняется в одном из процессов приложения."""


def _check_lock() -> None:
    conn = _pass_connection.get()
    if conn is None:
        return
    # Сессионная блокировка принадлежит именно этому backend, не просто существует.
    try:
        held = q.scalar(conn, """SELECT EXISTS (SELECT 1 FROM pg_locks
            WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND granted
              AND classid = 1095121109 AND objid = 135 AND objsubid = 2)""")
        conn.commit()
        if not held:
            raise RuntimeError("Блокировка служебного прохода потеряна")
    except BaseException:
        conn.invalidate()
        raise


def run_guarded() -> Dict[str, Any]:
    """Блокировка на соединении прохода переживает отдельные транзакции шагов.

    При разрыве соединения проход прерывается. SQL-обёртка с V014
    использует тот же ключ блокировки в транзакции.
    """
    with get_engine().connect() as conn:
        try:
            acquired = bool(q.scalar(conn, "SELECT pg_try_advisory_lock(1095121109, 135)"))
            conn.commit()
        except BaseException:
            # Ответ сервера мог потеряться после захвата блокировки.
            conn.invalidate()
            raise
        if not acquired:
            raise MaintenanceBusy()
        try:
            token = _pass_connection.set(conn)
            try:
                return run_all()
            finally:
                _pass_connection.reset(token)
        finally:
            try:
                unlocked = q.scalar(conn, "SELECT pg_advisory_unlock(1095121109, 135)")
                conn.commit()
                if not unlocked:
                    raise RuntimeError("Блокировка служебного прохода потеряна")
            except BaseException:
                conn.invalidate()
                raise
