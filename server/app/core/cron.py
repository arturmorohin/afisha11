"""Расписание в формате cron для шаблонов экспорта (ЭКС-06): пять полей «минута час день_месяца месяц день_недели».

Разбор выполняет CronTrigger из APScheduler, но с двумя поправками — без них расписание сработало бы не тогда, когда
ожидает человек, знающий обычный cron:

* нумерация дней недели. В обычном cron 0 и 7 — воскресенье, 1 — понедельник. В APScheduler 3.x 0 — понедельник
  (известная историческая ошибка библиотеки, в ней же описанная), поэтому «0 3 * * 1» без перевода сработало бы по
  вторникам. Поле дня недели здесь переводится в названия дней (mon, tue …), а названия понимают обе системы;
* «день месяца» и «день недели» одновременно. Обычный cron при двух ограниченных полях срабатывает, когда подходит ЛЮБОЕ из
  них, APScheduler — когда подходят ОБА. Чтобы не плодить разночтений, такое расписание отклоняется: укажите что-то одно.

Расписание считается по московскому времени (как и остальные даты проекта), чаще раза в пять минут запускать выгрузку
нельзя: планировщик проверяет шаблоны раз в минуту, а частые запуски забили бы список задач.
"""
import re
from datetime import datetime, timedelta
from typing import List, Optional
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger

ZONE = ZoneInfo("Europe/Moscow")        # расписание считается по московскому времени
MIN_GAP_SECONDS = 300
_FIELD_RE = re.compile(r"^[0-9A-Za-z*/,\-]+$")
_NAMES = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
EXAMPLE = "0 3 * * *"
FORMAT_MESSAGE = "Расписание — cron из пяти полей (минута час день месяц день_недели), например: %s — каждый день в 03:00" % EXAMPLE


class CronError(ValueError):
    """Расписание не разобрано; текст сообщения можно показывать пользователю."""


def _weekday_number(token: str) -> int:
    token = token.strip().lower()
    if token in _NAMES:
        return _NAMES.index(token)
    if token.isdigit() and 0 <= int(token) <= 7:
        return int(token)
    raise CronError("День недели — число от 0 до 7 (0 и 7 — воскресенье) или mon…sun, получено «%s»" % token)


def weekdays(field: str) -> str:
    """Поле «день недели» обычного cron → перечень названий для APScheduler: «1-5» → «mon,tue,wed,thu,fri»."""
    if field in ("*", "?"):
        return "*"
    chosen = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, _, raw_step = part.partition("/")
            if not raw_step.isdigit() or int(raw_step) < 1:
                raise CronError("Шаг в поле дня недели — целое число от 1")
            step = int(raw_step)
        if part == "*":
            low, high = 0, 6
        elif "-" in part:
            first, _, last = part.partition("-")
            low, high = _weekday_number(first), _weekday_number(last)
        else:
            low = _weekday_number(part)
            high = 6 if step > 1 else low
        if high < low:
            raise CronError("Диапазон дней недели задан в обратном порядке")
        chosen.update(value % 7 for value in range(low, high + 1, step))
    return ",".join(_NAMES[value] for value in sorted(chosen))


def parse(expression: str, tz: Optional[ZoneInfo] = None) -> CronTrigger:
    """Расписание → CronTrigger или CronError с понятным текстом."""
    tz = tz or ZONE
    if not isinstance(expression, str):
        raise CronError(FORMAT_MESSAGE)
    fields = expression.split()
    if len(fields) != 5 or not all(_FIELD_RE.match(f) for f in fields):
        raise CronError(FORMAT_MESSAGE)
    minute, hour, day, month, weekday = fields
    day_restricted = day not in ("*", "?")
    weekday_restricted = weekday not in ("*", "?")
    if day_restricted and weekday_restricted:
        raise CronError("Укажите либо день месяца, либо день недели: сочетание обоих понимают по-разному")
    try:
        return CronTrigger(minute=minute, hour=hour, day=("*" if day == "?" else day), month=month,
                           day_of_week=weekdays(weekday), timezone=tz)
    except CronError:
        raise
    except (ValueError, TypeError) as exc:
        raise CronError("Расписание не разобрано: %s" % _first_line(exc))


def _first_line(exc: Exception) -> str:
    return str(exc).splitlines()[0] if str(exc) else "недопустимое значение"


def fire_times(trigger: CronTrigger, after: datetime, count: int) -> List[datetime]:
    result: List[datetime] = []
    previous: Optional[datetime] = None
    moment = after
    while len(result) < count:
        moment = trigger.get_next_fire_time(previous, moment)
        if moment is None:
            break
        result.append(moment)
        previous = moment
        moment = moment + timedelta(seconds=1)
    return result


def last_fire(trigger: CronTrigger, after: datetime, until: datetime, max_days: int = 31) -> Optional[datetime]:
    """Последний запуск расписания в промежутке (after, until]; None — подходящего времени в нём не было.

    Нужен планировщику: если сервер простоял несколько запусков, пропущенное выполняется ОДИН раз (последний слот), а не по
    разу за каждый пропущенный. Глубже max_days суток назад не заглядываем: так проход по «каждые 5 минут» после долгого
    простоя остаётся быстрым, а еженедельные и ежемесячные расписания (до 31 суток) всё равно находят свой слот."""
    after, until = after.astimezone(trigger.timezone), until.astimezone(trigger.timezone)
    # Интервал открыт слева: не пропускаем слот, если изменение произошло
    # менее чем за секунду до него (точность datetime — микросекунда).
    start = max(after + timedelta(microseconds=1), until - timedelta(days=max_days))
    found: Optional[datetime] = None
    previous: Optional[datetime] = None
    moment = start
    for _ in range(max_days * 24 * 12 + 10):            # не больше, чем «каждые 5 минут» за окно: защита от бесконечного цикла
        moment = trigger.get_next_fire_time(previous, moment)
        if moment is None or moment > until:
            break
        found = moment
        previous = moment
        moment = moment + timedelta(seconds=1)
    return found


def validate(expression: str, tz: Optional[ZoneInfo] = None, now: Optional[datetime] = None) -> CronTrigger:
    """Полная проверка расписания: разбор, наличие будущих запусков, не чаще раза в пять минут."""
    tz = tz or ZONE
    trigger = parse(expression, tz)
    start = now or datetime.now(tz)
    times = fire_times(trigger, start, 24)
    if not times:
        raise CronError("По этому расписанию запусков не будет: проверьте месяц и число")
    gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
    if gaps and min(gaps) < MIN_GAP_SECONDS:
        raise CronError("Запускать выгрузку можно не чаще, чем раз в 5 минут")
    return trigger


def next_run(expression: str, tz: Optional[ZoneInfo] = None, after: Optional[datetime] = None) -> Optional[datetime]:
    """Ближайший запуск после момента `after` (по умолчанию — сейчас); None, если расписание не разбирается."""
    tz = tz or ZONE
    try:
        trigger = parse(expression, tz)
    except CronError:
        return None
    return trigger.get_next_fire_time(None, after.astimezone(tz) if after else datetime.now(tz))
