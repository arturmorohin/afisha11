"""Детерминированные гонки оплаты и отмены: PostgreSQL и реальные HTTP-маршруты."""
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from sqlalchemy.exc import DBAPIError

from app.services import notifications, orders, organizer, payment
from tests.conftest import call, db, notifications_of, scalar
from tests.helpers import event_row, pay, place, stock
from tests.test_organizer_events import make_published, org, venue  # noqa: F401


def blocked_by(waiter, holder):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if holder in db(lambda c: c.exec_driver_sql('SELECT pg_blocking_pids(%s)', (waiter,)).scalar_one()):
            return
        time.sleep(.01)  # наблюдение реального ожидания в PG, не синхронизация случайной задержкой
    raise AssertionError('не зафиксировано ожидаемое ожидание блокировки')


def tickets(order_id):
    return db(lambda c: c.exec_driver_sql("SELECT t.status::text FROM ticket t JOIN order_item oi ON oi.id=t.order_item_id WHERE oi.order_id=%s ORDER BY t.id", (order_id,)).scalars().all())


@pytest.mark.parametrize('first', ['payment', 'cancellation'])
def test_payment_and_cancel_are_serialized_by_event(client, org, venue, make_user, make_ticket_type, monkeypatch, caplog, first):
    event, types = make_published(client, org, venue, make_ticket_type)
    buyer = make_user()
    order = place(client, buyer, (types['Стандарт'], 2)).json()
    release, holding, contender_started = threading.Event(), threading.Event(), threading.Event()
    pids, charges = {}, []
    real_notify, real_load, real_lock, real_charge = notifications.notify, organizer.load_event, orders._lock_order_event, payment.charge

    def charge(*args, **kwargs):
        charges.append(1)
        return real_charge(*args, **kwargs)

    def notify(conn, user_id, ntype, *args, **kwargs):
        if first == 'payment' and ntype == 'order_paid' and kwargs.get('order_id') == order['id']:
            pids['holder'] = conn.exec_driver_sql('SELECT pg_backend_pid()').scalar_one()
            holding.set()
            assert release.wait(15)
        return real_notify(conn, user_id, ntype, *args, **kwargs)

    def load(conn, user, event_id, lock=False, what='Мероприятие'):
        if lock and event_id == event['id'] and first == 'payment':
            pids['waiter'] = conn.exec_driver_sql('SELECT pg_backend_pid()').scalar_one()
            contender_started.set()
        result = real_load(conn, user, event_id, lock=lock, what=what)
        if lock and event_id == event['id'] and first == 'cancellation':
            pids['holder'] = conn.exec_driver_sql('SELECT pg_backend_pid()').scalar_one()
            holding.set()
            assert release.wait(15)
        return result

    def lock(conn, user_id, order_id, skip_locked=False):
        if order_id == order['id'] and first == 'cancellation':
            pids['waiter'] = conn.exec_driver_sql('SELECT pg_backend_pid()').scalar_one()
            contender_started.set()
        return real_lock(conn, user_id, order_id, skip_locked=skip_locked)

    monkeypatch.setattr(payment, 'charge', charge)
    monkeypatch.setattr(notifications, 'notify', notify)
    monkeypatch.setattr(organizer, 'load_event', load)
    monkeypatch.setattr(orders, '_lock_order_event', lock)
    caplog.set_level(logging.WARNING, logger='afisha.db')
    with ThreadPoolExecutor(max_workers=2) as pool:
        def pay_request():
            return pay(client, buyer, order['id'])
        def cancel_request():
            return call(client, 'POST', '/organizer/events/%d/cancel' % event['id'], org)
        first_future = pool.submit(pay_request if first == 'payment' else cancel_request)
        try:
            assert holding.wait(10)
            second_future = pool.submit(cancel_request if first == 'payment' else pay_request)
            assert contender_started.wait(10)
            blocked_by(pids['waiter'], pids['holder'])
        finally:
            release.set()
        a, b = first_future.result(timeout=20), second_future.result(timeout=20)
    rp, rc = (a, b) if first == 'payment' else (b, a)
    assert not any('40P01' in r.message for r in caplog.records)
    assert rc.status_code == 200, rc.text
    assert rp.status_code == (200 if first == 'payment' else 409), rp.text
    assert len(charges) == (1 if first == 'payment' else 0)
    assert event_row(event['id'])['status'] == 'cancelled'
    assert scalar('SELECT status::text FROM order_header WHERE id = %s', order['id']) == ('refunded' if first == 'payment' else 'cancelled')
    assert stock(types['Стандарт']) == 10
    assert tickets(order['id']) == (['cancelled', 'cancelled'] if first == 'payment' else [])
    assert len(notifications_of(buyer['id'], 'order_paid')) == (1 if first == 'payment' else 0)
    assert len(notifications_of(buyer['id'], 'event_cancelled')) == 1
    again = call(client, 'POST', '/organizer/events/%d/cancel' % event['id'], org)
    assert again.status_code == 200 and again.json()['orders_cancelled'] == 0 and again.json()['orders_refunded'] == 0
    assert pay(client, buyer, order['id']).status_code == 409
    assert stock(types['Стандарт']) == 10 and len(notifications_of(buyer['id'], 'event_cancelled')) == 1


def test_payment_does_not_retry_after_deadlock_and_rolls_back(client, org, venue, make_user, make_ticket_type, monkeypatch):
    event, types = make_published(client, org, venue, make_ticket_type)
    buyer = make_user()
    order = place(client, buyer, (types['Стандарт'], 2)).json()
    actual_notify, actual_charge = notifications.notify, payment.charge
    charges = []
    def charge(*args, **kwargs):
        charges.append(1)
        return actual_charge(*args, **kwargs)
    def fail(conn, user_id, ntype, *args, **kwargs):
        if ntype == 'order_paid':
            raise DBAPIError('INSERT notification', {}, psycopg.errors.DeadlockDetected('test'))
        return actual_notify(conn, user_id, ntype, *args, **kwargs)
    monkeypatch.setattr(payment, 'charge', charge)
    monkeypatch.setattr(notifications, 'notify', fail)
    headers = {**buyer['h'], 'Idempotency-Key': 'pay-deadlock-' + uuid.uuid4().hex}
    response = pay(client, buyer, order['id'], headers=headers)
    assert response.status_code == 503 and response.json()['code'] == '40P01'
    assert len(charges) == 1
    assert scalar('SELECT status::text FROM order_header WHERE id = %s', order['id']) == 'new'
    assert stock(types['Стандарт']) == 8 and tickets(order['id']) == []
    assert notifications_of(buyer['id'], 'order_paid') == []
    monkeypatch.setattr(notifications, 'notify', actual_notify)
    successful = pay(client, buyer, order['id'], headers=headers)
    assert successful.status_code == 200 and 'idempotent-replayed' not in successful.headers
    assert len(charges) == 2 and len(tickets(order['id'])) == 2
    assert len(notifications_of(buyer['id'], 'order_paid')) == 1 and stock(types['Стандарт']) == 8
    replay = pay(client, buyer, order['id'], headers=headers)
    assert replay.status_code == 200 and replay.json() == successful.json()
    assert replay.headers['idempotent-replayed'] == 'true'
    assert len(charges) == 2 and len(tickets(order['id'])) == 2
    assert len(notifications_of(buyer['id'], 'order_paid')) == 1 and stock(types['Стандарт']) == 8


def test_retry_cancellation_rolls_back_whole_cascade(client, org, venue, make_user, make_ticket_type, monkeypatch, caplog):
    event, types = make_published(client, org, venue, make_ticket_type)
    buyer = make_user()
    order = place(client, buyer, (types['Стандарт'], 2)).json()
    assert pay(client, buyer, order['id']).status_code == 200
    original = organizer._cancel_numbers
    calls = []
    def fail_after_cascade(conn, event_id):
        result = original(conn, event_id)
        calls.append(1)
        if len(calls) == 2:
            # Триггер уже изменил заказ, билеты, остатки и уведомления, но commit ещё не был выполнен.
            raise DBAPIError('cancel', {}, psycopg.errors.DeadlockDetected('test'))
        return result
    monkeypatch.setattr(organizer, '_cancel_numbers', fail_after_cascade)
    caplog.set_level(logging.WARNING, logger='afisha.db')
    response = call(client, 'POST', '/organizer/events/%d/cancel' % event['id'], org)
    assert response.status_code == 200 and response.json()['orders_refunded'] == 1
    assert len(calls) == 4 and sum('40P01' in r.message for r in caplog.records) == 1
    assert stock(types['Стандарт']) == 10 and tickets(order['id']) == ['cancelled', 'cancelled']
    assert scalar('SELECT status::text FROM order_header WHERE id = %s', order['id']) == 'refunded'
    assert len(notifications_of(buyer['id'], 'order_paid')) == 1
    assert len(notifications_of(buyer['id'], 'event_cancelled')) == 1
    assert call(client, 'POST', '/organizer/events/%d/cancel' % event['id'], org).status_code == 200
    assert stock(types['Стандарт']) == 10 and len(notifications_of(buyer['id'], 'event_cancelled')) == 1


def test_expiration_skips_event_held_by_cancellation(client, org, venue, make_user, make_ticket_type, monkeypatch):
    event, types = make_published(client, org, venue, make_ticket_type)
    buyer = make_user()
    order = place(client, buyer, (types['Стандарт'], 2)).json()
    db(lambda c: c.exec_driver_sql("UPDATE order_header SET expires_at = now() - interval '1 minute' WHERE id = %s", (order['id'],)))
    holding, release = threading.Event(), threading.Event()
    original = organizer.load_event
    def load(conn, user, event_id, lock=False, what='Мероприятие'):
        result = original(conn, user, event_id, lock=lock, what=what)
        if lock and event_id == event['id']:
            holding.set()
            assert release.wait(15)
        return result
    monkeypatch.setattr(organizer, 'load_event', load)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(call, client, 'POST', '/organizer/events/%d/cancel' % event['id'], org)
        try:
            assert holding.wait(10)
            # Запуск обработчика по конкретному limit нельзя гарантировать при других просроченных заказах.
            db(lambda c: orders.expire_orders(c, limit=10000))
            assert scalar('SELECT status::text FROM order_header WHERE id = %s', order['id']) == 'new'
        finally:
            release.set()
        assert future.result(timeout=20).status_code == 200
    assert scalar('SELECT status::text FROM order_header WHERE id = %s', order['id']) == 'cancelled'
    assert stock(types['Стандарт']) == 10
    assert len(notifications_of(buyer['id'], 'event_cancelled')) == 1
    assert notifications_of(buyer['id'], 'order_expired') == []


def test_user_refund_before_event_cancel_keeps_single_refund(client, org, venue, make_user, make_ticket_type, monkeypatch):
    event, types = make_published(client, org, venue, make_ticket_type)
    buyer = make_user()
    order = place(client, buyer, (types['Стандарт'], 2)).json()
    assert pay(client, buyer, order['id']).status_code == 200
    holding, release, contender = threading.Event(), threading.Event(), threading.Event()
    pids = {}
    original_stock, original_load = orders._restore_stock, organizer.load_event
    def restore(conn, order_id):
        if order_id == order['id']:
            pids['holder'] = conn.exec_driver_sql('SELECT pg_backend_pid()').scalar_one()
            holding.set()
            assert release.wait(15)
        return original_stock(conn, order_id)
    def load(conn, user, event_id, lock=False, what='Мероприятие'):
        if lock and event_id == event['id']:
            pids['waiter'] = conn.exec_driver_sql('SELECT pg_backend_pid()').scalar_one()
            contender.set()
        return original_load(conn, user, event_id, lock=lock, what=what)
    monkeypatch.setattr(orders, '_restore_stock', restore)
    monkeypatch.setattr(organizer, 'load_event', load)
    with ThreadPoolExecutor(max_workers=2) as pool:
        refund = pool.submit(call, client, 'POST', '/orders/%d/cancel' % order['id'], buyer)
        try:
            assert holding.wait(10)
            cancel = pool.submit(call, client, 'POST', '/organizer/events/%d/cancel' % event['id'], org)
            assert contender.wait(10)
            blocked_by(pids['waiter'], pids['holder'])
        finally:
            release.set()
        assert refund.result(timeout=20).status_code == 200
        response = cancel.result(timeout=20)
    assert response.status_code == 200 and response.json()['orders_refunded'] == 0
    assert scalar('SELECT status::text FROM order_header WHERE id = %s', order['id']) == 'refunded'
    assert stock(types['Стандарт']) == 10 and tickets(order['id']) == ['cancelled', 'cancelled']
    assert len(notifications_of(buyer['id'], 'order_paid')) == 2  # оплата и уведомление о возврате
    assert notifications_of(buyer['id'], 'event_cancelled') == []
    assert call(client, 'POST', '/orders/%d/cancel' % order['id'], buyer).status_code == 409
    assert stock(types['Стандарт']) == 10 and len(notifications_of(buyer['id'], 'order_paid')) == 2
