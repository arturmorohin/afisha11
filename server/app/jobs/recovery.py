"""Восстановление фоновых задач после перезапуска сервера.

Фоновые задачи живут в потоках процесса, поэтому при остановке сервера они обрываются, а их строки в БД остаются «выполняется».
При старте такие задачи закрываются (импорт — «откачен», выгрузка — «ошибка»: транзакцию и недописанный файл за нас убрали БД и
очистка), а задачи «в очереди» ставятся в очередь заново: файл у них уже сохранён.

Восстановление выполняет только экземпляр с включённым планировщиком (AFISHA_SCHEDULER=1) — тот, кто владеет фоновыми
задачами. Иначе второй процесс, запущенный рядом, «закрыл» бы задачи, которые первый выполняет прямо сейчас.
"""
import logging
from typing import Dict

from . import runner

log = logging.getLogger("afisha.jobs")


def resubmit(job_id: int, job_type: str) -> None:
    from ..services import exporter, importer

    runner.submit(importer.run_import_job if job_type == "import" else exporter.run_export_job, job_id)


def recover_jobs() -> Dict[str, int]:
    from ..services import jobs

    state = jobs.recover(resubmit)
    if state["stopped"] or state["queued"]:
        log.warning("Восстановление задач после перезапуска: прервано %d, поставлено в очередь заново %d", state["stopped"], state["queued"])
    return state
