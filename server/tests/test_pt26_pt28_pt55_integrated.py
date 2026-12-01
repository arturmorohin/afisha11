"""Изолированные сквозные проверки ПТ-26/28/55 на synthetic PostgreSQL.

Для HTTP-источника URL меняется напрямую только в расходной БД: API намеренно
запрещает loopback (SSRF). Настоящий requests transport не подменяется.
Запускать только в изолированном netns без внешних маршрутов.
"""
import json
import logging
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app.integrations import http
from tests.conftest import call, db, scalar


@pytest.fixture()
def upstream():
    # Не направлять production-клиент на loopback в обычной сети исполнителя.
    proc = Path('/proc/net/dev')
    if not proc.exists() or {line.split(':', 1)[0].strip() for line in proc.read_text().splitlines()[2:] if ':' in line} != {'lo'}:
        pytest.skip('нужен изолированный Linux network namespace только с loopback')
    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path)
            keys = parse_qs(path.query).get('apikey', [])
            self.server.calls.append((path.path, time.monotonic(), keys == [self.server.expected_key],
                                      self.headers.get('User-Agent') == self.server.expected_ua))
            n = sum(1 for item in self.server.calls if item[0] == path.path)
            if path.path == '/failure':
                status = (429, 500, 200)[min(n - 1, 2)]
                if n == 3:
                    time.sleep(1.8)
            elif path.path == '/recover':
                status = 500 if n == 1 else 200
            elif path.path == '/backoff':
                status = 500 if n <= 2 else 200
            elif path.path == '/deny':
                status = 403
            else:
                status = 200
            try:
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                if status == 429:
                    self.send_header('Retry-After', '0.6')
                self.end_headers()
                self.wfile.write(json.dumps({'sequence': n}).encode())
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = Server(('127.0.0.1', 0), Handler)
    server.calls = []
    server.expected_key = None
    server.expected_ua = None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)
    assert not thread.is_alive()


def local_source(make_source, upstream, **options):
    # API validation remains unchanged; loopback configured only in synthetic DB.
    src = make_source(**options)
    base = 'http://127.0.0.1:%d' % upstream.server_port
    db(lambda c: c.exec_driver_sql('UPDATE api_source SET base_url = %s WHERE id = %s', (base, src['id'])))
    http.reset()
    src['base_url'] = base
    return src


def requests_for(upstream, path):
    return [call for call in upstream.calls if call[0] == path]


def logs(source):
    return db(lambda c: c.exec_driver_sql(
        'SELECT attempt, http_status, duration_ms, from_cache, request_url, error_message '
        'FROM api_request_log WHERE api_source_id = %s ORDER BY id', (source['id'],)).fetchall())


def test_pt26_real_transport_retry_timeout_recovery_and_denial(client, make_source, upstream):
    key = 'synthetic-' + secrets.token_urlsafe(24)
    upstream.expected_key = key
    upstream.expected_ua = 'Pt26Stand/1.0'
    src = local_source(make_source, upstream, auth_type='api_key', api_key=key, user_agent=upstream.expected_ua,
                       timeout_sec=1, retry_count=2, retry_delay_ms=200, rate_limit_per_sec=2)
    try:
        start = time.monotonic()
        with pytest.raises(http.ExternalApiError) as caught:
            http.fetch_json(src['code'], '/failure', allow_stale=False, ttl_sec=0)
        elapsed = time.monotonic() - start
        assert caught.value.status == 503
        calls = requests_for(upstream, '/failure')
        assert len(calls) == 3 and all(c[2] and c[3] for c in calls)
        intervals = [calls[i + 1][1] - calls[i][1] for i in range(2)]
        # 0.6s Retry-After then 0.4s backoff subject to 0.5s rate gate.
        assert intervals[0] >= 0.57 and intervals[1] >= 0.47
        assert 1.8 <= elapsed < 8.0
        rows = logs(src)
        assert [(r[0], r[1], r[3]) for r in rows] == [(1, 429, False), (2, 500, False), (3, None, False)]
        assert rows[-1][2] >= 850 and all(key not in str(r) for r in rows)
        print('PT26 failure attempts=%d intervals=%.3f,%.3f elapsed=%.3f timeout_ms=%d' %
              (len(calls), *intervals, elapsed, rows[-1][2]))
        recovered = http.fetch_json(src['code'], '/recover', allow_stale=False, ttl_sec=0)
        assert recovered.data == {'sequence': 2}
        assert len(requests_for(upstream, '/recover')) == 2
        assert [(r[0], r[1]) for r in logs(src)[3:]] == [(1, 500), (2, 200)]
        with pytest.raises(http.ExternalApiError) as denied:
            http.fetch_json(src['code'], '/deny', allow_stale=False, ttl_sec=0)
        assert denied.value.status == 502
        assert len(requests_for(upstream, '/deny')) == 1
        assert logs(src)[-1][0:2] == (1, 403)
        assert all(key not in str(r) for r in logs(src))
        from tests.ext_support import logs_text
        assert key not in logs_text()
        print('PT26 recovery_attempts=2 denial_attempts=1 credentials_in_request_log=0')
    finally:
        http.reset()


def test_pt26_exponential_backoff_is_observable(client, make_source, upstream):
    src = local_source(make_source, upstream, timeout_sec=1, retry_count=2,
                       retry_delay_ms=300, rate_limit_per_sec=100)
    try:
        started = time.monotonic()
        assert http.fetch_json(src['code'], '/backoff', allow_stale=False, ttl_sec=0).data == {'sequence': 3}
        elapsed = time.monotonic() - started
        calls = requests_for(upstream, '/backoff')
        assert len(calls) == 3
        intervals = [calls[i+1][1] - calls[i][1] for i in range(2)]
        assert intervals[0] >= 0.27 and intervals[1] >= 0.57 and elapsed < 5
        assert [(r[0], r[1]) for r in logs(src)] == [(1, 500), (2, 500), (3, 200)]
        print('PT26 backoff_attempts=3 intervals=%.3f,%.3f elapsed=%.3f' % (*intervals, elapsed))
    finally:
        http.reset()


def test_pt28_cache_refresh_clear_and_maintenance(client, admin, make_source, upstream):
    from tests.helpers import add_entry, ago

    src = local_source(make_source, upstream, retry_count=0, rate_limit_per_sec=100)
    other = local_source(make_source, upstream, retry_count=0, rate_limit_per_sec=100)
    try:
        first = http.fetch_json(src['code'], '/cache')
        hit = http.fetch_json(src['code'], '/cache')
        assert first.data == hit.data == {'sequence': 1} and hit.from_cache
        assert len(requests_for(upstream, '/cache')) == 1
        entry = scalar('SELECT id FROM api_cache WHERE api_source_id = %s', src['id'])
        invalid = call(client, 'POST', '/admin/cache/invalidate', admin, json={'ids': [entry]})
        assert invalid.status_code == 200 and invalid.json()['changed'] == 1
        assert scalar('SELECT status FROM api_cache WHERE id = %s', entry) == 'invalidated'
        refresh = call(client, 'POST', '/admin/cache/refresh', admin, json={'ids': [entry]})
        assert refresh.status_code == 200
        assert (refresh.json()['processed'], refresh.json()['refreshed'], refresh.json()['failed']) == (1, 1, 0)
        assert len(requests_for(upstream, '/cache')) == 2
        row = db(lambda c: c.exec_driver_sql('SELECT status, response_body FROM api_cache WHERE id = %s', (entry,)).fetchone())
        assert tuple(row) == ('ok', {'sequence': 2})
        assert http.fetch_json(src['code'], '/cache').from_cache
        assert len(requests_for(upstream, '/cache')) == 2
        http.fetch_json(other['code'], '/other')
        assert len(requests_for(upstream, '/other')) == 1
        clear = call(client, 'POST', '/admin/cache/clear', admin, json={'source_id': other['id']})
        assert clear.status_code == 200 and clear.json()['changed'] == 1
        assert scalar('SELECT count(*) FROM api_cache WHERE api_source_id = %s', other['id']) == 0
        assert scalar('SELECT count(*) FROM api_cache WHERE id = %s', entry) == 1
        keep = scalar("SELECT fn_setting_int('api_cache_keep_days', 7)")
        old = add_entry(src['id'], fetched=ago(days=keep+3), expires=ago(days=keep+2))
        young = add_entry(src['id'], fetched=ago(hours=2), expires=ago(hours=1))
        invalid2 = add_entry(src['id'], status='invalidated')
        result = call(client, 'POST', '/admin/maintenance/run', admin)
        assert result.status_code == 200 and result.json()['failed'] == 0
        assert result.json()['steps']['api_cache']['ok']
        for i in (old, invalid2):
            assert scalar('SELECT count(*) FROM api_cache WHERE id = %s', i) == 0
        for i in (entry, young):
            assert scalar('SELECT count(*) FROM api_cache WHERE id = %s', i) == 1
        # ПТ-28 буквально требует и SQL-обёртку fn_run_maintenance.
        sql_old = add_entry(src['id'], fetched=ago(days=keep+4), expires=ago(days=keep+3))
        sql_invalid = add_entry(src['id'], status='invalidated')
        sql_summary = scalar('SELECT fn_run_maintenance()')
        assert sql_summary['cache_purged'] >= 2
        for i in (sql_old, sql_invalid):
            assert scalar('SELECT count(*) FROM api_cache WHERE id = %s', i) == 0
        for i in (entry, young):
            assert scalar('SELECT count(*) FROM api_cache WHERE id = %s', i) == 1
        print('PT28 cache_requests=2 other_requests=1 clear=1 API_and_SQL_maintenance=PASS valid=preserved young_stale=preserved')
    finally:
        http.reset()


def test_pt55_json_correlation_rotation_and_synthetic_secrets(client, make_user, make_venue, make_event, make_ticket_type, tmp_path, settings):
    from app.core import applog

    password = 'Aa1' + secrets.token_hex(16)
    wrong = 'Aa1' + secrets.token_hex(16)
    api_key = secrets.token_hex(24)
    gateway_ok = 'tok_' + secrets.token_hex(12)
    gateway_fail = 'tok_' + secrets.token_hex(12) + '_declined'
    email = 'sample-' + secrets.token_hex(8) + '@example.test'
    phone = '+7' + str(secrets.randbelow(10**10)).zfill(10)
    card = str(secrets.randbelow(10**16)).zfill(16)
    logdir = tmp_path / 'actual-logs'
    applog.setup_logging(str(logdir), console=False)
    logger = logging.getLogger('afisha')
    handler = next(h for h in logger.handlers if isinstance(h, logging.handlers.RotatingFileHandler))
    handler.maxBytes = 1300
    handler.backupCount = 10
    expected = {}
    try:
        buyer = make_user(password=password)
        organizer = make_user('organizer')
        venue = make_venue()
        event = make_event(organizer['id'], venue['id'])
        ticket = make_ticket_type(event, price=500)
        def request(name, method, path, *, status, user=None, **kwargs):
            headers = {'X-Request-ID': name, 'X-Api-Key': api_key}
            if user:
                headers.update(user['h'])
            response = call(client, method, path, headers=headers, **kwargs)
            assert response.status_code == status
            assert response.headers['X-Request-ID'] == name
            expected[name] = status
            return response

        failed = request('pt-login-fail', 'POST', '/auth/login', status=401,
                         json={'login': buyer['login'], 'password': wrong})
        assert failed.json()['request_id'] == 'pt-login-fail'
        login = request('pt-login-ok', 'POST', '/auth/login', status=200,
                        json={'login': buyer['login'], 'password': password}).json()
        token = login['access_token']
        user = {'h': {'Authorization': 'Bearer ' + token}}
        request('pt-profile-ok', 'GET', '/me', status=200, user=user)
        order = request('pt-order-ok', 'POST', '/orders', status=201, user=user,
                        json={'items': [{'ticket_type_id': ticket, 'quantity': 1}]}).json()
        path = '/orders/%s/pay' % order['id']
        error = request('pt-pay-fail', 'POST', path, status=402, user=user,
                        json={'method': 'card', 'gateway_token': gateway_fail})
        assert error.json()['request_id'] == 'pt-pay-fail'
        paid = request('pt-pay-ok', 'POST', path, status=200, user=user,
                       json={'method': 'card', 'gateway_token': gateway_ok})
        assert paid.json()['status'] == 'paid'
        logger.info('pt55-mask-control email=%s phone=%s card=%s', email, phone, card)
        logger.info('pt55-secret-mask password=%s api_key=%s Authorization: Bearer %s gateway_token=%s',
                    password, api_key, token, gateway_ok)
        for handler_ in logger.handlers:
            handler_.flush()
        paths = sorted(logdir.glob('afisha.log*'))
        assert len(paths) >= 2 and any(p.name == 'afisha.log.1' for p in paths)
        raw = b''.join(p.read_bytes() for p in paths)
        for value in (password, wrong, organizer['password'], api_key, token, user['h']['Authorization'], gateway_ok, gateway_fail,
                      buyer['access'], buyer['refresh'], organizer['access'], organizer['refresh'],
                      login['refresh_token'], email, phone, card):
            assert value.encode() not in raw
        records = [json.loads(line) for p in paths for line in p.read_text(encoding='utf-8').splitlines()]
        assert records and all({'ts', 'level', 'logger', 'msg'} <= set(record) for record in records)
        masked = [r['msg'] for r in records if 'pt55-mask-control' in r['msg']]
        assert len(masked) == 1 and masked[0].count('***') >= 3
        masked_secrets = [r['msg'] for r in records if 'pt55-secret-mask' in r['msg']]
        assert len(masked_secrets) == 1 and masked_secrets[0].count('***') >= 4
        by_rid = {r['request_id']: r for r in records if r.get('logger') == 'afisha.http'}
        for rid, status in expected.items():
            assert rid in by_rid and by_rid[rid]['status'] == status
            assert {'method', 'path', 'duration_ms'} <= set(by_rid[rid])
        print('PT55 files=%d records=%d correlated_requests=%d secrets_found=0 success=login,profile,payment error=login,payment' %
              (len(paths), len(records), len(expected)))
    finally:
        applog.setup_logging(settings.log_dir, console=True)
