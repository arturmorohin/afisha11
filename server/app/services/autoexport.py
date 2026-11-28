"""Выгрузка по расписанию шаблона (ЭКС-06, приёмочный сценарий ПТ-24).

У шаблона экспорта может быть расписание в формате cron. Планировщик раз в минуту просматривает такие шаблоны и для тех, у кого
наступило время, создаёт задачу выгрузки от имени владельца шаблона; дальше задача идёт тем же путём, что и ручная (очередь,
прогресс, файл в списке задач, срок хранения файла 7 суток).

Как решается, подошло ли время. У каждого запуска в параметрах задачи хранится «слот» — момент расписания, которому он соответствует
(`scheduled_for`). Точка отсчёта для шаблона — слот последнего запуска, а если запусков ещё не было — момент создания или
последнего изменения шаблона. Если после точки отсчёта в расписании был хотя бы один момент, не позже «сейчас», шаблон «созрел»;
слотом запуска становится последний из таких моментов. Отсюда три свойства:

* нет дублей: один слот — одна задача, даже если проход планировщика повторился или часы сервера и БД немного расходятся;
* нет «лавины» после простоя: пропущенные запуски выполняются один раз (последний слот), а не по разу за каждый пропущенный;
* включённый или изменённый шаблон не «догоняет» прошлое: расписание начинает действовать с момента сохранения.

Если предыдущий запуск того же шаблона ещё в очереди или выполняется, новый слот ждёт: выгрузки одного шаблона не копятся.
Защита от одновременных проходов — блокировка строки шаблона FOR UPDATE SKIP LOCKED и повторная проверка уже под блокировкой.
"""
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.engine import Connection

from ..core import cron
from ..core.errors import ApiError
from ..db import sql as q
from ..db.session import run_tx
from ..jobs import runner
from . import exporter, jobs, templates

log = logging.getLogger("afisha.autoexport")


def _owner(conn: Connection, owner_id: int) -> Optional[exporter.Actor]:
    """Владелец шаблона по состоянию на сейчас; отключённая или удалённая учётная запись выгружать не может."""
    row = q.one(conn, """
        SELECT u.id, r.code AS role, u.is_active, u.deleted_at
          FROM user_account u JOIN user_role r ON r.id = u.role_id WHERE u.id = :id""", {"id": owner_id})
    if row is None or not row["is_active"] or row["deleted_at"] is not None:
        return None
    return exporter.Actor(id=row["id"], is_admin=row["role"] == exporter.ROLE_ADMIN)


def _reference(conn: Connection, template: Dict[str, Any]) -> datetime:
    """Точка отсчёта: слот последнего запуска или, если запусков не было, момент создания/изменения шаблона."""
    last = q.scalar(conn, """
        SELECT max((options->>'scheduled_for')::timestamptz) FROM import_job
         WHERE template_id = :t AND job_type = 'export' AND options ? 'scheduled_for'""", {"t": template["id"]})
    base = max(template["created_at"], template["updated_at"])
    return max(last, base) if last else base


def _busy(conn: Connection, template_id: int) -> bool:
    """Предыдущий запуск по расписанию этого шаблона ещё не закончился."""
    return q.scalar(conn, """
        SELECT 1 FROM import_job WHERE template_id = :t AND job_type = 'export' AND status IN ('queued', 'running')
           AND (options->>'scheduled')::boolean LIMIT 1""", {"t": template_id}) is not None


def slot_for(conn: Connection, template: Dict[str, Any], now: datetime) -> Optional[datetime]:
    """Слот, по которому шаблону пора запускаться, или None."""
    try:
        trigger = cron.parse(template["schedule_cron"])
    except cron.CronError:
        log.warning("Шаблон %s: расписание «%s» не разбирается, запуск пропущен", template["id"], template["schedule_cron"])
        return None
    return cron.last_fire(trigger, _reference(conn, template), now)


def _failed_job(conn: Connection, template: Dict[str, Any], owner_id: int, slot: datetime, reason: str) -> int:
    """Запуск, который нельзя даже подготовить (права владельца изменились, столбец удалён и т. п.), всё равно появляется в списке
    задач — со статусом «Ошибка» и причиной. Иначе владелец не узнал бы, что выгрузка не делается, а планировщик пытался бы заново
    каждую минуту."""
    options = {"format": template["file_format"], "scheduled": True, "scheduled_for": slot.astimezone(timezone.utc).isoformat()}
    job_id = jobs.create(conn, owner_id, "export", template["entity_type"], None, template["file_format"], template["id"], options, limit=False)
    jobs.finish_sql(conn, job_id, "failed", rows_total=0, rows_ok=0, rows_failed=0, report=None,
                    result={"message": reason, "errors_total": 0})
    return job_id


def start_one(conn: Connection, template_id: int, now: datetime) -> Optional[int]:
    """Одна транзакция на шаблон: блокировка → повторная проверка → задача. Возвращает номер задачи в очереди (None — запускать нечего
    или задача сразу завершилась ошибкой подготовки)."""
    template = templates.lock_scheduled(conn, template_id)
    if template is None:
        return None
    slot = slot_for(conn, template, now)
    if slot is None or _busy(conn, template_id):
        return None
    actor = _owner(conn, template["owner_id"])
    if actor is None:
        return None
    try:
        return exporter.schedule(conn, template, actor, slot)
    except ApiError as exc:
        # make_plan только читает данные, поэтому транзакция жива и можно записать «ошибочную» задачу
        _failed_job(conn, template, actor.id, slot, "Запуск по расписанию не выполнен. " + (exc.detail or exc.title))
        log.warning("Шаблон %s: запуск по расписанию не подготовлен: %s", template_id, exc.detail or exc.title)
        return None


def run_due(now: Optional[datetime] = None) -> List[int]:
    """Проход планировщика: создаёт задачи для всех «созревших» шаблонов и ставит их в очередь. Возвращает номера задач.
    Ошибка одного шаблона не мешает остальным."""
    now = now or datetime.now(timezone.utc)
    candidates = run_tx(lambda c: [t["id"] for t in templates.due_exports(c)], readonly=True)
    started: List[int] = []
    for template_id in candidates:
        try:
            job_id = run_tx(lambda c: start_one(c, template_id, now), retries=1)
        except Exception:  # noqa: BLE001 - один шаблон не должен останавливать остальные
            log.exception("Шаблон %s: сбой запуска по расписанию", template_id)
            continue
        if job_id is not None:
            runner.submit(exporter.run_export_job, job_id)     # после фиксации транзакции: рабочий поток увидит задачу
            started.append(job_id)
    if started:
        log.info("Выгрузка по расписанию: запущено задач — %d (%s)", len(started), ", ".join(str(i) for i in started))
    return started
