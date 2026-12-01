"""F38: действия с очередью через реальную основную схему и её триггеры."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from app.core.context import get_context
from app.db.session import get_engine
from app.jobs import maintenance as maintenance_job
from app.services import audit, sync_queue
from tests.conftest import call, db, notifications_of, scalar
from tests.sync_support import op, push_one, stored


@pytest.fixture
def conflict_event(client, admin, make_user, make_event, make_venue):
    owner = make_user('organizer')
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET notification_prefs = notification_prefs || '{\"system\": true}'::jsonb WHERE id = %s", (owner['id'],)))
    eid = make_event(owner['id'], make_venue()['id'], status='draft', description='Исходное описание события')
    db(lambda c: c.exec_driver_sql('UPDATE event SET description = %s WHERE id = %s',
                                  ('Серверное описание события', eid)), user_id=admin['id'])
    item = op('event', 'update', {'description': 'Клиентское описание события'}, eid, ago=10)
    result = push_one(client, owner, item)
    assert result['status'] == 'conflict', result
    return owner, eid, item, result['operation_id']


def act(client, admin, oid, action, **kwargs):
    return call(client, 'POST', '/admin/sync/operations/%s/%s' % (oid, action), admin, **kwargs)


def failed(client, user):
    item = op('favorite', 'insert', {'event_id': 999999999, 'password': 'hidden-token-secret'})
    res = push_one(client, user, item)
    assert res['status'] == 'failed'
    return item, res['operation_id']


def test_auth_ip_and_validation(client, admin, make_user, monkeypatch):
    paths = [('resolve', {'resolution': 'server_wins'}), ('retry', None), ('discard', None)]
    for action, body in paths:
        kw = {'json': body} if body is not None else {}
        assert act(client, None, 999999, action, **kw).status_code == 401
        for role in ('user', 'organizer', 'moderator'):
            assert act(client, make_user(role), 999999, action, **kw).status_code == 403
        assert act(client, make_user('admin', two_factor=False), 999999, action, **kw).json()['code'] == 'two_factor_setup_required'
        assert act(client, admin, 999999999, action, **kw).status_code == 404
    for body in ({}, {'resolution': 'manual'}, {'resolution': 'server_wins', 'secret': 'x'}):
        assert act(client, admin, 1, 'resolve', json=body).status_code == 422
    ctx = get_context()
    monkeypatch.setattr(ctx, 'settings', replace(ctx.settings, trust_proxy=True, admin_allowed_ips=['10.0.0.0/8']))
    for action, body in paths:
        kw = {'json': body} if body is not None else {}
        r = act(client, admin, 1, action, headers={**admin['h'], 'X-Forwarded-For': '203.0.113.5'}, **kw)
        assert r.status_code == 403 and r.json()['code'] == 'ip_not_allowed'


@pytest.mark.parametrize('decision,expected,description', [('server_wins', 'discarded', 'Серверное описание события'),
                                                            ('client_wins', 'applied', 'Клиентское описание события')])
def test_conflict_resolution_and_exact_once_audit_notification(client, admin, conflict_event, decision, expected, description):
    owner, eid, item, oid = conflict_event
    r = act(client, admin, oid, 'resolve', json={'resolution': decision})
    assert r.status_code == 200, r.text
    assert r.json() == {'id': oid, 'status': expected, 'conflict_resolution': decision, 'duplicate': False}
    assert scalar('SELECT description FROM event WHERE id = %s', eid) == description
    assert stored(item['client_uuid'])['status'] == expected
    assert len(notifications_of(owner['id'], 'system')) == 1
    rows = db(lambda c: c.exec_driver_sql("SELECT user_id, old_values, new_values FROM audit_log WHERE entity_type='sync_operation' AND entity_id=%s", (oid,)).fetchall())
    assert len(rows) == 1 and rows[0][0] == admin['id']
    assert rows[0][1] == {'status': 'conflict'} and rows[0][2]['resolution'] == decision
    again = act(client, admin, oid, 'resolve', json={'resolution': decision})
    assert again.status_code == 200 and again.json()['duplicate'] is True
    assert len(notifications_of(owner['id'], 'system')) == 1
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type='sync_operation' AND entity_id=%s", oid) == 1
    wrong = 'server_wins' if decision == 'client_wins' else 'client_wins'
    assert act(client, admin, oid, 'resolve', json={'resolution': wrong}).status_code == 409
    if decision == 'client_wins':
        assert scalar("SELECT user_id FROM audit_log WHERE entity_type='event' AND entity_id=%s AND new_values->>'description' = %s ORDER BY id DESC LIMIT 1", eid, description) == owner['id']


def test_failed_retry_discard_and_reprocessing(client, admin, make_user):
    user = make_user()
    item, oid = failed(client, user)
    assert act(client, admin, oid, 'resolve', json={'resolution': 'client_wins'}).status_code == 409
    assert act(client, admin, oid, 'retry').json()['status'] == 'pending'
    assert act(client, admin, oid, 'retry').json()['duplicate'] is True
    assert act(client, admin, oid, 'discard').status_code == 409
    # Операция всё ещё ошибочна; worker соблюдает переход pending -> failed.
    with get_engine().connect() as conn, conn.begin():
        conn.exec_driver_sql("SELECT id FROM sync_operation WHERE status='pending' AND id <> %s FOR UPDATE", (oid,)).fetchall()
        assert sync_queue.process_pending(limit=1) == 1
    assert stored(item['client_uuid'])['status'] == 'failed'
    assert act(client, admin, oid, 'discard').json()['status'] == 'discarded'
    assert act(client, admin, oid, 'discard').json()['duplicate'] is True
    assert act(client, admin, oid, 'retry').status_code == 409
    audit_data = db(lambda c: c.exec_driver_sql("SELECT new_values::text FROM audit_log WHERE entity_type='sync_operation' AND entity_id=%s", (oid,)).fetchall())
    assert len(audit_data) == 2 and all('hidden-token-secret' not in row[0] for row in audit_data)


@pytest.mark.parametrize('change', ['blocked', 'role', 'password'])
def test_client_wins_rechecks_author(client, admin, conflict_event, change):
    owner, eid, item, oid = conflict_event
    sql = {'blocked': "UPDATE user_account SET is_active=false WHERE id=%s",
           'role': "UPDATE user_account SET role_id=(SELECT id FROM user_role WHERE code='user') WHERE id=%s",
           'password': "UPDATE user_account SET must_change_password=true WHERE id=%s"}[change]
    db(lambda c: c.exec_driver_sql(sql, (owner['id'],)))
    r = act(client, admin, oid, 'resolve', json={'resolution': 'client_wins'})
    assert r.status_code == 409, r.text
    assert stored(item['client_uuid'])['status'] == 'conflict'
    assert scalar('SELECT description FROM event WHERE id=%s', eid) == 'Серверное описание события'
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type='sync_operation' AND entity_id=%s", oid) == 0


def test_client_wins_business_validation_and_future_clock(client, admin, conflict_event):
    owner, eid, item, oid = conflict_event
    db(lambda c: c.exec_driver_sql("UPDATE sync_operation SET payload = payload || '{\"description\":\"x\"}'::jsonb WHERE id=%s", (oid,)))
    assert act(client, admin, oid, 'resolve', json={'resolution': 'client_wins'}).status_code == 409
    assert stored(item['client_uuid'])['status'] == 'conflict'
    db(lambda c: c.exec_driver_sql("UPDATE sync_operation SET payload = payload || '{\"description\":\"Достаточное описание события\"}'::jsonb, client_updated_at = now() + interval '1 day' WHERE id=%s", (oid,)))
    assert act(client, admin, oid, 'resolve', json={'resolution': 'client_wins'}).status_code == 409
    assert scalar('SELECT description FROM event WHERE id=%s', eid) == 'Серверное описание события'


def test_parallel_different_conflict_decisions_one_wins(client, admin, conflict_event):
    owner, eid, item, oid = conflict_event
    barrier = threading.Barrier(2)
    def work(decision):
        barrier.wait(timeout=10)
        return act(client, admin, oid, 'resolve', json={'resolution': decision})
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(work, ['server_wins', 'client_wins']))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type='sync_operation' AND entity_id=%s", oid) == 1
    assert len(notifications_of(owner['id'], 'system')) == 1


def test_audit_failure_rolls_back_resolution(client, admin, conflict_event, monkeypatch):
    owner, eid, item, oid = conflict_event
    monkeypatch.setattr(audit, 'write', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('audit failed')))
    with pytest.raises(RuntimeError, match='audit failed'):
        act(client, admin, oid, 'resolve', json={'resolution': 'client_wins'})
    assert stored(item['client_uuid'])['status'] == 'conflict'
    assert scalar('SELECT description FROM event WHERE id=%s', eid) == 'Серверное описание события'


def test_scheduler_processes_pending_even_when_external_tick_fails(monkeypatch):
    seen = []
    monkeypatch.setattr(maintenance_job.external_sync, 'auto_tick', lambda: (_ for _ in ()).throw(RuntimeError('offline')))
    monkeypatch.setattr(sync_queue, 'process_pending', lambda: seen.append(True))
    maintenance_job.tick_sync()
    assert seen == [True]


def test_resolution_respects_disabled_system_notifications(client, admin, conflict_event):
    owner, eid, item, oid = conflict_event
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET notification_prefs = notification_prefs || '{\"system\": false}'::jsonb WHERE id = %s", (owner['id'],)))
    assert act(client, admin, oid, 'resolve', json={'resolution': 'server_wins'}).status_code == 200
    assert notifications_of(owner['id'], 'system') == []
    assert stored(item['client_uuid'])['status'] == 'discarded'


def test_client_wins_cannot_delete_event_with_active_orders(client, admin, make_user, make_event, make_venue, make_ticket_type):
    from tests.conftest import buy_ticket
    owner = make_user('organizer')
    event = make_event(owner['id'], make_venue()['id'], status='published')
    db(lambda c: c.exec_driver_sql('UPDATE event SET description=%s WHERE id=%s', ('Описание изменено на сервере', event)), user_id=admin['id'])
    item = op('event', 'delete', {}, event, ago=10)
    result = push_one(client, owner, item)
    assert result['status'] == 'conflict'
    ticket = make_ticket_type(event)
    buy_ticket(make_user()['id'], ticket, status='paid')
    r = act(client, admin, result['operation_id'], 'resolve', json={'resolution': 'client_wins'})
    assert r.status_code == 409
    assert stored(item['client_uuid'])['status'] == 'conflict'
    assert scalar('SELECT deleted_at IS NULL FROM event WHERE id=%s', event)


def test_concurrent_retry_and_discard_only_one_transition(client, admin, make_user):
    item, oid = failed(client, make_user())
    barrier = threading.Barrier(2)
    def work(action):
        barrier.wait(timeout=10)
        return act(client, admin, oid, action)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(work, ['retry', 'discard']))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type='sync_operation' AND entity_id=%s", oid) == 1
    assert stored(item['client_uuid'])['status'] in ('pending', 'discarded')


def test_path_id_requires_positive_integer(client, admin):
    for action in ('resolve', 'retry', 'discard'):
        kw = {'json': {'resolution': 'server_wins'}} if action == 'resolve' else {}
        assert act(client, admin, 0, action, **kw).status_code == 422


def test_optional_comment_reaches_author_not_audit_and_known_secret_masked(client, admin, conflict_event):
    owner, eid, item, oid = conflict_event
    r = act(client, admin, oid, 'resolve', json={'resolution': 'server_wins', 'comment': 'Проверено. token=must-not-leak'})
    assert r.status_code == 200
    notes = notifications_of(owner['id'], 'system')
    assert 'Проверено' in notes[0][1] and 'must-not-leak' not in notes[0][1]
    audit_data = scalar("SELECT new_values::text FROM audit_log WHERE entity_type='sync_operation' AND entity_id=%s", oid)
    assert 'must-not-leak' not in audit_data and 'Проверено' not in audit_data
