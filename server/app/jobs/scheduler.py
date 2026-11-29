"""Планировщик служебных заданий (APScheduler): раз в минуту — обслуживание БД, сброс счётчика просмотров,
проверка автосинхронизации источников, автообновление их кеша и экспорт по расписанию (АДМ-10, ИНТ-05)."""
import logging
from typing import Any, Dict, List

from apscheduler.schedulers.background import BackgroundScheduler

from ..core.config import Settings

log = logging.getLogger("afisha.scheduler")


class JobScheduler:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._sched = BackgroundScheduler(timezone="UTC", job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 30})

    @property
    def running(self) -> bool:
        return bool(self._sched.running)

    def start(self) -> None:
        from . import maintenance

        self._sched.add_job(maintenance.tick_maintenance, "interval", seconds=60, id="maintenance", name="Служебный проход")
        self._sched.add_job(maintenance.flush_views, "interval", seconds=30, id="views", name="Сброс счётчика просмотров")
        self._sched.add_job(maintenance.tick_sync, "interval", seconds=60, id="auto_sync", name="Автосинхронизация источников")
        self._sched.add_job(maintenance.tick_cache_refresh, "interval", seconds=60, id="cache_refresh", name="Автообновление кеша API")
        self._sched.add_job(maintenance.tick_exports, "interval", seconds=60, id="scheduled_exports", name="Экспорт по расписанию")
        self._sched.start()
        log.info("Планировщик запущен: служебный проход, просмотры, автосинхронизация, автообновление кеша, экспорт по расписанию")

    def jobs(self) -> List[Dict[str, Any]]:
        """Зарегистрированные задания с расписанием (для панели состояния сервисов и тестов): номер, название, период, ближайший запуск.
        Ближайший запуск известен только у запущенного планировщика."""
        result = []
        for job in self._sched.get_jobs():
            interval = getattr(job.trigger, "interval", None)
            result.append({"id": job.id, "name": job.name, "every_sec": int(interval.total_seconds()) if interval else None,
                           "next_run_at": getattr(job, "next_run_time", None)})
        return result

    def stop(self) -> None:
        if self._sched.running:
            try:
                from . import maintenance

                maintenance.flush_views()
            except Exception:  # noqa: BLE001
                log.exception("Не удалось сохранить счётчик просмотров при остановке")
            self._sched.shutdown(wait=False)
            log.info("Планировщик остановлен")
