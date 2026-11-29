"""Внешние API: кеш, повторы, ограничение частоты, устаревший ответ, адаптеры погоды и геокодирования (ВНЕ-07…ВНЕ-09)."""
import json
import uuid
from datetime import date, timedelta

import pytest

from app.integrations import http, nominatim, open_meteo
from app.integrations.http import ExternalApiError, RateGate, TransportError, TransportResponse
from tests.conftest import db


class FakeTransport:
    """Транспорт без сети: отвечает по списку заготовок и запоминает вызовы."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, url, params, headers, timeout):
        self.calls.append({"url": url, "params": dict(params), "headers": dict(headers), "timeout": timeout})
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def ok(data, status=200):
    return TransportResponse(status, json.dumps(data).encode("utf-8"), {})


@pytest.fixture()
def net(client):
    """Подменяет транспорт и паузу; после теста возвращает боевые значения."""
    slept = []
    http.reset()
    holder = {}

    def install(*answers):
        holder["t"] = FakeTransport(*answers)
        http.configure(transport=holder["t"], sleep=slept.append)
        return holder["t"]

    install.slept = slept
    yield install
    http.reset()


def unique_path():
    return "/test/" + uuid.uuid4().hex


def log_rows(path_part):
    def work(c):
        return c.exec_driver_sql(
            "SELECT http_status, from_cache, attempt, error_message FROM api_request_log WHERE request_url LIKE %s ORDER BY id",
            ("%" + path_part + "%",)).fetchall()
    return db(work)


def test_success_is_cached_and_logged(net):
    t = net(ok({"count": 1}))
    path = unique_path()
    first = http.fetch_json("kudago", path, {"page": 1})
    assert first.data == {"count": 1} and not first.from_cache
    again = http.fetch_json("kudago", path, {"page": 1})
    assert again.from_cache and again.data == {"count": 1} and not again.stale
    assert len(t.calls) == 1
    rows = log_rows(path)
    assert [(r[0], r[1], r[2]) for r in rows] == [(200, False, 1), (200, True, 1)]
    assert t.calls[0]["headers"]["User-Agent"].startswith("Afisha11/")
    assert t.calls[0]["url"].endswith(path)

    def cache(c):
        return c.exec_driver_sql("SELECT hit_count, status, size_bytes FROM api_cache WHERE request_url LIKE %s", ("%" + path + "%",)).fetchone()
    hit, status, size = db(cache)
    assert (hit, status) == (1, "ok") and size > 0


def test_different_params_use_different_cache_entries(net):
    t = net(ok({"a": 1}), ok({"a": 2}))
    path = unique_path()
    assert http.fetch_json("kudago", path, {"page": 1}).data == {"a": 1}
    assert http.fetch_json("kudago", path, {"page": 2}).data == {"a": 2}
    assert len(t.calls) == 2


def test_use_cache_false_refreshes(net):
    t = net(ok({"v": 1}), ok({"v": 2}))
    path = unique_path()
    http.fetch_json("kudago", path)
    fresh = http.fetch_json("kudago", path, use_cache=False)
    assert fresh.data == {"v": 2} and not fresh.from_cache
    assert http.fetch_json("kudago", path).data == {"v": 2}


def test_retry_on_server_error_then_success(net):
    t = net(TransportResponse(503, b"", {}), TransportError("таймаут 10 с"), ok({"fine": True}))
    path = unique_path()
    result = http.fetch_json("kudago", path)
    assert result.data == {"fine": True}
    assert len(t.calls) == 3
    attempts = [(r[0], r[2], bool(r[3])) for r in log_rows(path)]
    assert attempts == [(503, 1, True), (None, 2, True), (200, 3, False)]
    # паузы между повторами растут: 500 мс, затем 1 с (retry_delay_ms источника KudaGo); остальные значения — ожидание лимита частоты
    pauses = [s for s in net.slept if s in (0.5, 1.0)]
    assert pauses == [0.5, 1.0]


def test_client_error_is_not_retried(net):
    t = net(TransportResponse(404, b"{}", {}))
    with pytest.raises(ExternalApiError) as exc:
        http.fetch_json("kudago", unique_path())
    assert exc.value.status == 502 and exc.value.upstream_status == 404
    assert len(t.calls) == 1


def test_invalid_json_is_bad_gateway(net):
    net(TransportResponse(200, "это не JSON".encode("utf-8"), {}))
    with pytest.raises(ExternalApiError) as exc:
        http.fetch_json("kudago", unique_path())
    assert exc.value.status == 502 and exc.value.code == "external_bad_response"


def test_unavailable_source_gives_503_after_all_retries(net):
    t = net(TransportError("нет соединения"))
    with pytest.raises(ExternalApiError) as exc:
        http.fetch_json("open_meteo", unique_path())
    assert exc.value.status == 503 and exc.value.code == "external_unavailable"
    assert len(t.calls) == 4  # первая попытка и 3 повтора по настройке источника


def test_stale_answer_when_source_is_down(net):
    path = unique_path()
    net(ok({"old": True}))
    http.fetch_json("kudago", path, ttl_sec=1)
    # состарить запись кеша
    db(lambda c: c.exec_driver_sql(
        "UPDATE api_cache SET fetched_at = now() - interval '2 hours', expires_at = now() - interval '1 hour' WHERE request_url LIKE %s",
        ("%" + path + "%",)))
    net(TransportError("нет соединения"))
    result = http.fetch_json("kudago", path)
    assert result.stale and result.from_cache and result.data == {"old": True}
    with pytest.raises(ExternalApiError):
        http.fetch_json("kudago", path, allow_stale=False)


def test_disabled_source(net, client):
    db(lambda c: c.exec_driver_sql("UPDATE api_source SET is_enabled = false WHERE code = 'kudago'"))
    http.invalidate_sources()
    try:
        net(ok({}))
        with pytest.raises(Exception) as exc:
            http.fetch_json("kudago", unique_path())
        assert getattr(exc.value, "code", "") == "source_disabled"
    finally:
        db(lambda c: c.exec_driver_sql("UPDATE api_source SET is_enabled = true WHERE code = 'kudago'"))
        http.invalidate_sources()


def test_rate_gate_spaces_requests():
    now = [100.0]
    slept = []
    http.configure(sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    try:
        gate = RateGate(clock=lambda: now[0])
        assert gate.wait("x", 1.0) == 0.0          # первый запрос проходит сразу
        assert gate.wait("x", 1.0) == pytest.approx(1.0)  # второй ждёт секунду
        assert gate.wait("x", 1.0) == pytest.approx(1.0)
        assert gate.wait("y", 1.0) == 0.0          # другой источник не задерживается
        assert slept == [pytest.approx(1.0), pytest.approx(1.0)]
    finally:
        http.reset()


def test_cache_key_ignores_param_order_and_none():
    a = http.cache_key("https://x/y", {"a": 1, "b": 2, "c": None})
    b = http.cache_key("https://x/y", {"b": 2, "a": 1})
    assert a == b and len(a) == 64
    assert a != http.cache_key("https://x/y", {"a": 1, "b": 3})


# ---------------------------------------------------------------- Open-Meteo

def forecast_body(start, days=16):
    times = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    return {"daily": {"time": times, "weather_code": [61] * days, "temperature_2m_max": [3.5] * days,
                      "temperature_2m_min": [-1.0] * days, "precipitation_probability_max": [40] * days}}


def test_weather_for_date_in_horizon(net):
    today = date(2026, 11, 13)
    t = net(ok(forecast_body(today)))
    lat = 55.0 + uuid.uuid4().int % 1000 / 1000.0  # своя точка, чтобы не попасть в чужой кеш
    day = open_meteo.forecast(lat, 37.62, today + timedelta(days=3), today=today)
    assert day["available"] and day["date"] == "2026-11-16"
    assert day["temperature_max"] == 3.5 and day["description"] == "Слабый дождь" and day["precipitation_probability"] == 40
    assert t.calls[0]["params"]["forecast_days"] == 16 and t.calls[0]["params"]["timezone"] == "Europe/Moscow"
    other = open_meteo.forecast(lat, 37.62, today + timedelta(days=5), today=today)
    assert other["available"] and other["from_cache"] and len(t.calls) == 1  # один запрос обслужил обе даты


def test_weather_beyond_horizon_and_past_do_not_call_api(net):
    t = net(ok({}))
    today = date(2026, 11, 13)
    far = open_meteo.forecast(55.7, 37.6, today + timedelta(days=40), today=today)
    assert far["available"] is False and far["reason"] == "beyond_horizon"
    past = open_meteo.forecast(55.7, 37.6, today - timedelta(days=10), today=today)
    assert past["available"] is False and past["reason"] == "past"
    assert t.calls == []


def test_weather_codes_have_text():
    assert open_meteo.describe(0) == "Ясно" and open_meteo.describe(95) == "Гроза"
    assert "123" in open_meteo.describe(123)
    assert open_meteo.describe(None) is None


# ---------------------------------------------------------------- Nominatim

def test_nominatim_search_and_cache(net):
    t = net(ok([{"lat": "55.7558", "lon": "37.6173", "display_name": "Москва, Россия", "type": "city", "importance": 0.9,
                 "osm_type": "relation", "osm_id": 1}]))
    street = "Тестовая улица %s" % uuid.uuid4().hex[:8]
    found = nominatim.search("  " + street.upper() + "  ,  Москва ")
    assert found[0]["latitude"] == 55.7558 and found[0]["attribution"].startswith("©")
    again = nominatim.search_meta(street.lower() + ", москва")
    assert again["from_cache"] and again["items"][0]["display_name"] and len(t.calls) == 1  # другой регистр и пробелы — тот же кеш
    assert "format" in t.calls[0]["params"] and t.calls[0]["params"]["limit"] == 1
    assert nominatim.search("   ") == []


def test_nominatim_skips_broken_items(net):
    net(ok([{"lat": "abc", "lon": "1"}, {"lat": "95", "lon": "10"}, {"lat": "10", "lon": "20", "display_name": "ok"}]))
    found = nominatim.search("Адрес %s" % uuid.uuid4().hex[:8], limit=5)
    assert [f["display_name"] for f in found] == ["ok"]
