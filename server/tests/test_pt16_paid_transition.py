"""ПТ-16: запрещённый SQL-переход оплаченного заказа из paid в new."""
import uuid

import pytest
from sqlalchemy.exc import DBAPIError

from app.core.context import get_settings
from app.services import payment
from tests.conftest import db
from tests.helpers import pay, place


def snapshot(order_id, buyer_id, event_id):
    """Полные строки проверяемых сущностей до и после отклонённого UPDATE."""
    def read(c):
        order = c.exec_driver_sql(
            'SELECT to_jsonb(o) FROM order_header o WHERE o.id = %s', (order_id,)
        ).scalar_one()
        items = c.exec_driver_sql(
            'SELECT to_jsonb(i) FROM order_item i WHERE i.order_id = %s ORDER BY i.id', (order_id,)
        ).scalars().all()
        tickets = c.exec_driver_sql("""
            SELECT to_jsonb(t) FROM ticket t JOIN order_item i ON i.id = t.order_item_id
            WHERE i.order_id = %s ORDER BY t.id
        """, (order_id,)).scalars().all()
        stock = c.exec_driver_sql(
            'SELECT to_jsonb(t) FROM ticket_type t WHERE t.event_id = %s ORDER BY t.id', (event_id,)
        ).scalars().all()
        payments = c.exec_driver_sql(
            'SELECT to_jsonb(p) FROM payment_idempotency p WHERE p.user_id = %s ORDER BY p.key_hash', (buyer_id,)
        ).scalars().all()
        notices = c.exec_driver_sql(
            'SELECT to_jsonb(n) FROM notification n WHERE n.user_id = %s ORDER BY n.id', (buyer_id,)
        ).scalars().all()
        return dict(order=order, items=items, tickets=tickets, stock=stock, payments=payments, notices=notices)
    return db(read)


def test_pt16_paid_to_new_is_rejected_without_side_effects(
    client, make_user, make_venue, make_event, make_ticket_type, monkeypatch,
):
    assert get_settings().payment_mode == 'stub'
    monkeypatch.setattr(payment, '_gateway', payment.StubGateway())
    buyer = make_user()
    organizer = make_user('organizer')
    venue = make_venue()
    event = make_event(organizer['id'], venue['id'], start_in_hours=24 * 7)
    standard = make_ticket_type(event, 'Стандарт', price=1500, quantity_total=10)
    vip = make_ticket_type(event, 'VIP', price=3000, quantity_total=4)

    created = place(client, buyer, (standard, 1), (vip, 2))
    assert created.status_code == 201, created.text
    order_id = created.json()['id']
    assert created.json()['status'] == 'new'
    headers = {**buyer['h'], 'Idempotency-Key': 'pt16-' + uuid.uuid4().hex}
    paid = pay(client, buyer, order_id, headers=headers)
    assert paid.status_code == 200, paid.text
    assert paid.json()['status'] == 'paid'

    before = snapshot(order_id, buyer['id'], event)
    assert before['order']['status'] == 'paid'
    assert before['order']['payment_method'] == 'card' and before['order']['paid_at']
    assert len(before['items']) == 2
    assert len(before['tickets']) == 3 and all(t['status'] == 'valid' for t in before['tickets'])
    assert {t['id']: t['quantity_available'] for t in before['stock']} == {standard: 9, vip: 2}
    assert len(before['payments']) == 1 and before['payments'][0]['status_code'] == 200
    assert len([n for n in before['notices'] if n['notification_type'] == 'order_paid' and n['order_id'] == order_id]) == 1

    # ПТ-16 требует именно SQLSTATE UA010, а не ожидаемый API-код HTTP.
    with pytest.raises(DBAPIError) as exc:
        db(lambda c: c.exec_driver_sql("UPDATE order_header SET status='new' WHERE id=%s", (order_id,)))
    assert getattr(exc.value.orig, 'sqlstate', None) == 'UA010'

    # В новой транзакции сравниваем полные строки, а не только количества.
    assert snapshot(order_id, buyer['id'], event) == before
