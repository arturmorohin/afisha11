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
from urllib.parse import parse_qs, urlsplit

import pytest

from app.integrations import http
from tests.conftest import call, db, scalar


@pytest.fixture()
def upstream():
    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path)
            self.server.calls.append((path.path, time.monotonic(), bool(parse_qs(path.query).get('apikey'))))
            n = sum(1 for item in self.server.calls if item[0] == path.path)
            if path.path == '/failure':
                status = (429, 500, 200)[min(n - 1, 2)]
                if n == 3:
                    time.sleep(1.8)
            elif path.path == '/recover':
                status = 500 if n == 1 else 200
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
    src = local_source(make_source, upstream, auth_type='api_key', api_key=key,
                       timeout_sec=1, retry_count=2, retry_delay_ms=200, rate_limit_per_sec=2)
    try:
        start = time.monotonic()
        with pytest.raises(http.ExternalApiError) as caught:
            http.fetch_json(src['code'], '/failure', allow_stale=False, ttl_sec=0)
        elapsed = time.monotonic() - start
        assert caught.value.status_code == 503
        calls = requests_for(upstream, '/failure')
        assert len(calls) == 3 and all(c[2] for c in calls)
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
        assert denied.value.status_code == 502
        assert len(requests_for(upstream, '/deny')) == 1
        assert logs(src)[-1][0:2] == (1, 403)
        assert all(key not in str(r) for r in logs(src))
        print('PT26 recovery_attempts=2 denial_attempts=1 credentials_in_request_log=0')
    finally:
        http.reset()
