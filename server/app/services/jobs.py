"""Задачи импорта и экспорта (приложение Г.9, методы 93–97; ИМП-09, ЭКС-05; жизненный цикл — приложение Е.5).

Задача — строка таблицы import_job. Её состояние — единственный источник правды о ходе работы: клиент опрашивает метод 94
и видит статус, процент и счётчики, а сама работа выполняется в потоке пула (jobs/runner.py) и пишет прогресс отдельными
короткими транзакциями. Благодаря этому:

* прогресс виден сразу, хотя запись импорта идёт одной большой незавершённой транзакцией (ИМП-06);
* отмена не зависит от памяти процесса: метод 95 ставит в строке задачи отметку `cancel_requested`, а рабочий поток читает её
  при каждом обновлении прогресса и откатывает транзакцию; задача в очереди отменяется сразу;
* после перезапуска сервера незавершённые задачи находятся по БД: «в очереди» запускаются заново, «выполняются» откатываются
  вместе с оборванной транзакцией и помечаются как ошибочные.

Переходы статусов проверяет триггер БД (trg_job_status_transition): queued→running, queued→failed, running→done,
running→failed, running→rolled_back. Служба не повторяет эту таблицу, а лишь выбирает подходящий переход.

Файлы задач лежат в `<AFISHA_DATA_DIR>/jobs/<номер задачи>/`: исходный файл импорта и файл результата экспорта. Имена файлов
выбирает сервер (не пользователь), поэтому подобрать путь вне каталога нельзя; имя из запроса хранится только в БД для показа.
"""
import csv
import io
import json
import logging
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.engine import Connection

from ..core.context import get_settings
from ..core.errors import conflict, not_found
from ..core.pagination import PageParams, order_by, page_of
from ..db import sql as q
from ..db.session import run_tx
from ..schemas import datafields as df

log = logging.getLogger("afisha.jobs")

STATUS_LABELS = {"queued": "В очереди", "running": "Выполняется", "done": "Завершена", "failed": "Ошибка", "rolled_back": "Откачена"}
TYPE_LABELS = {"import": "Импорт", "export": "Экспорт"}
ACTIVE = ("queued", "running")
REPORT_LIMIT = 10_000                      # записей в отчёте об ошибках: остальное отбрасывается, число ошибок сохраняется
SORTS = {"created_at": "j.created_at", "finished_at": "j.finished_at", "status": "j.status::text", "job_type": "j.job_type",
         "id": "j.id"}
PUBLIC_OPTIONS = ("format", "encoding", "delimiter", "mode", "mapping", "defaults", "columns", "filters", "selected", "scheduled", "scheduled_for",
                  "original_name", "cancel_requested")
REPORT_HEADER = ["Строка", "Колонка", "Поле", "Значение", "Причина"]

_SELECT = """
    SELECT j.id, j.user_id, u.login AS user_login, j.template_id, t.name AS template_name, j.job_type, j.entity_type, j.file_name,
           j.file_format, j.status::text AS status, j.progress_percent, j.rows_total, j.rows_ok, j.rows_failed, j.options,
           CASE WHEN j.error_report IS NULL THEN 0 ELSE jsonb_array_length(j.error_report) END AS report_rows,
           j.created_at, j.started_at, j.finished_at
      FROM import_job j
      JOIN user_account u ON u.id = j.user_id
      LEFT JOIN data_template t ON t.id = j.template_id
"""


# ---------------------------------------------------------------- файлы задач

def job_dir(job_id: int, create: bool = False) -> Path:
    path = Path(get_settings().data_dir) / "jobs" / str(int(job_id))
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def source_path(job_id: int, fmt: str) -> Path:
    return job_dir(job_id) / ("source." + fmt)


def result_path(job_id: int, fmt: str) -> Path:
    return job_dir(job_id) / ("result." + fmt)


def remove_files(job_id: int) -> None:
    shutil.rmtree(job_dir(job_id), ignore_errors=True)


# ---------------------------------------------------------------- представление

def _shape(row: Dict[str, Any], user: Any) -> Dict[str, Any]:
    options = row["options"] or {}
    result = options.get("result") or {}
    owner_or_admin = bool(user.is_admin or row["user_id"] == user.id)
    started, finished = row["started_at"], row["finished_at"]
    has_file = row["job_type"] == "export" and row["status"] == "done" and result_path(row["id"], row["file_format"]).is_file()
    return {
        "id": row["id"],
        "job_type": row["job_type"],
        "job_type_label": TYPE_LABELS.get(row["job_type"], row["job_type"]),
        "entity_type": row["entity_type"],
        "entity_title": df.ENTITY_TITLES.get(row["entity_type"], row["entity_type"]),
        "file_name": row["file_name"],
        "file_format": row["file_format"],
        "status": row["status"],
        "status_label": STATUS_LABELS.get(row["status"], row["status"]),
        "progress_percent": row["progress_percent"],
        "rows_total": row["rows_total"],
        "rows_ok": row["rows_ok"],
        "rows_failed": row["rows_failed"],
        "message": result.get("message"),
        "errors_total": result.get("errors_total", row["report_rows"]),
        "has_report": row["report_rows"] > 0,
        "has_file": has_file,
        "cancel_requested": bool(options.get("cancel_requested")),
        "can_cancel": row["status"] in ACTIVE and owner_or_admin,
        "template_id": row["template_id"],
        "template_name": row["template_name"],
        "user_id": row["user_id"],
        "user_login": row["user_login"],
        "options": {k: v for k, v in options.items() if k in PUBLIC_OPTIONS},
        "created_at": row["created_at"],
        "started_at": started,
        "finished_at": finished,
        "duration_seconds": round((finished - started).total_seconds(), 1) if started and finished else None,
    }


def row_of(conn: Connection, user: Any, job_id: int, lock: bool = False) -> Dict[str, Any]:
    """Задача, видимая пользователю: своя (администратору — любая). Чужая неотличима от несуществующей (404)."""
    w = q.Where("j.id = :id")
    w.params["id"] = job_id
    if not user.is_admin:
        w.add("j.user_id = %s" % w.param(user.id))
    row = q.one(conn, _SELECT + w.sql() + (" FOR UPDATE OF j" if lock else ""), w.params)
    if row is None:
        raise not_found("Задача")
    return row


def get_job(conn: Connection, user: Any, job_id: int) -> Dict[str, Any]:
    return _shape(row_of(conn, user, job_id), user)


def list_jobs(conn: Connection, user: Any, params: PageParams, job_type: Optional[str], status: Optional[str], entity_type: Optional[str],
              template_id: Optional[int], user_id: Optional[int]) -> Dict[str, Any]:
    """История задач (метод 93): свои, администратору — все (с фильтром по пользователю)."""
    w = q.Where()
    if user.is_admin:
        if user_id is not None:
            w.add("j.user_id = %s" % w.param(user_id))
    else:
        w.add("j.user_id = %s" % w.param(user.id))
    for column, value in (("j.job_type", job_type), ("j.status::text", status), ("j.entity_type", entity_type), ("j.template_id", template_id)):
        if value is not None:
            w.add("%s = %s" % (column, w.param(value)))
    order = order_by(params, SORTS, "j.created_at DESC, j.id DESC", "j.id DESC")
    total = q.scalar(conn, "SELECT count(*) FROM import_job j" + w.sql(), w.params)
    rows = q.rows(conn, "%s%s ORDER BY %s LIMIT %d OFFSET %d" % (_SELECT, w.sql(), order, params.page_size, params.offset), w.params)
    return page_of([_shape(r, user) for r in rows], total, params)


# ---------------------------------------------------------------- создание и ход выполнения

MAX_ACTIVE_PER_USER = 3          # задач «в очереди» и «выполняется» у одного пользователя


def create(conn: Connection, user_id: int, job_type: str, entity_type: str, file_name: Optional[str], file_format: str,
           template_id: Optional[int], options: Dict[str, Any], limit: bool = True) -> int:
    """Ставит задачу в очередь. Не больше MAX_ACTIVE_PER_USER незавершённых задач на пользователя: фоновых потоков два, и один
    пользователь не должен занять всю очередь. Запуски по расписанию (limit=False) этим пределом не ограничиваются."""
    if limit:
        active = q.scalar(conn, "SELECT count(*) FROM import_job WHERE user_id = :u AND status IN ('queued', 'running')", {"u": user_id})
        if active >= MAX_ACTIVE_PER_USER:
            raise conflict("У вас уже %d незавершённые задачи: дождитесь их окончания или отмените лишние" % active, "too_many_jobs")
    return q.scalar(conn, """
        INSERT INTO import_job (user_id, template_id, job_type, entity_type, file_name, file_format, options)
        VALUES (:u, :t, :jt, :et, :fn, :ff, CAST(:o AS jsonb)) RETURNING id""",
                    {"u": user_id, "t": template_id, "jt": job_type, "et": entity_type, "fn": (file_name or None) and file_name[:255],
                     "ff": file_format, "o": json.dumps(options, ensure_ascii=False)})


def claim(job_id: int) -> Optional[Dict[str, Any]]:
    """queued → running. Возвращает задачу, если её удалось взять; None — её уже отменили или взяли другим потоком."""
    def work(conn: Connection):
        taken = q.scalar(conn, """UPDATE import_job SET status = 'running', started_at = clock_timestamp()
                                   WHERE id = :id AND status = 'queued' RETURNING id""", {"id": job_id})
        if taken is None:
            return None
        return q.one(conn, "SELECT * FROM import_job WHERE id = :id", {"id": job_id})
    return run_tx(work, retries=1)


def progress(job_id: int, ok: int, failed: int, percent: int, total: Optional[int] = None) -> bool:
    """Прогресс отдельной короткой транзакцией (виден сразу, не зависит от основной). Возвращает True, если пользователь
    попросил отменить задачу."""
    def work(conn: Connection) -> bool:
        row = q.one(conn, """
            UPDATE import_job SET progress_percent = LEAST(GREATEST(:p, 0), 99),
                   rows_total = COALESCE(:t, rows_total), rows_ok = :ok, rows_failed = :f
             WHERE id = :id AND status = 'running'
         RETURNING COALESCE((options->>'cancel_requested')::boolean, false) AS cancel""",
                    {"id": job_id, "p": percent, "t": total, "ok": ok, "f": failed})
        return bool(row and row["cancel"])
    return run_tx(work, retries=1)


def finish_sql(conn: Connection, job_id: int, status: str, *, rows_total: int, rows_ok: int, rows_failed: int,
               report: Optional[List[Dict[str, Any]]], result: Dict[str, Any]) -> bool:
    """Конечное состояние задачи в переданной транзакции. Для успешного импорта это последний оператор транзакции с данными:
    так «готово» и сами данные появляются одновременно — задача не может остаться «выполняется» при уже записанных данных."""
    percent = 100 if status == "done" else None
    row = q.one(conn, """
        UPDATE import_job
           SET status = CAST(:s AS job_status), progress_percent = COALESCE(:p, progress_percent), rows_total = :t, rows_ok = :ok,
               rows_failed = :f, error_report = CAST(:r AS jsonb), options = options || CAST(:o AS jsonb),
               started_at = COALESCE(started_at, clock_timestamp()), finished_at = clock_timestamp()
         WHERE id = :id AND status IN ('queued', 'running') RETURNING id""",
                {"id": job_id, "s": status, "p": percent, "t": rows_total, "ok": rows_ok, "f": rows_failed,
                 "r": json.dumps(report[:REPORT_LIMIT], ensure_ascii=False) if report else None,
                 "o": json.dumps({"result": result}, ensure_ascii=False)})
    return row is not None


def finish(job_id: int, status: str, *, rows_total: int = 0, rows_ok: int = 0, rows_failed: int = 0,
           report: Optional[List[Dict[str, Any]]] = None, result: Optional[Dict[str, Any]] = None) -> bool:
    """Конечное состояние отдельной транзакцией (ошибка, откат, отмена)."""
    result = dict(result or {})
    result.setdefault("errors_total", len(report) if report else 0)
    return run_tx(lambda c: finish_sql(c, job_id, status, rows_total=rows_total, rows_ok=rows_ok, rows_failed=rows_failed,
                                       report=report, result=result), retries=1)


# ---------------------------------------------------------------- отмена (метод 95)

def cancel_job(conn: Connection, user: Any, job_id: int) -> Dict[str, Any]:
    """Задача в очереди отменяется сразу (queued → failed, ещё до начала работы). Выполняющейся ставится отметка: рабочий поток
    увидит её при следующем обновлении прогресса, откатит транзакцию и завершит задачу (импорт — rolled_back, экспорт — failed)."""
    row = row_of(conn, user, job_id, lock=True)
    if row["status"] == "queued":
        message = "Отменена пользователем до начала выполнения"
        q.execute(conn, """UPDATE import_job SET status = 'failed', finished_at = clock_timestamp(),
                                  options = options || CAST(:o AS jsonb) WHERE id = :id""",
                  {"id": job_id, "o": json.dumps({"result": {"message": message, "errors_total": 0}}, ensure_ascii=False)})
        remove_files(job_id)
    elif row["status"] == "running":
        q.execute(conn, "UPDATE import_job SET options = options || '{\"cancel_requested\": true}'::jsonb WHERE id = :id", {"id": job_id})
    else:
        raise conflict("Задача уже завершена (%s): отменять нечего" % STATUS_LABELS.get(row["status"], row["status"]), "job_finished")
    return _shape(row_of(conn, user, job_id), user)


# ---------------------------------------------------------------- отчёт об ошибках (метод 96)

def report_bytes(report: List[Dict[str, Any]], total: Optional[int] = None) -> bytes:
    """CSV отчёта: «Строка; Колонка; Поле; Значение; Причина», UTF-8 с BOM и «;» — так файл сразу правильно открывается в Excel.
    Если ошибок было больше, чем сохранено в отчёте (total), последняя строка говорит об этом."""
    from .tabular import guard_formula
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter=";", quotechar='"', lineterminator="\r\n")
    writer.writerow(REPORT_HEADER)
    for item in report:
        writer.writerow([item.get("row") if item.get("row") is not None else "", guard_formula(str(item.get("column") or "")),
                         item.get("field") or "", guard_formula(str(item.get("value") if item.get("value") is not None else "")),
                         item.get("message") or ""])
    if total is not None and total > len(report):
        writer.writerow(["", "", "", "", "Показаны первые %d ошибок из %d" % (len(report), total)])
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


def report_of(conn: Connection, user: Any, job_id: int) -> Tuple[List[Dict[str, Any]], int]:
    """Отчёт задачи и общее число ошибок (в отчёте их не больше REPORT_LIMIT)."""
    row = row_of(conn, user, job_id)
    report = q.scalar(conn, "SELECT error_report FROM import_job WHERE id = :id", {"id": job_id})
    if not report:
        raise not_found("Отчёт об ошибках")
    return report, ((row["options"] or {}).get("result") or {}).get("errors_total", len(report))


# ---------------------------------------------------------------- восстановление после перезапуска

def recover(resubmit) -> Dict[str, int]:
    """Вызывается при старте сервера. «Выполняется» — работа оборвалась вместе с процессом, транзакция откатена самой БД: импорт
    помечается откаченным, выгрузка — ошибочной. «В очереди» — файл на месте, задача ставится в очередь заново (resubmit)."""
    def work(conn: Connection) -> Dict[str, Any]:
        message = json.dumps({"result": {"message": "Сервер был перезапущен во время выполнения: изменения не сохранены, запустите задачу заново",
                                         "errors_total": 0}}, ensure_ascii=False)
        stopped = q.rows(conn, """
            UPDATE import_job SET status = CASE WHEN job_type = 'import' THEN 'rolled_back' ELSE 'failed' END::job_status,
                   finished_at = clock_timestamp(), options = options || CAST(:o AS jsonb)
             WHERE status = 'running' RETURNING id""", {"o": message})
        queued = q.rows(conn, "SELECT id, job_type FROM import_job WHERE status = 'queued' ORDER BY id")
        return {"stopped": [r["id"] for r in stopped], "queued": queued}
    state = run_tx(work, retries=1)
    for item in state["queued"]:
        resubmit(item["id"], item["job_type"])
    return {"stopped": len(state["stopped"]), "queued": len(state["queued"])}
