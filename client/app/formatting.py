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
    if not isinstance(source, dict) or not source:
        return 'Источник: не указан'
    state = {True: 'возможно устарело', False: 'данные обновлены', None: 'состояние неизвестно'}
    return ('Источник: ' + str(source.get('name') or source.get('code') or 'неизвестен') + '\n'
            + 'Получено: ' + moment(source.get('fetched_at'), zone) + '\n'
            + 'Актуальность: ' + state.get(source.get('stale'), 'состояние неизвестно'))



def event_detail(data, zone=None, *, _sections=False):
    """Только факты ответа: отсутствующие значения не подменяются вымышленными."""
    venue = data.get('venue') if isinstance(data.get('venue'), dict) else {}
    organizer = data.get('organizer') if isinstance(data.get('organizer'), dict) else {}
    interests = data.get('interests') if isinstance(data.get('interests'), list) else []
    names = [str(item['name']) for item in interests if isinstance(item, dict) and item.get('name')]
    age = data.get('age_limit')
    rating = data.get('rating_avg')
    available = data.get('tickets_available')
    status = data.get('status')
    status_text = {'published': 'Опубликовано', 'cancelled': 'Мероприятие отменено',
                   'finished': 'Мероприятие завершено', 'draft': 'Черновик'}.get(status, str(status or 'не указан'))
    can_buy = data.get('can_buy')
    lines = [moment(data.get('start_at'), zone) + ' — ' + moment(data.get('end_at'), zone),
             (data.get('city_name') or 'Город не указан') + ' · ' + (venue.get('name') or data.get('venue_name') or 'Площадка не указана'),
             venue.get('address') or data.get('venue_address') or 'Адрес не указан',
             price(data.get('price_min'), data.get('price_max')),
             'Возраст: ' + (str(age) + '+' if age is not None else 'не указан'),
             'Категория: ' + str(data.get('category_name') or 'не указана'),
             'Организатор: ' + str(organizer.get('name') or organizer.get('full_name') or 'не указан'),
             'Интересы: ' + (', '.join(names) or 'не указаны'),
             'Рейтинг: ' + (str(rating) if rating is not None else 'нет оценок'),
             'Доступно билетов: ' + (str(available) if available is not None else 'неизвестно'),
             'Статус: ' + status_text,
             'Покупка: ' + ('возможна' if can_buy is True else 'недоступна' if can_buy is False else 'неизвестно'),
             data.get('description') or 'Описание не указано', source_text(data.get('source'), zone)]
    fields = [lines[0], lines[1] + '\n' + str(lines[2]), lines[3]]
    fields.extend(str(line).split(': ', 1)[-1] for line in lines[4:-2])
    if _sections == 'fields':
        return fields
    if _sections:
        return ('\n'.join(str(x) for x in lines[:-2]), str(lines[-2]), str(lines[-1]))
    return '\n\n'.join(str(x) for x in lines)


def event_detail_sections(data, zone=None):
    return event_detail(data, zone, _sections=True)


def event_detail_fields(data, zone=None):
    """Значения строк F07 в том же порядке, что и event_detail_sections."""
    return event_detail(data, zone, _sections='fields')


def ticket_rows(data):
    """Строки F07, без додумывания статусов или остатка."""
    if not isinstance(data, dict) or not isinstance(data.get('items'), list):
        return None
    rows = []
    for item in data['items']:
        if not isinstance(item, dict):
            continue
        quantity = item.get('quantity_available')
        rows.append((str(item.get('name') or 'Тип не указан'), price(item.get('price'), None),
                     str(quantity if quantity is not None else 'неизвестно'),
                     {'on_sale': 'В продаже', 'not_started': 'Продажа не началась', 'ended': 'Продажа завершена',
                      'sold_out': 'Распродано'}.get(item.get('sale_status'), 'статус неизвестен')))
    return rows


def ticket_details(data):
    rows = ticket_rows(data)
    if rows is None:
        return 'Сведения о билетах недоступны.'
    if not rows:
        return ('Информация о типах билетов отсутствует.' if not data['items']
                else 'Сведения о билетах недоступны.')
    return '\n'.join('{} · {} · Осталось: {} · {}'.format(*values) for values in rows)



def ticket_stock(data):
    """Остаток с учётом резерва, а не число продаж."""
    if not isinstance(data, dict) or not isinstance(data.get('items'), list) or not data['items']:
        return None
    total = available = 0
    for item in data['items']:
        if not isinstance(item, dict): return None
        t, a = item.get('quantity_total'), item.get('quantity_available')
        if type(t) is not int or type(a) is not int or not 0 <= a <= t:
            return None
        total += t; available += a
    return available, total

def review_details(data, zone=None):
    if not isinstance(data, dict) or not isinstance(data.get('items'), list):
        return 'Отзывы недоступны.'
    if not data['items']:
        return 'Пока нет опубликованных отзывов.'
    lines = []
    for item in data['items']:
        if not isinstance(item, dict):
            continue
        rating = item.get('rating')
        lines.append('{} · {}\n{}'.format(
            (str(rating) + '/5') if rating is not None else 'Оценка не указана',
            str(item.get('author') or 'Автор не указан') + ' · ' + moment(item.get('created_at'), zone), item.get('content') or item.get('comment') or item.get('text') or 'Без текста'))
    return '\n\n'.join(lines) if lines else 'Отзывы недоступны.'




def reviews_summary(value):
    if not isinstance(value, dict):
        return 'Сводка оценок недоступна.'
    average = value.get('rating_avg')
    count = value.get('rating_count')
    dist = value.get('distribution')
    lines = ['Средняя оценка: ' + (str(average) + '/5' if average is not None else 'нет оценок'),
             'Всего оценок: ' + (str(count) if count is not None else 'неизвестно')]
    if isinstance(dist, dict):
        lines.extend(f"{stars} ★: {dist.get(str(stars), 'неизвестно')}" for stars in range(5, 0, -1))
    return '\n'.join(lines)


def weather_details(data, zone=None):
    if not isinstance(data, dict):
        return 'Прогноз недоступен.'
    if not data.get('available'):
        return str(data.get('message') or 'Прогноз на эту дату недоступен.')
    def temperature(value):
        return f'{value} °C' if value is not None else 'неизвестно'
    chance = data.get('precipitation_probability')
    lines = [str(data.get('description') or 'Погодные условия не указаны'),
             'Температура: ' + temperature(data.get('temperature_min')) + ' — ' + temperature(data.get('temperature_max')),
             'Вероятность осадков: ' + (str(chance) + '%' if chance is not None else 'неизвестна'),
             source_text({'name': data.get('source') or 'неизвестен',
                          'fetched_at': data.get('fetched_at'), 'stale': data.get('stale')}, zone)]
    return '\n'.join(lines)



def pagination_text(page, pages):
    if pages <= 0:
        return 'Нет страниц'
    return f'Страница {page} из {pages}'
