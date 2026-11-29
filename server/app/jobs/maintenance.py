"""Задания планировщика: тонкие обёртки над службами (вся логика и тесты — в app/services).

Задание не должно ронять планировщик: любая ошибка записывается в журнал приложения, а следующий запуск пройдёт по расписанию.
"""
import logging

from ..services import api_cache, autoexport, catalog, external_sync, maintenance, sync_queue
from ..db.session import run_tx

log = logging.getLogger("afisha.maintenance")


def flush_views() -> int:
    """Счётчик просмотров накапливается в памяти и раз в 30 секунд одной транзакцией переносится в БД (не нагружать БД
    записью на каждый просмотр карточки)."""
    try:
        return run_tx(lambda c: catalog.flush_views(c))
    except Exception:  # noqa: BLE001
        log.exception("Не удалось сохранить счётчик просмотров")
        return 0


def tick_maintenance() -> None:
    """Служебный проход раз в минуту (АДМ-10)."""
    try:
        maintenance.run_guarded()
    except maintenance.MaintenanceBusy:
        log.info("Служебный проход пропущен: предыдущий ещё выполняется")
    except Exception:  # noqa: BLE001
        log.exception("Служебный проход завершился ошибкой")


def tick_exports() -> None:
    """Экспорт по расписанию шаблонов (ЭКС-06, ПТ-24)."""
    try:
        autoexport.run_due()
    except Exception:  # noqa: BLE001
        log.exception("Проход автоэкспорта завершился ошибкой")


def tick_sync() -> None:
    """Автозагрузка внешних источников (ВНЕ-07): запускает загрузку у источников с включённой автосинхронизацией, у которых
    прошёл интервал sync_interval_min. Сама загрузка идёт в фоновом потоке, проход только запускает её."""
    try:
        external_sync.auto_tick()
    except Exception:  # noqa: BLE001
        log.exception("Проход автозагрузки завершился ошибкой")
    try:
        sync_queue.process_pending()
    except Exception:  # noqa: BLE001 - очередь не должна зависеть от внешней загрузки
        log.exception("Повтор операций синхронизации завершился ошибкой")


def tick_cache_refresh() -> None:
    """Автообновление кеша источников без загрузчика (АДМ-05, ВНЕ-06): у источников с включённой автосинхронизацией, у которых прошёл
    sync_interval_min, обновляются устаревшие записи, которыми пользовались. Загрузку мероприятий KudaGo запускает tick_sync."""
    try:
        api_cache.auto_refresh_tick()
    except Exception:  # noqa: BLE001
        log.exception("Проход автообновления кеша завершился ошибкой")
