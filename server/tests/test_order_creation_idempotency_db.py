"""TTL, ACL и границы ключа создания заказа в общей БД."""
import hashlib
import uuid

from app.services import maintenance
from tests.conftest import db, scalar, notifications_of
from tests.helpers import pay, place, stock
from tests.test_orders import shop  # noqa: F401


def h(user, key):
    return {**user['h'], 'Idempotency-Key': key}


def test_expiry_reuse_cleanup_and_snapshot(client, make_user, shop):
    buyer = make_user(); key = 'ttl-order-' + uuid.uuid4().hex
    first = place(client, buyer, (shop['standard'], 2), headers=h(buyer, key))
    assert first.status_code == 201
    digest = hashlib.sha256(key.encode()).hexdigest()
    row = db(lambda c: c.exec_driver_sql("SELECT extract(epoch FROM (expires_at - clock_timestamp())), key_hash, fingerprint, response_body::text FROM order_creation_idempotency WHERE user_id=%s AND key_hash=%s", (buyer['id'], digest)).fetchone())
    assert 86390 < row[0] <= 86400
    assert all(key not in str(v) for v in row)
    assert scalar("SELECT has_table_privilege('afisha_readonly','order_creation_idempotency','SELECT')") is False
    assert scalar("SELECT has_table_privilege('afisha_app','order_creation_idempotency','SELECT,INSERT,UPDATE,DELETE')") is True
    maintenance.purge_sessions()
    assert scalar('SELECT count(*) FROM order_creation_idempotency WHERE user_id=%s AND key_hash=%s', buyer['id'], digest) == 1
    # Даже после оплаты replay — исходный снимок создания, а не текущее состояние заказа.
    paid = pay(client, buyer, first.json()['id'], headers=h(buyer, key))
    assert paid.status_code == 200
    again = place(client, buyer, (shop['standard'], 2), headers=h(buyer, key))
    assert again.status_code == 201 and again.json() == first.json()
    assert again.headers['location'] == first.headers['location'] and again.headers['idempotent-replayed'] == 'true'
    assert stock(shop['standard']) == 8 and len(notifications_of(buyer['id'], 'order_paid')) == 1
    db(lambda c: c.exec_driver_sql("UPDATE order_creation_idempotency SET expires_at=now()-interval '1 second' WHERE user_id=%s AND key_hash=%s", (buyer['id'], digest)))
    second = place(client, buyer, (shop['standard'], 1), headers=h(buyer, key))
    assert second.status_code == 201 and second.json()['id'] != first.json()['id']
    assert 'idempotent-replayed' not in second.headers and stock(shop['standard']) == 7
    assert scalar('SELECT count(*) FROM order_creation_idempotency WHERE user_id=%s AND key_hash=%s', buyer['id'], digest) == 1
    db(lambda c: c.exec_driver_sql("UPDATE order_creation_idempotency SET expires_at=now()-interval '1 second' WHERE user_id=%s AND key_hash=%s", (buyer['id'], digest)))
    maintenance.purge_sessions()
    assert scalar('SELECT count(*) FROM order_creation_idempotency WHERE user_id=%s AND key_hash=%s', buyer['id'], digest) == 0


def test_same_key_different_users_and_operations(client, make_user, shop):
    one, two = make_user(), make_user(); key = 'scope-order-' + uuid.uuid4().hex
    a = place(client, one, (shop['standard'], 2), headers=h(one, key))
    b = place(client, two, (shop['standard'], 1), headers=h(two, key))
    assert a.status_code == b.status_code == 201 and a.json()['id'] != b.json()['id']
    assert 'idempotent-replayed' not in b.headers and stock(shop['standard']) == 7
    again = place(client, two, (shop['standard'], 1), headers=h(two, key))
    assert again.json() == b.json() and again.headers['idempotent-replayed'] == 'true'
    assert pay(client, one, a.json()['id'], headers=h(one, key)).status_code == 200
    assert scalar('SELECT count(*) FROM order_creation_idempotency WHERE key_hash=%s', hashlib.sha256(key.encode()).hexdigest()) == 2
    assert scalar('SELECT count(*) FROM payment_idempotency WHERE key_hash=%s', hashlib.sha256(key.encode()).hexdigest()) == 1
    assert scalar('SELECT count(*) FROM order_header WHERE user_id IN (%s,%s)', one['id'], two['id']) == 2
    assert stock(shop['standard']) == 7


def test_cleanup_is_bounded_and_skips_locked(client, make_user):
    from app.db import session
    buyer = make_user()
    db(lambda c: c.exec_driver_sql("""INSERT INTO order_creation_idempotency (user_id,key_hash,fingerprint,expires_at)
        SELECT %s, md5(n::text)||md5(n::text), repeat('f',64), now()-interval '1 day'
        FROM generate_series(1,1001) n""", (buyer['id'],)))
    with session.get_engine().connect() as conn:
        with conn.begin():
            locked = conn.exec_driver_sql("SELECT key_hash FROM order_creation_idempotency WHERE user_id=%s ORDER BY key_hash LIMIT 1 FOR UPDATE", (buyer['id'],)).scalar_one()
            maintenance.purge_sessions()
            remaining = scalar('SELECT count(*) FROM order_creation_idempotency WHERE user_id=%s', buyer['id'])
            assert 1 <= remaining < 1001
            assert scalar('SELECT count(*) FROM order_creation_idempotency WHERE user_id=%s AND key_hash=%s', buyer['id'], locked) == 1
            # За проход удаляется не больше 1000.
            assert 1001 - remaining <= 1000
    maintenance.purge_sessions()
    assert scalar('SELECT count(*) FROM order_creation_idempotency WHERE user_id=%s', buyer['id']) == 0
