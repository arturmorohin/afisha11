"""ПТ-27/29/30: production requests, API и PostgreSQL; только в закрытом netns."""
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app.integrations import http
from tests.conftest import call, db, scalar, uniq


@pytest.fixture()
def upstream(client):
    proc = Path('/proc/net/dev')
    if not proc.exists() or {line.split(':', 1)[0].strip() for line in proc.read_text().splitlines()[2:] if ':' in line} != {'lo'}:
        pytest.skip('нужен изолированный Linux netns')
    class Server(ThreadingHTTPServer):
        daemon_threads = True
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            request = urlsplit(self.path)
            self.server.calls.append((request.path, time.monotonic(), self.headers.get('User-Agent'), parse_qs(request.query)))
            status = 503 if self.server.failed else 200
            if request.path == '/search':
                data = [{'lat': '55.7653', 'lon': '37.6057', 'display_name': 'Контрольный адрес'}]
            elif request.path == '/forecast':
                today = datetime.now(timezone.utc).date() - timedelta(days=1)
                data = {'daily': {'time': [(today + timedelta(days=i)).isoformat() for i in range(18)],
                                  'weather_code': [61]*18, 'temperature_2m_max': [4.5]*18,
                                  'temperature_2m_min': [-1]*18, 'precipitation_probability_max': [70]*18}}
            else:
                data = {'saved': 'synthetic'}
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())
    server = Server(('127.0.0.1', 0), Handler)
    server.calls = []
    server.failed = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    old = db(lambda c: c.exec_driver_sql("SELECT code,base_url,auth_type,user_agent,timeout_sec,retry_count,retry_delay_ms,rate_limit_per_sec,cache_ttl_sec,is_enabled FROM api_source WHERE code IN ('nominatim','open_meteo') ORDER BY code").fetchall())
    base = 'http://127.0.0.1:%d' % server.server_port
    db(lambda c: c.exec_driver_sql("UPDATE api_source SET base_url=%s,auth_type='none',user_agent='Afisha11-controlled-test/1.0',timeout_sec=1,retry_count=0,rate_limit_per_sec=1,is_enabled=true WHERE code IN ('nominatim','open_meteo')", (base,)))
    http.reset()
    try:
        yield server
    finally:
        for row in old:
            db(lambda c, r=row: c.exec_driver_sql('UPDATE api_source SET base_url=%s,auth_type=%s,user_agent=%s,timeout_sec=%s,retry_count=%s,retry_delay_ms=%s,rate_limit_per_sec=%s,cache_ttl_sec=%s,is_enabled=%s WHERE code=%s', (*r[1:],r[0])))
        http.reset()
        server.shutdown(); server.server_close(); thread.join(timeout=5)
        assert not thread.is_alive()


def test_pt27_cached_data_stale_time_and_failure_log(client, make_source, upstream):
    src = make_source(retry_count=0, rate_limit_per_sec=100, cache_ttl_sec=30)
    base = 'http://127.0.0.1:%d' % upstream.server_port
    db(lambda c: c.exec_driver_sql('UPDATE api_source SET base_url=%s WHERE id=%s', (base, src['id'])))
    http.reset()
    first = http.fetch_json(src['code'], '/pt27')
    assert first.data == {'saved': 'synthetic'} and not first.stale and not first.from_cache
    db(lambda c: c.exec_driver_sql("UPDATE api_cache SET fetched_at=now()-interval '2 hours', expires_at=now()-interval '1 hour' WHERE api_source_id=%s", (src['id'],)))
    fetched = scalar('SELECT fetched_at FROM api_cache WHERE api_source_id=%s', src['id'])
    upstream.failed = True
    stale = http.fetch_json(src['code'], '/pt27')
    assert stale.data == first.data and stale.stale and stale.from_cache and stale.fetched_at == fetched
    rows = db(lambda c: c.exec_driver_sql('SELECT http_status,from_cache,error_message FROM api_request_log WHERE api_source_id=%s ORDER BY id',(src['id'],)).fetchall())
    assert [(r[0],r[1]) for r in rows] == [(200,False),(503,False)] and rows[-1][2]
    assert scalar('SELECT last_status FROM api_source WHERE id=%s', src['id']) == 'error'
    upstream.failed = False
    fresh = http.fetch_json(src['code'], '/pt27', use_cache=False)
    assert fresh.data == first.data and not fresh.stale and not fresh.from_cache
    assert fresh.fetched_at > fetched
    print('PT27=PASS real_HTTP stale_data/time/error and recovery')


def test_pt29_geo_api_real_transport_cache_rate_error(client, make_user, upstream):
    org = make_user('organizer')
    address = uniq('Контрольный адрес ')
    first = call(client, 'GET', '/geo/search', org, params={'q':address})
    assert first.status_code == 200 and first.json()['items'][0]['latitude'] == 55.7653
    assert not first.json()['from_cache'] and not first.json()['stale']
    again = call(client, 'GET', '/geo/search', org, params={'q':address})
    assert again.status_code == 200 and again.json()['from_cache']
    geo_calls = [c for c in upstream.calls if c[0]=='/search']
    assert len(geo_calls)==1 and geo_calls[0][2]=='Afisha11-controlled-test/1.0'
    ttl = scalar("SELECT extract(epoch FROM (expires_at-fetched_at)) FROM api_cache WHERE api_source_id=(SELECT id FROM api_source WHERE code='nominatim') ORDER BY id DESC LIMIT 1")
    assert ttl == 30*24*3600
    upstream.failed = True
    failed = call(client, 'GET', '/geo/search', org, params={'q':uniq('Другой адрес ')})
    assert failed.status_code == 503 and failed.json()['code'] == 'external_unavailable'
    geo_calls = [c for c in upstream.calls if c[0]=='/search']
    assert len(geo_calls)==2 and geo_calls[1][1]-geo_calls[0][1]>=0.95
    assert scalar("SELECT count(*) FROM api_request_log WHERE api_source_id=(SELECT id FROM api_source WHERE code='nominatim') AND http_status=503 AND error_message IS NOT NULL") >= 1
    print('PT29=PASS API/real_HTTP TTL=30d rate>=0.95s/cache/error')


def test_pt30_weather_api_real_transport_cache_horizon_error(client, make_user, make_venue, make_event, upstream):
    org = make_user('organizer')
    venue = make_venue(latitude=43.21, longitude=32.78)
    soon = make_event(org['id'], venue['id'], start_in_hours=72)
    far = make_event(org['id'], venue['id'], start_in_hours=24*40)
    path = '/events/%d/weather' % soon
    first = call(client, 'GET', path)
    assert first.status_code == 200 and first.json()['available'] and not first.json()['from_cache']
    again = call(client, 'GET', path)
    assert again.status_code == 200 and again.json()['from_cache']
    later = call(client, 'GET', '/events/%d/weather' % far)
    assert later.status_code == 200 and not later.json()['available'] and later.json()['reason']=='beyond_horizon'
    weather_calls = [c for c in upstream.calls if c[0]=='/forecast']
    assert len(weather_calls)==1 and weather_calls[0][3]['forecast_days']==['16']
    ttl = scalar("SELECT extract(epoch FROM (expires_at-fetched_at)) FROM api_cache WHERE api_source_id=(SELECT id FROM api_source WHERE code='open_meteo') ORDER BY id DESC LIMIT 1")
    assert ttl==3*3600
    upstream.failed = True
    venue2 = make_venue(latitude=43.32, longitude=32.89)
    event2 = make_event(org['id'], venue2['id'], start_in_hours=48)
    down = call(client, 'GET', '/events/%d/weather' % event2)
    assert down.status_code == 200 and not down.json()['available'] and down.json()['reason']=='source_unavailable'
    assert scalar("SELECT count(*) FROM api_request_log WHERE api_source_id=(SELECT id FROM api_source WHERE code='open_meteo') AND http_status=503 AND error_message IS NOT NULL") >= 1
    print('PT30=PASS API/real_HTTP TTL=3h horizon/cache/error')


def test_error_log_masks_credential_in_database_url(client, monkeypatch):
    """Исключение с DSN не должно отдавать пароль в JSON-журнале или ответе."""
    import io
    import logging
    import secrets
    from app.api import service
    from app.core import applog

    password = 'probe' + secrets.token_urlsafe(18)
    dsn = 'postgresql+psycopg://sample:' + password + '@db.example.test/afisha'
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(applog.JsonFormatter())
    logger = logging.getLogger('afisha.errors')
    logger.addHandler(handler)
    def fail(_):
        raise RuntimeError('synthetic failure ' + dsn)
    monkeypatch.setattr(service, 'version_tuple', fail)
    monkeypatch.setattr(client._transport, 'raise_server_exceptions', False)
    try:
        response = client.get('/api/v1/app/update?version=1.0', headers={'X-Request-ID':'safe-dsn-test'})
    finally:
        logger.removeHandler(handler)
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert response.status_code == 500 and response.json()['code'] == 'internal_error'
    assert password not in response.text, 'synthetic credential in response'
    assert password not in stream.getvalue(), 'synthetic credential in error log'
    assert any('db.example.test/afisha' in r.get('msg','') for r in records), 'useful diagnostic missing'
    assert any(r.get('request_id') == 'safe-dsn-test' for r in records)


@pytest.mark.parametrize('url,expected', [
    ('postgresql://user:p%40ss@db.example.test/demo', 'postgresql://***@db.example.test/demo'),
    ('postgresql+psycopg://user:p%3Ass@db.example.test/demo', 'postgresql+psycopg://***@db.example.test/demo'),
    ('https://user:synthetic@host.example.test/path', 'https://***@host.example.test/path'),
    ('https://host.example.test/path', 'https://host.example.test/path'),
])
def test_known_uri_userinfo_is_masked_but_host_preserved(url, expected):
    from app.core.applog import mask_secrets
    assert mask_secrets(url) == expected
