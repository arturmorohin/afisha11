"""HTTP-оплата в независимых процессах, общая PostgreSQL, контролируемый шлюз-заглушка."""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import uuid

import pytest

from tests.conftest import call, notifications_of, scalar
from tests.helpers import place, stock
from tests.test_orders import shop  # noqa: F401

CHILD = r'''
import json, os, sys
import psycopg
from sqlalchemy.exc import DBAPIError
from fastapi.testclient import TestClient
from app.main import create_app
from app.services import payment, notifications

base_charge = payment.charge
base_notify = notifications.notify
control = {}
def charge(*args, **kwargs):
    fd = os.open(os.environ['A11_CHARGE_FILE'], os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(fd, b'charge\n')
    finally:
        os.close(fd)
    if control.get('block'):
        print('GATE', flush=True)
        assert sys.stdin.readline().strip() == 'GO'
    return base_charge(*args, **kwargs)
def notify(conn, user_id, ntype, *args, **kwargs):
    if control.get('fail') and ntype == 'order_paid':
        raise DBAPIError('injected notification failure', {}, psycopg.errors.DeadlockDetected('injected'))
    return base_notify(conn, user_id, ntype, *args, **kwargs)
payment.charge = charge
notifications.notify = notify
with TestClient(create_app()) as client:
    print('READY', flush=True)
    for line in sys.stdin:
        params = json.loads(line)
        control = params
        print('STARTED', flush=True)
        r = client.post('/api/v1/orders/%d/pay' % params['order'],
                        headers={'Authorization':'Bearer ' + params['access'], 'Idempotency-Key':params['key']},
                        json={'method':params.get('method','card'), 'gateway_token':'tok_test_ok'})
        print(json.dumps({'status':r.status_code, 'body':r.json(), 'replayed':r.headers.get('idempotent-replayed')}), flush=True)
'''


class Process:
    def __init__(self, counter):
        env = os.environ.copy()
        env['A11_CHARGE_FILE'] = str(counter)
        self.p = subprocess.Popen([sys.executable, '-u', '-c', CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, env=env)
        self.lines = queue.Queue()
        def reader():
            for line in self.p.stdout:
                self.lines.put(line.strip())
            self.lines.put('EOF')
        self.thread = threading.Thread(target=reader, daemon=True)
        self.thread.start()
        assert self.line() == 'READY'

    def line(self):
        return self.lines.get(timeout=30)

    def send(self, params):
        self.p.stdin.write(json.dumps(params) + '\n')
        self.p.stdin.flush()
        assert self.line() == 'STARTED'

    def response(self):
        return json.loads(self.line())

    def go(self):
        self.p.stdin.write('GO\n')
        self.p.stdin.flush()

    def close(self):
        if self.p.poll() is None:
            self.p.stdin.close()
            try:
                self.p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        self.p.stdout.close()


@pytest.fixture
def workers(tmp_path):
    path = tmp_path / 'charge-count'
    children = []
    def start():
        p = Process(path)
        children.append(p)
        return p
    yield start, path
    for child in children:
        child.close()


def setup(client, make_user, shop):
    buyer = make_user()
    result = place(client, buyer, (shop['standard'], 2))
    assert result.status_code == 201
    return buyer, result.json(), {'order': result.json()['id'], 'access': buyer['access'], 'key': 'mp-' + uuid.uuid4().hex}


def charge_count(path):
    return len(path.read_text().splitlines()) if path.exists() else 0


def check(buyer, order, shop, path, *, status, calls, ticket_count, notification_count, expected_stock=8):
    assert scalar('SELECT status::text FROM order_header WHERE id=%s', order['id']) == status
    assert charge_count(path) == calls
    assert scalar('SELECT count(*) FROM ticket t JOIN order_item oi ON oi.id=t.order_item_id WHERE oi.order_id=%s', order['id']) == ticket_count
    assert stock(shop['standard']) == expected_stock
    assert len(notifications_of(buyer['id'], 'order_paid')) == notification_count


def test_success_replayed_by_another_process(client, make_user, shop, workers):
    buyer, order, p = setup(client, make_user, shop)
    start, path = workers
    a, b = start(), start()
    a.send(p); first = a.response()
    assert first['status'] == 200
    check(buyer, order, shop, path, status='paid', calls=1, ticket_count=2, notification_count=1)
    b.send(p); second = b.response()
    check(buyer, order, shop, path, status='paid', calls=1, ticket_count=2, notification_count=1)
    assert second['status'] == 200 and second['body'] == first['body'] and second['replayed'] == 'true'
    check(buyer, order, shop, path, status='paid', calls=1, ticket_count=2, notification_count=1)


def test_success_replayed_after_restart(client, make_user, shop, workers):
    buyer, order, p = setup(client, make_user, shop)
    start, path = workers
    a = start(); a.send(p); first = a.response(); a.close()
    assert first['status'] == 200
    check(buyer, order, shop, path, status='paid', calls=1, ticket_count=2, notification_count=1)
    b = start(); b.send(p); second = b.response()
    assert second['status'] == 200 and second['body'] == first['body'] and second['replayed'] == 'true'
    check(buyer, order, shop, path, status='paid', calls=1, ticket_count=2, notification_count=1)


def test_concurrent_same_key_independent_processes(client, make_user, shop, workers):
    buyer, order, p = setup(client, make_user, shop)
    start, path = workers
    a, b = start(), start()
    a.send({**p, 'block': True})
    assert a.line() == 'GATE'  # первый запрос в заглушке до commit
    try:
        b.send(p)  # второй процесс начинает пока первый удерживает транзакцию
    finally:
        a.go()
    first, second = a.response(), b.response()
    check(buyer, order, shop, path, status='paid', calls=1, ticket_count=2, notification_count=1)
    assert first['status'] == 200
    assert second['status'] == 200 and second['body'] == first['body'] and second['replayed'] == 'true'
    check(buyer, order, shop, path, status='paid', calls=1, ticket_count=2, notification_count=1)


def test_same_key_different_payload_other_process(client, make_user, shop, workers):
    buyer, order, p = setup(client, make_user, shop)
    start, path = workers
    a, b = start(), start()
    a.send(p); assert a.response()['status'] == 200
    check(buyer, order, shop, path, status='paid', calls=1, ticket_count=2, notification_count=1)
    b.send({**p, 'method':'sbp'}); second = b.response()
    check(buyer, order, shop, path, status='paid', calls=1, ticket_count=2, notification_count=1)
    assert second['status'] == 422 and second['body']['code'] == 'idempotency_key_reused'
    check(buyer, order, shop, path, status='paid', calls=1, ticket_count=2, notification_count=1)


def test_rollback_503_then_new_attempt_other_process(client, make_user, shop, workers):
    buyer, order, p = setup(client, make_user, shop)
    start, path = workers
    a, b = start(), start()
    a.send({**p, 'fail':True}); first = a.response()
    assert first['status'] == 503 and first['body']['code'] == '40P01'
    check(buyer, order, shop, path, status='new', calls=1, ticket_count=0, notification_count=0)
    b.send(p); second = b.response()
    assert second['status'] == 200 and second['replayed'] is None
    check(buyer, order, shop, path, status='paid', calls=2, ticket_count=2, notification_count=1)
    a.send(p); replay = a.response()
    check(buyer, order, shop, path, status='paid', calls=2, ticket_count=2, notification_count=1)
    assert replay['status'] == 200 and replay['body'] == second['body'] and replay['replayed'] == 'true'
    check(buyer, order, shop, path, status='paid', calls=2, ticket_count=2, notification_count=1)
