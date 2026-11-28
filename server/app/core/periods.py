"""Границы периода в фильтрах административных списков (журнал запросов источника, журнал аудита, журналы приложения).

Клиент передаёт `date_from` и `date_to` либо датой «ГГГГ-ММ-ДД», либо моментом ISO 8601. Правила одинаковы для всех таких списков:

* дата без времени — это целые сутки по UTC: `date_from=2026-11-20` начинается в 00:00:00, `date_to=2026-11-20` включает весь день;
* момент без часового пояса понимается как UTC (в базе время хранится с поясом, а сервер работает в UTC, чтобы не зависеть от
  настроек компьютера, на котором он запущен);
* верхняя граница возвращается «исключающей» (`created_at < граница`): сутки 20-го заканчиваются в 00:00:00 21-го и не теряют
  последнюю секунду, как это было бы при границе 23:59:59.
"""
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional, Tuple

from .errors import unprocessable

_MESSAGE = "Ожидается дата ГГГГ-ММ-ДД или момент в формате ISO 8601"


def parse_bound(value: Optional[str], name: str, *, upper: bool = False) -> Optional[datetime]:
    """Одна граница периода; `upper=True` — верхняя (исключающая). Пустое значение — границы нет."""
    if value is None or not value.strip():
        return None
    text = value.strip()
    try:
        if len(text) == 10:
            day = date.fromisoformat(text)
            return datetime.combine(day + timedelta(days=1) if upper else day, time.min, tzinfo=timezone.utc)
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise unprocessable(_MESSAGE, name) from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment + timedelta(microseconds=1) if upper else moment


def parse_period(date_from: Optional[str], date_to: Optional[str]) -> Tuple[Optional[datetime], Optional[datetime]]:
    """Обе границы сразу; начало позже конца — 422 с указанием поля `date_from`."""
    start = parse_bound(date_from, "date_from")
    end = parse_bound(date_to, "date_to", upper=True)
    if start is not None and end is not None and start >= end:
        raise unprocessable("Начало периода позже его конца", "date_from")
    return start, end
