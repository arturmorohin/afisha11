"""Границы хранения успешных результатов оплаты в общей БД."""
import hashlib
import uuid

from app.services import maintenance
from tests.conftest import call, db, notifications_of, scalar
from tests.helpers import pay, place, stock
from tests.test_orders import shop  # noqa: F401


def headers(buyer, key):
    return {**buyer['h'], 'Idempotency-Key': key}


def test_expired_key_can_be_reused_for_another_order_and_cleanup(client, make_user, shop):
    buyer = make_user()
    key = 'expiry-' + uuid.uuid4().hex
    h = headers(buyer, key)
    first = place(client, buyer, (shop['standard'], 2)).json()
    assert pay(client, buyer, first['id'], headers=h).status_code == 200
    key_hash = hashlib.sha256(key.encode()).hexdigest()
    assert scalar('SELECT count(*) FROM payment_idempotency WHERE user_id=%s AND key_hash=%s', buyer['id'], key_hash) == 1
    db(lambda c: c.exec_driver_sql("UPDATE payment_idempotency SET expires_at=now()-interval '1 second' WHERE user_id=%s AND key_hash=%s", (buyer['id'], key_hash)))
    second = place(client, buyer, (shop['standard'], 1)).json()
    response = pay(client, buyer, second['id'], headers=h)
    assert response.status_code == 200 and 'idempotent-replayed' not in response.headers
    assert response.json()['id'] == second['id']
    assert stock(shop['standard']) == 7 and len(notifications_of(buyer['id'], 'order_paid')) == 2
    assert scalar('SELECT count(*) FROM payment_idempotency WHERE user_id=%s AND key_hash=%s', buyer['id'], key_hash) == 1
    maintenance.purge_sessions()
    assert scalar('SELECT count(*) FROM payment_idempotency WHERE user_id=%s AND key_hash=%s', buyer['id'], key_hash) == 1
    db(lambda c: c.exec_driver_sql("UPDATE payment_idempotency SET expires_at=now()-interval '1 second' WHERE user_id=%s AND key_hash=%s", (buyer['id'], key_hash)))
    maintenance.purge_sessions()
    assert scalar('SELECT count(*) FROM payment_idempotency WHERE user_id=%s AND key_hash=%s', buyer['id'], key_hash) == 0


def test_saved_result_has_no_raw_key_or_gateway_token_and_denies_readonly(client, make_user, shop):
    buyer = make_user()
    key = 'sensitivekey-' + uuid.uuid4().hex
    token = 'tok_' + uuid.uuid4().hex
    order = place(client, buyer, (shop['standard'], 1)).json()
    assert pay(client, buyer, order['id'], token=token, headers=headers(buyer, key)).status_code == 200
    key_hash = hashlib.sha256(key.encode()).hexdigest()
    row = db(lambda c: c.exec_driver_sql('SELECT key_hash, fingerprint, response_body::text FROM payment_idempotency WHERE user_id=%s AND key_hash=%s', (buyer['id'], key_hash)).fetchone())
    assert row is not None and all(key not in str(value) and token not in str(value) for value in row)
    assert scalar("SELECT has_table_privilege('afisha_readonly', 'payment_idempotency', 'SELECT')") is False
    assert scalar("SELECT has_table_privilege('afisha_app', 'payment_idempotency', 'SELECT,INSERT,UPDATE,DELETE')") is True


def test_same_key_is_scoped_to_user(client, make_user, shop):
    one, two = make_user(), make_user()
    key = 'shared-' + uuid.uuid4().hex
    a = place(client, one, (shop['standard'], 1)).json()
    b = place(client, two, (shop['standard'], 1)).json()
    assert pay(client, one, a['id'], headers=headers(one, key)).status_code == 200
    assert pay(client, two, b['id'], headers=headers(two, key)).status_code == 200
    assert stock(shop['standard']) == 8
    assert len(notifications_of(one['id'], 'order_paid')) == len(notifications_of(two['id'], 'order_paid')) == 1
