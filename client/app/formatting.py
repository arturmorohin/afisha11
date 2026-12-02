"""Форматирование без подстановки вымышленных значений."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def moment(value, zone=None):
    if not value:
        return 'Неизвестно'
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            return value + ' (часовой пояс неизвестен)'
        if zone:
            try:
                dt = dt.astimezone(ZoneInfo(zone))
            except (ZoneInfoNotFoundError, ValueError, TypeError):
                return 'Неизвестно (часовой пояс не найден или база часовых поясов недоступна)'
        return dt.strftime('%d.%m.%Y %H:%M UTC%z')
    except (TypeError, ValueError):
        return 'Неизвестно'


def price(low, high):
    try:
        lo = Decimal(str(low)) if low is not None else None
        hi = Decimal(str(high)) if high is not None else None
        if any(not x.is_finite() or x < 0 for x in (lo, hi) if x is not None):
            return 'Цена не указана'
        if lo is None:
            return f'До {hi:.2f} ₽' if hi is not None else 'Цена не указана'
        if hi is not None and hi < lo:
            return 'Цена не указана'
        if hi is not None and hi != lo:
            return f'{lo:.2f}–{hi:.2f} ₽'
        return f'{lo:.2f} ₽'
    except (InvalidOperation, ValueError):
        return 'Цена не указана'


def source_text(source, zone=None):
    if not source:
        return 'Источник: местное мероприятие'
    state = {True: 'возможно устарело', False: 'данные обновлены', None: 'состояние неизвестно'}
    return ('Источник: ' + str(source.get('name') or source.get('code') or 'неизвестен') + '\n'
            + 'Получено: ' + moment(source.get('fetched_at'), zone) + '\n'
            + 'Актуальность: ' + state.get(source.get('stale'), 'состояние неизвестно'))
