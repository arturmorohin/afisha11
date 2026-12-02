"""Продуктивное форматирование IANA-зон, а не фиксированное смещение."""
import pytest
from client.app.formatting import moment


@pytest.mark.parametrize(('value', 'zone', 'expected'), [
    ('2026-10-01T12:00:00+00:00', 'Europe/Moscow', '01.10.2026 15:00 UTC+0300'),
    ('2026-10-01T12:00:00+00:00', 'UTC', '01.10.2026 12:00 UTC+0000'),
    ('2026-01-15T12:00:00+00:00', 'Europe/Berlin', '15.01.2026 13:00 UTC+0100'),
    ('2026-07-15T12:00:00+00:00', 'Europe/Berlin', '15.07.2026 14:00 UTC+0200'),
    ('2026-12-31T23:30:00+00:00', 'Europe/Moscow', '01.01.2027 02:30 UTC+0300'),
])
def test_real_zone_conversion(value, zone, expected):
    assert moment(value, zone) == expected


def test_unknown_zone_never_silently_falls_back():
    result = moment('2026-10-01T12:00:00+00:00', 'Unknown/Nowhere')
    assert 'часов' in result and 'UTC+0000' not in result


def test_unavailable_timezone_database_is_explicit(monkeypatch):
    from zoneinfo import ZoneInfoNotFoundError
    def unavailable(_):
        raise ZoneInfoNotFoundError('missing zone data')
    monkeypatch.setattr('client.app.formatting.ZoneInfo', unavailable)
    result = moment('2026-10-01T12:00:00+00:00', 'Europe/Moscow')
    assert 'база часовых поясов недоступна' in result and 'UTC+0000' not in result


def test_bad_zone_key_is_explicit():
    assert 'часовой пояс не найден' in moment('2026-10-01T12:00:00+00:00', '../Invalid')


def test_review_summary_and_author_are_facts_only():
    from client.app.formatting import reviews_summary, review_details, ticket_details
    assert '5 ★: 3' in reviews_summary({'rating_avg': 4.5, 'rating_count': 4, 'distribution': {'5': 3}})
    assert '4 ★: неизвестно' in reviews_summary({'distribution': {}})
    assert 'Автор' in review_details({'items': [{'rating': 5, 'author': 'Автор', 'content': 'Хорошо'}]})
    assert 'Распродано' in ticket_details({'items': [{'sale_status': 'sold_out'}]})


def test_event_status_does_not_infer_purchase_or_missing_state():
    from client.app.formatting import event_detail
    assert 'Мероприятие отменено' in event_detail({'status': 'cancelled', 'can_buy': False})
    assert 'Покупка: недоступна' in event_detail({'can_buy': False})
    assert 'Покупка: неизвестно' in event_detail({})


def test_stock_does_not_confuse_reservations_with_sold_tickets():
    from client.app.formatting import ticket_stock
    assert ticket_stock({'items': [{'quantity_total': 10, 'quantity_available': 4}, {'quantity_total': 2, 'quantity_available': 0}]}) == (4, 12)
    assert ticket_stock({'items': []}) is None
    assert ticket_stock({'items': [{'quantity_total': 10, 'quantity_available': 11}]}) is None
    assert ticket_stock({'items': [{'quantity_total': True, 'quantity_available': 1}]}) is None


def test_detail_sections_preserve_source_and_multiline_description():
    from client.app.formatting import event_detail, event_detail_sections
    data = {'title': 'Название', 'description': 'Первый абзац.\n\nВторой абзац.',
            'source': {'name': 'Источник', 'fetched_at': None, 'stale': True}}
    info, description, source = event_detail_sections(data)
    assert 'Возраст:' in info and 'Первый абзац' not in info
    assert description == 'Первый абзац.\n\nВторой абзац.'
    assert 'возможно устарело' in source and 'Первый абзац' not in source
    assert description in event_detail(data) and source in event_detail(data)
