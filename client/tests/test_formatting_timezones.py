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
