"""Данные F07, проецированные из ответа API без мок-операций."""
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from .catalog_adapter import CatalogData


class DetailData(CatalogData):
    def __init__(self, controller, data):
        super().__init__(controller)
        venue = data.get('venue') if isinstance(data.get('venue'), dict) else {}
        original = dict(data)
        original['venue_id'] = venue.get('id', data.get('venue_id'))
        original['venue_name'] = venue.get('name') or data.get('venue_name')
        e = self.event(original)
        self.zone = next((x.get('timezone') for x in controller.dictionaries.get('cities', [])
                          if x.get('id') == data.get('city_id')), None)
        e['ends_at'] = self.parse_date(data.get('end_at'))
        e['age'] = data.get('age_limit')
        e['description'] = data.get('description') or 'Описание не указано'
        e['organizer_id'] = 1
        e['interests'] = [i.get('id') for i in data.get('interests', []) if isinstance(i, dict) and i.get('id') is not None]
        self.interest_names = {i.get('id'): str(i.get('name') or 'Не указан') for i in data.get('interests', []) if isinstance(i, dict)}
        summary = data.get('reviews') if isinstance(data.get('reviews'), dict) else {}
        e['reviews_n'] = summary.get('rating_count') if type(summary.get('rating_count')) is int else 0
        source = data.get('source') if isinstance(data.get('source'), dict) else {}
        e['source'] = str(source.get('name') or '')
        e['source_url'] = str(source.get('url') or '')
        e['source_updated'] = self.parse_date(source.get('fetched_at'))
        e['deleted_at'] = None
        self.venues[e['venue_id']].update({'address': str(venue.get('address') or 'Адрес не указан'),
                                           'lat': venue.get('latitude'), 'lon': venue.get('longitude')})
        self.organization = str((data.get('organizer') or {}).get('name') or 'Не указан')
        self.summary = summary
        self.reviews = []
        self.review_state = 'Загрузка отзывов…'
        self.review_page = 1
        self.review_pages = 0
        self.detail = e

    def parse_date(self, value):
        if not value: return None
        try:
            d = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
            if not d.tzinfo: return None
            return d.astimezone(ZoneInfo(self.zone)) if self.zone else d
        except (ValueError, TypeError, ZoneInfoNotFoundError): return None

    def organizer(self, _): return self.organization
    def interest(self, i): return self.interest_names.get(i, 'Не указан')
    def is_fav(self, uid, eid): return bool(self.detail['_api'].get('is_favorite'))
    def can_review(self, uid, eid): return False, 'Отзывы будут доступны в следующем блоке'
    def capacity_total(self, e): return 0  # до ответа о типах нет рассчитанного общего остатка
    def rating_hist(self, eid):
        dist = self.summary.get('distribution')
        if not isinstance(dist, dict) or any(type(dist.get(str(i))) is not int for i in range(1, 6)):
            return None
        return {i: dist[str(i)] for i in range(1, 6)}
    def user_review(self, uid, eid): return None
    def event_reviews(self, eid):
        rows = []
        for i, r in enumerate(self.reviews):
            if not isinstance(r, dict): continue
            rows.append({'user_id': i, 'rating': r.get('rating') or 0,
                         'created_at': self.parse_date(r.get('created_at')),
                         'text': str(r.get('content') or r.get('text') or 'Без текста')})
        return rows
    def user_name(self, uid):
        return str(self.reviews[uid].get('author') or 'Автор не указан')

    def detail_date(self, e):
        from ux.prototype.app import fmt
        start, end = e.get('starts_at'), e.get('ends_at')
        if not start: return 'Дата неизвестна'
        result = self.event_date(e)
        if end:
            result += ' — ' + fmt.t(end)
            if not e['_zone_valid'] or end.utcoffset() != start.utcoffset():
                result += ' UTC' + end.strftime('%z')
        return result
