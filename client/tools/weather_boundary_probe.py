"""Offline experiment with actual Open-Meteo adapter and a fake 16-day upstream.

No HTTP, database or server configuration; demonstrates control-flow boundaries,
not the live provider's behavior. Run from the repository root.
"""
import importlib.util
import sys
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


class Result:
    def __init__(self, data):
        self.data = data
        self.fetched_at = datetime.now(timezone.utc)
        self.from_cache = self.stale = False


def main():
    today = date(2026, 11, 28)
    calls = []
    package = types.ModuleType('_weather_probe')
    package.__path__ = []
    http = types.ModuleType('_weather_probe.http')
    http.ApiResult = Result

    def fetch(_source, _path, params, **_kw):
        calls.append(params)
        return Result({'daily': {'time': [(today + timedelta(days=i)).isoformat() for i in range(16)]}})

    http.fetch_json = fetch
    sys.modules[package.__name__] = package
    sys.modules[http.__name__] = http
    source = Path(__file__).resolve().parents[2] / 'server/app/integrations/open_meteo.py'
    spec = importlib.util.spec_from_file_location('_weather_probe.open_meteo', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    expected = [(-2, 'past', 0), (-1, 'no_data', 1), (0, 'available', 1),
                (15, 'available', 1), (16, 'no_data', 1), (17, 'beyond_horizon', 0)]
    for offset, reason, requests in expected:
        before = len(calls)
        data = module.forecast(55, 37, today + timedelta(days=offset), today=today)
        actual = data.get('reason', 'available' if data['available'] else '?')
        actual_calls = len(calls) - before
        assert (actual, actual_calls) == (reason, requests)
        print(f'offset={offset:+d} reason={actual} fake_fetches={actual_calls}')
    assert all(c['forecast_days'] == 16 for c in calls)


if __name__ == '__main__':
    main()
