"""Проекция ответов каталога на данные исходных виджетов UX.

Только уже полученный ответ API; сеть и записи здесь не выполняются.
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from ux.prototype.app import fmt


def money(value):
    try:
        n = Decimal(str(value))
        if not n.is_finite() or n < 0: return 'Цена не указана'
        whole, _, cents = f'{n:.2f}'.partition('.')
        whole = f'{int(whole):,}'.replace(',', '\u00a0')
        return whole + (',' + cents if cents != '00' else '') + '\u00a0₽'
    except (InvalidOperation, ValueError, TypeError):
        return 'Цена не указана'


class CatalogData:
    def __init__(self, controller):
        self.controller = controller
        self.settings = {'page_size': 12}
        self.categories, self.venues, self.cities = {}, {}, {}

    def event(self, value):
        zone = next((c.get('timezone') for c in self.controller.dictionaries.get('cities', [])
                     if c.get('id') == value.get('city_id')), None)
        dt = None; zone_valid = False
        try:
            dt = datetime.fromisoformat(str(value.get('start_at')).replace('Z', '+00:00'))
            if dt.tzinfo is None: dt = None
            elif zone:
                dt = dt.astimezone(ZoneInfo(zone)); zone_valid = True
        except (ValueError, TypeError, ZoneInfoNotFoundError):
            dt = None
        cid, vid, city = value.get('category_id'), value.get('venue_id'), value.get('city_id')
        self.categories[cid] = str(value.get('category_name') or 'Категория не указана')
        self.cities[city] = str(value.get('city_name') or 'Город не указан')
        self.venues[vid] = {'id': vid, 'name': str(value.get('venue_name') or 'Площадка не указана'), 'city_id': city}
        return {'_api': value, '_zone_valid': zone_valid, 'id': value['id'],
                'title': str(value.get('title') or 'Без названия'), 'category_id': cid,
                'venue_id': vid, 'starts_at': dt, 'rating': float(value.get('rating_avg') or 0),
                'status': value.get('status'), 'types': []}

    def category(self, value): return self.categories.get(value, 'Категория не указана')
    def venue(self, value): return self.venues.get(value, {'id': value, 'name': 'Площадка не указана', 'city_id': None})
    def city(self, value): return self.cities.get(value, 'Город не указан')
    def interest(self, value):
        return next((x.get('name', '') for x in self.controller.dictionaries.get('interests', []) if x.get('id') == value), '')
    def stock(self, e):
        value = e['_api'].get('tickets_available')
        return value if type(value) is int and value >= 0 else None
    def min_price(self, e):
        try: return Decimal(str(e['_api']['price_min'])) if e['_api'].get('price_min') is not None else None
        except InvalidOperation: return None
    def format_price(self, value): return money(value)
    def price_text(self, e):
        low, high = e['_api'].get('price_min'), e['_api'].get('price_max')
        if low is None: return 'Цена не указана'
        try: prefix = 'от ' if high is not None and Decimal(str(high)) > Decimal(str(low)) else ''
        except InvalidOperation: prefix = ''
        return prefix + money(low)
    def event_date(self, e):
        dt = e['starts_at']
        if dt is None: return 'Дата неизвестна'
        return fmt.long(dt) + ('' if e['_zone_valid'] else ' UTC' + dt.strftime('%z'))
    def availability(self, e):
        status = e.get('status')
        if status == 'cancelled': return 'Отменено', 'error'
        if status == 'draft': return 'Черновик', 'neutral'
        if status == 'finished': return 'Завершено', 'info'
        left = self.stock(e)
        if left is None: return 'Остаток неизвестен', 'neutral'
        if left == 0: return 'Распродано', 'error'
        if left <= 20: return f'Осталось {left}', 'warning'
        return 'В продаже', 'success'
