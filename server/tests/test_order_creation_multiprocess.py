"""Идемпотентность создания: независимые Python-процессы и общая настоящая PostgreSQL."""
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
import uuid

import pytest

from tests.conftest import db, scalar
from tests.helpers import stock
from tests.test_orders import shop  # noqa: F401

CHILD = r'''
import json, sys
from sqlalchemy import event
from fastapi.testclient import TestClient
from app.main import create_app
from app.services import orders
from app.core.errors import ApiError, HTTP_TITLES
from app.db import session

original = orders.create_order
control = {}
def create(conn, *args, **kwargs):
    result = original(conn, *args, **kwargs)
    if control.get('block'):
        print('GATE %d' % conn.connection.driver_connection.info.backend_pid, flush=True)
        assert sys.stdin.readline().strip() == 'GO'
    if control.get('fail'):
        raise ApiError(503, 'injected_rollback', HTTP_TITLES[503], 'injected')
    return result
orders.create_order = create
with TestClient(create_app()) as client:
    @event.listens_for(session.get_engine(), 'before_cursor_execute')
    def observe(conn, cursor, statement, params, context, executemany):
        if control.get('observe') and not control.get('observed') and (
            'INSERT INTO order_creation_idempotency' in statement or
            ('FROM ticket_type WHERE id = ANY' in statement and 'FOR UPDATE' in statement)
        ):
            control['observed'] = True
            print('CONTENDING %d' % conn.connection.driver_connection.info.backend_pid, flush=True)
    print('READY', flush=True)
    for line in sys.stdin:
        control = json.loads(line)
        print('STARTED', flush=True)
        r = client.post('/api/v1/orders', headers={'Authorization': 'Bearer ' + control['access'],
                        'Idempotency-Key': control['key']},
                        json={'items': [{'ticket_type_id': control['type'], 'quantity': control.get('quantity', 2)}]})
        print(json.dumps({'status': r.status_code, 'body': r.json(), 'replayed': r.headers.get('idempotent-replayed'),
                          'location': r.headers.get('location')}), flush=True)
'''


class Process:
    def __init__(self):
        self.p = subprocess.Popen([sys.executable, '-u', '-c', CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, env=os.environ.copy())
        self.lines = queue.Queue()
        def read():
            for line in self.p.stdout:
                self.lines.put(line.strip())
            self.lines.put('EOF')
        threading.Thread(target=read, daemon=True).start()
        assert self.line() == 'READY'

    def line(self):
        return self.lines.get(timeout=40)

    def send(self, payload):
        self.p.stdin.write(json.dumps(payload) + '\n'); self.p.stdin.flush()
        assert self.line() == 'STARTED'

    def response(self):
        result = json.loads(self.line())
        print('RESPONSE', {'status': result['status'], 'replayed': result['replayed'], 'location': result['location'], 'code': result['body'].get('code')})
        return result

    def go(self):
        self.p.stdin.write('GO\n'); self.p.stdin.flush()

    def close(self):
        if self.p.poll() is None:
            self.p.stdin.close()
            try:
                self.p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.p.kill(); self.p.wait()
        self.p.stdout.close()


@pytest.fixture
def workers():
    processes = []
    def start():
        p = Process(); processes.append(p); return p
    yield start
    for p in processes:
        p.close()


def setup(make_user, shop):
    buyer = make_user()
    return buyer, {'access': buyer['access'], 'type': shop['standard'], 'key': 'order-mp-' + uuid.uuid4().hex}


def check(buyer, shop, count, reserved):
    rows = db(lambda c: c.exec_driver_sql('''SELECT o.id, o.status::text, oi.quantity
        FROM order_header o JOIN order_item oi ON oi.order_id=o.id
        WHERE o.user_id=%s AND oi.ticket_type_id=%s ORDER BY o.id''', (buyer['id'], shop['standard'])).fetchall())
    print('STATE', {'orders': [tuple(r) for r in rows], 'stock': stock(shop['standard']),
                    'tickets': scalar('SELECT count(*) FROM ticket t JOIN order_item i ON i.id=t.order_item_id JOIN order_header o ON o.id=i.order_id WHERE o.user_id=%s', buyer['id']),
                    'notifications': scalar('SELECT count(*) FROM notification WHERE user_id=%s', buyer['id'])})
    assert len(rows) == count and all(r[1] == 'new' and r[2] == 2 for r in rows), rows
    assert scalar('SELECT count(*) FROM order_header WHERE user_id=%s', buyer['id']) == count
    assert scalar('SELECT count(*) FROM ticket t JOIN order_item i ON i.id=t.order_item_id JOIN order_header o ON o.id=i.order_id WHERE o.user_id=%s', buyer['id']) == 0
    assert scalar('SELECT count(*) FROM notification WHERE user_id=%s', buyer['id']) == 0
    assert stock(shop['standard']) == 10 - reserved


def replay(first, second):
    assert first['status'] == 201 and first['location'] == '/api/v1/orders/%d' % first['body']['id']
    assert second['status'] == 201 and second['body'] == first['body']
    assert second['location'] == first['location'] and second['replayed'] == 'true'


def test_other_process(make_user, shop, workers):
    buyer, p = setup(make_user, shop); a, b = workers(), workers()
    a.send(p); first = a.response(); check(buyer, shop, 1, 2)
    b.send(p); second = b.response()
    check(buyer, shop, 1, 2); replay(first, second)


def test_restart(make_user, shop, workers):
    buyer, p = setup(make_user, shop); a = workers()
    a.send(p); first = a.response(); a.close(); check(buyer, shop, 1, 2)
    b = workers(); b.send(p); second = b.response()
    check(buyer, shop, 1, 2); replay(first, second)


def test_concurrent(make_user, shop, workers):
    buyer, p = setup(make_user, shop); a, b = workers(), workers()
    a.send({**p, 'block': True}); gate = a.line(); assert gate.startswith('GATE '), gate
    holder = int(gate.split()[1])
    try:
        b.send({**p, 'observe': True}); message = b.line(); assert message.startswith('CONTENDING '), message
        waiter = int(message.split()[1]); deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if holder in db(lambda c: c.exec_driver_sql('SELECT pg_blocking_pids(%s)', (waiter,)).scalar_one()):
                break
            time.sleep(.01)
        else:
            raise AssertionError('нет ожидания на транзакцию первого запроса')
        check(buyer, shop, 0, 0)
    finally:
        a.go()
    first, second = a.response(), b.response()
    check(buyer, shop, 1, 2); replay(first, second)


def test_changed_payload(make_user, shop, workers):
    buyer, p = setup(make_user, shop); a, b = workers(), workers()
    a.send(p); first = a.response(); assert first['status'] == 201; check(buyer, shop, 1, 2)
    b.send({**p, 'quantity': 1}); second = b.response()
    check(buyer, shop, 1, 2)
    assert second['status'] == 422 and second['body']['code'] == 'idempotency_key_reused'


def test_rollback_then_new_attempt(make_user, shop, workers):
    buyer, p = setup(make_user, shop); a, b = workers(), workers()
    a.send({**p, 'fail': True}); failure = a.response()
    assert failure['status'] == 503 and failure['body']['code'] == 'injected_rollback'
    check(buyer, shop, 0, 0)
    assert scalar('SELECT count(*) FROM order_creation_idempotency WHERE user_id=%s AND key_hash=%s', buyer['id'], hashlib.sha256(p['key'].encode()).hexdigest()) == 0
    b.send(p); first = b.response(); assert first['status'] == 201 and first['replayed'] is None
    check(buyer, shop, 1, 2)
    a.send(p); second = a.response(); check(buyer, shop, 1, 2); replay(first, second)


def test_concurrent_first_rolls_back(make_user, shop, workers):
    buyer, p = setup(make_user, shop); a, b = workers(), workers()
    a.send({**p, 'block': True, 'fail': True}); gate = a.line(); assert gate.startswith('GATE ')
    holder = int(gate.split()[1])
    try:
        b.send({**p, 'observe': True}); message = b.line(); assert message.startswith('CONTENDING ')
        waiter = int(message.split()[1]); deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if holder in db(lambda c: c.exec_driver_sql('SELECT pg_blocking_pids(%s)', (waiter,)).scalar_one()):
                break
            time.sleep(.01)
        else:
            raise AssertionError('второй запрос не ждёт первый')
        check(buyer, shop, 0, 0)
    finally:
        a.go()
    first, second = a.response(), b.response()
    assert first['status'] == 503 and second['status'] == 201 and second['replayed'] is None
    check(buyer, shop, 1, 2)
    a.send(p); replay(second, a.response()); check(buyer, shop, 1, 2)
