"""Ручное воспроизведение на старом сервере eacfce2; на исправленном коде не запускать.

Файл не входит в обычный pytest (имя не test_*). См. РАЗБОР_DEADLOCK.md.
"""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from app.services import notifications, organizer, payment
from tests.conftest import call, db, notifications_of, scalar
from tests.helpers import event_row, pay, place, stock
from tests.test_organizer_events import make_published, org, venue  # noqa: F401


def test_pre_fix_deadlock(client, org, venue, make_user, make_ticket_type, monkeypatch, caplog):
    event, types = make_published(client, org, venue, make_ticket_type)
    buyer = make_user()
    order = place(client, buyer, (types['Стандарт'], 2)).json()
    reached_notification, release_payment, cancel_has_event = threading.Event(), threading.Event(), threading.Event()
    pids = {}
    charges = []
    real_notify, real_load, real_charge = notifications.notify, organizer.load_event, payment.charge

    def charge(*args, **kwargs):
        charges.append(1)
        return real_charge(*args, **kwargs)

    def notify(conn, user_id, ntype, *args, **kwargs):
        if ntype == 'order_paid' and kwargs.get('order_id') == order['id']:
            pids['pay'] = conn.exec_driver_sql('SELECT pg_backend_pid()').scalar_one()
            reached_notification.set()
            assert release_payment.wait(10)
        return real_notify(conn, user_id, ntype, *args, **kwargs)

    def load(conn, user, event_id, lock=False, what='Мероприятие'):
        result = real_load(conn, user, event_id, lock=lock, what=what)
        if lock and event_id == event['id']:
            pids.setdefault('cancel_first', conn.exec_driver_sql('SELECT pg_backend_pid()').scalar_one())
            cancel_has_event.set()
        return result

    monkeypatch.setattr(payment, 'charge', charge)
    monkeypatch.setattr(notifications, 'notify', notify)
    monkeypatch.setattr(organizer, 'load_event', load)
    caplog.set_level(logging.WARNING, logger='afisha.db')
    with ThreadPoolExecutor(max_workers=2) as pool:
        fpay = pool.submit(pay, client, buyer, order['id'])
        try:
            assert reached_notification.wait(10)
            fcancel = pool.submit(call, client, 'POST', '/organizer/events/%d/cancel' % event['id'], org)
            assert cancel_has_event.wait(10)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                blockers = db(lambda c: c.exec_driver_sql('SELECT pg_blocking_pids(%s)', (pids['cancel_first'],)).scalar_one())
                if pids['pay'] in blockers:
                    break
                time.sleep(.01)
            else:
                raise AssertionError('отмена не ожидает транзакцию оплаты')
        finally:
            release_payment.set()
        rp, rc = fpay.result(timeout=20), fcancel.result(timeout=20)
    print('pids', pids, 'pay', rp.status_code, 'cancel', rc.status_code, 'charges', len(charges))
    assert any('40P01' in r.message for r in caplog.records)
    assert rp.status_code == 200 and rc.status_code == 200 and len(charges) == 1
    assert event_row(event['id'])['status'] == 'cancelled'
    assert scalar('SELECT status::text FROM order_header WHERE id = %s', order['id']) == 'refunded'
    assert stock(types['Стандарт']) == 10
    assert len(notifications_of(buyer['id'], 'order_paid')) == 1
    assert len(notifications_of(buyer['id'], 'event_cancelled')) == 1
