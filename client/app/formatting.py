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
        if low is None:
            return 'Цена не указана'
        lo = Decimal(str(low))
        if high is not None and Decimal(str(high)) != lo:
            return f'{lo:.2f}–{Decimal(str(high)):.2f} ₽'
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
