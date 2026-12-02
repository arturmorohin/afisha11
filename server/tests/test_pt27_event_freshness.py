"""ПТ-27: настоящая синхронизация через изолированный управляемый HTTP и карточка API."""
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app.integrations import http
from app.services import external_sync as sync
from tests.conftest import call, db, scalar, uniq


@pytest.fixture
def kudago_http(client):
    proc = Path('/proc/net/dev')
    if not proc.exists() or {x.split(':', 1)[0].strip() for x in proc.read_text().splitlines()[2:] if ':' in x} != {'lo'}:
        pytest.skip('нужен изолированный Linux netns')
    class Server(ThreadingHTTPServer):
        daemon_threads = True
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            url = urlsplit(self.path)
            self.server.calls.append(url.path)
            if self.server.delay:
                time.sleep(self.server.delay)
            status = 503 if self.server.failed else 200
            if url.path.endswith('/event-categories/'):
                body = [{'slug': 'concert'}]
            elif url.path.endswith('/places/'):
                body = {'results': [self.server.place], 'next': None}
            else:
                page = int(parse_qs(url.query).get('page', ['1'])[0])
                body = {'results': self.server.events[(page-1):page],
                        'next': 'next' if page < len(self.server.events) else None}
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass  # клиент штатно завершил таймаут
    server = Server(('127.0.0.1', 0), Handler)
    server.calls, server.failed, server.delay = [], False, 0
    pid = int(uniq('')[:7], 16)
    start = int((datetime.now(timezone.utc) + timedelta(days=5)).timestamp())
    server.place = {'id': pid, 'title': uniq('Площадка '), 'address': uniq('Улица ')}
    server.events = [{'id': pid+i+1, 'title': uniq('Событие '), 'description': 'Тестовое описание',
                      'place': server.place, 'dates': [{'start': start, 'end': start+3600}], 'categories': ['concert']}
                     for i in range(2)]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    old = db(lambda c: c.exec_driver_sql("SELECT base_url,auth_type,user_agent,timeout_sec,retry_count,rate_limit_per_sec,cache_ttl_sec,is_enabled,last_sync_at,last_status FROM api_source WHERE code='kudago'").fetchone())
    db(lambda c: c.exec_driver_sql("UPDATE api_source SET base_url=%s,auth_type='none',user_agent='controlled-test',timeout_sec=1,retry_count=0,rate_limit_per_sec=100,cache_ttl_sec=3600,is_enabled=true WHERE code='kudago'", ('http://127.0.0.1:%d' % server.server_port,)))
    db(lambda c: c.exec_driver_sql("DELETE FROM api_cache WHERE api_source_id=(SELECT id FROM api_source WHERE code='kudago')"))
    http.reset(); sync.reset()
    try:
        yield server
    finally:
        db(lambda c: c.exec_driver_sql("UPDATE api_source SET base_url=%s,auth_type=%s,user_agent=%s,timeout_sec=%s,retry_count=%s,rate_limit_per_sec=%s,cache_ttl_sec=%s,is_enabled=%s,last_sync_at=%s,last_status=%s WHERE code='kudago'", tuple(old)))
        http.reset(); sync.reset(); server.shutdown(); server.server_close(); thread.join(timeout=5)
        assert not thread.is_alive()


def run_sync(mode, max_pages=3):
    run = sync.start('kudago', mode=mode, cities=['msk'], max_pages=max_pages, background=False)
    sync.execute(run.id)
    return sync.get(run.id)


def event_id(external):
    return scalar("SELECT id FROM event WHERE api_source_id=(SELECT id FROM api_source WHERE code='kudago') AND external_id=%s", str(external))


def source(client, eid):
    r = call(client, 'GET', '/events/%d' % eid)
    assert r.status_code == 200, r.text
    return r.json()['source']


def test_pt27_event_card_cache_failure_partial_recovery_and_isolation(client, kudago_http, make_user, make_venue, make_event, make_source, request):
    upstream = kudago_http
    assert run_sync('full').status == 'done'
    first, second = [event_id(item['id']) for item in upstream.events]
    a, b = source(client, first), source(client, second)
    assert a['stale'] is False and b['stale'] is False
    assert a['fetched_at'] and b['fetched_at']
    original_a, original_b = a['fetched_at'], b['fetched_at']
    row = db(lambda c: c.exec_driver_sql('SELECT source_fetched_at,source_stale FROM event WHERE id=%s', (first,)).fetchone())
    assert row[0].isoformat() == datetime.fromisoformat(original_a.replace('Z', '+00:00')).isoformat() and row[1] is False
    calls = len(upstream.calls)
    assert run_sync('incremental').status == 'done' and len(upstream.calls) == calls
    assert source(client, first)['fetched_at'] == original_a

    other = make_source()
    other_id = db(lambda c: c.exec_driver_sql("""INSERT INTO event (venue_id,category_id,api_source_id,external_id,title,description,start_at,end_at,status,source_fetched_at,source_stale)
        SELECT venue_id,category_id,%s,%s,title,description,start_at,end_at,status,source_fetched_at,false FROM event WHERE id=%s RETURNING id""", (other['id'], uniq('other'), first)).fetchone()[0])
    request.addfinalizer(lambda: db(lambda c: c.exec_driver_sql('DELETE FROM event WHERE id=%s', (other_id,))))
    organizer = make_user('organizer'); venue = make_venue(); local = make_event(organizer['id'], venue['id'])
    assert source(client, local) is None
    # historical provenance has no known receipt time
    db(lambda c: c.exec_driver_sql('UPDATE event SET source_fetched_at=NULL,source_stale=NULL WHERE id=%s', (second,)))
    assert source(client, second)['fetched_at'] is None and source(client, second)['stale'] is None
    upstream.failed = True
    assert run_sync('full').status == 'failed'
    assert source(client, first)['stale'] is True and source(client, first)['fetched_at'] == original_a
    assert source(client, second)['stale'] is True and source(client, second)['fetched_at'] is None
    assert source(client, other_id)['stale'] is False and source(client, local) is None
    assert scalar("SELECT count(*) FROM api_request_log WHERE api_source_id=(SELECT id FROM api_source WHERE code='kudago') AND http_status=503 AND error_message IS NOT NULL") >= 1
    # Reading old cache after failure cannot manufacture a new receipt or clear stale.
    calls = len(upstream.calls)
    assert run_sync('incremental', max_pages=1).status == 'done' and len(upstream.calls) == calls
    assert source(client, first)['stale'] is True and source(client, first)['fetched_at'] == original_a
    # A partial live refresh must not clear or delete the missing second item.
    upstream.failed = False
    assert run_sync('full', max_pages=1).status == 'done'
    fresh, unvisited = source(client, first), source(client, second)
    assert fresh['stale'] is False and fresh['fetched_at'] > original_a
    assert unvisited['stale'] is True and unvisited['fetched_at'] is None
    assert scalar('SELECT source_stale FROM event WHERE id=%s', second) is True
    assert source(client, other_id)['stale'] is False and source(client, local) is None
    assert run_sync('full').status == 'done'
    recovered = source(client, second)
    assert recovered['stale'] is False and recovered['fetched_at'] and recovered['fetched_at'] > original_b
    # A cached page older than the applied result cannot roll back data or freshness.
    before = call(client, 'GET', '/events/%d' % first)
    title, tag, last_fetched = before.json()['title'], before.headers['etag'], before.json()['source']['fetched_at']
    db(lambda c: c.exec_driver_sql("""UPDATE api_cache SET fetched_at=now()-interval '1 day',
        response_body=jsonb_set(response_body,'{results,0,title}',to_jsonb('старый ответ'::text))
        WHERE api_source_id=(SELECT id FROM api_source WHERE code='kudago') AND request_url LIKE '%%/events/%%'"""))
    calls = len(upstream.calls)
    assert run_sync('incremental').status == 'done' and len(upstream.calls) == calls
    current = call(client, 'GET', '/events/%d' % first)
    assert current.json()['title'] == title and current.json()['source']['fetched_at'] == last_fetched
    # Actual timeout, not a mocked exception; ETag must change when staleness changes.
    upstream.delay = 1.2
    assert run_sync('full').status == 'failed'
    timeout_card = call(client, 'GET', '/events/%d' % first, headers={'If-None-Match': tag})
    assert timeout_card.status_code == 200 and timeout_card.json()['source']['stale'] is True
    assert timeout_card.json()['source']['fetched_at'] == last_fetched
    assert scalar("SELECT count(*) FROM api_request_log WHERE api_source_id=(SELECT id FROM api_source WHERE code='kudago') AND http_status IS NULL AND error_message LIKE '%%таймаут%%'") >= 1
    print('PT27_EVENT=PASS live/cache/503/timeout/history/partial/other/local/recovery/etag/old-cache')


def test_sync_error_masks_uri_in_public_status_and_json_log(client, kudago_http, monkeypatch):
    import io
    import logging
    import secrets
    from app.core import applog

    secret = 'probe' + secrets.token_urlsafe(180)
    marker = secret[:32]
    dsn = 'postgresql+psycopg://sample:' + secret + '@db.example.test/afisha'
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(applog.JsonFormatter())
    handler.addFilter(applog.SecretFilter())
    logger = logging.getLogger('afisha.sync')
    logger.addHandler(handler)
    def fail(_):
        raise RuntimeError('synthetic failure ' + dsn)
    monkeypatch.setattr(sync, '_category_map', fail)
    try:
        run = run_sync('full')
    finally:
        logger.removeHandler(handler)
    public = json.dumps(run.public(), ensure_ascii=False, default=str)
    assert run.status == 'failed'
    assert marker not in public, 'synthetic credential fragment in sync public status'
    assert marker not in stream.getvalue(), 'synthetic credential fragment in sync JSON log'
    assert 'db.example.test/afisha' in public and 'db.example.test/afisha' in stream.getvalue()
