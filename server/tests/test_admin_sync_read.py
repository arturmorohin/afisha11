"""Чтение F38: роли, фильтры, данные без секретов и связность снимка."""
from dataclasses import replace

from app.core.context import get_context
from tests.conftest import call
from tests.sync_support import op, push_one


def test_permissions_and_network(client, admin, make_user, monkeypatch):
    for path in ('/admin/sync/status', '/admin/sync/queue'):
        assert call(client, 'GET', path).status_code == 401
        for role in ('user', 'organizer', 'moderator'):
            assert call(client, 'GET', path, make_user(role)).status_code == 403
        assert call(client, 'GET', path, make_user('admin', two_factor=False)).json()['code'] == 'two_factor_setup_required'
    ctx = get_context()
    monkeypatch.setattr(ctx, 'settings', replace(ctx.settings, trust_proxy=True, admin_allowed_ips=['10.0.0.0/8']))
    for path in ('/admin/sync/status', '/admin/sync/queue'):
        r = call(client, 'GET', path, admin, headers={**admin['h'], 'X-Forwarded-For': '203.0.113.5'})
        assert r.status_code == 403 and r.json()['code'] == 'ip_not_allowed'


def test_queue_and_status_counts_filter_sort_and_secret_mask(client, admin, make_user):
    first, second = make_user(), make_user()
    before = call(client, 'GET', '/admin/sync/status', admin).json()['counts']['failed']
    x = op('profile', 'update', {'password': 'unexpected-password', 'nested': {'access_token': 'unexpected-token'}})
    y = op('favorite', 'insert', {'event_id': 999999999})
    x_result, y_result = push_one(client, first, x), push_one(client, second, y)
    assert x_result['status'] == y_result['status'] == 'failed'
    status = call(client, 'GET', '/admin/sync/status', admin)
    assert status.status_code == 200 and status.headers['cache-control'] == 'no-store'
    assert status.json()['counts']['failed'] >= before + 2
    assert status.json()['runs_scope'] == 'process'
    r = call(client, 'GET', '/admin/sync/queue', admin,
             params={'status': 'failed', 'entity_type': 'profile', 'user_id': first['id'], 'sort': '-id'})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['total'] == 1 and body['items'][0]['id'] == x_result['operation_id']
    assert body['items'][0]['user_id'] == first['id']
    assert body['items'][0]['payload']['password'] == '***'
    assert body['items'][0]['payload']['nested']['access_token'] == '***'
    assert 'unexpected-password' not in r.text and 'unexpected-token' not in r.text
    r = call(client, 'GET', '/admin/sync/queue', admin, params={'user_id': second['id'], 'operation': 'insert', 'fields': 'id,status'})
    assert r.status_code == 200 and r.json()['items'] == [{'id': y_result['operation_id'], 'status': 'failed'}]
    for params in ({'status': 'invented'}, {'entity_type': 'nonsense'}, {'operation': 'update,delete'},
                   {'user_id': 0}, {'sort': 'payload; DROP TABLE'}, {'page_size': 101}):
        assert call(client, 'GET', '/admin/sync/queue', admin, params=params).status_code == 422
