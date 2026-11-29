"""F33: защищённая сводка без кеша и с реальными счётчиками."""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.core.context import get_context
from app.services.admin_dashboard import api_chart
from tests.conftest import call, db, make_order

PATH = '/admin/dashboard'


def test_access(client, admin, make_user, monkeypatch):
    assert call(client, 'GET', PATH).status_code == 401
    for role in ('user', 'organizer', 'moderator'):
        assert call(client, 'GET', PATH, make_user(role)).status_code == 403
    assert call(client, 'GET', PATH, make_user('admin', two_factor=False)).json()['code'] == 'two_factor_setup_required'
    ctx = get_context()
    monkeypatch.setattr(ctx, 'settings', replace(ctx.settings, trust_proxy=True, admin_allowed_ips=['10.0.0.0/8']))
    response = call(client, 'GET', PATH, admin, headers={**admin['h'], 'X-Forwarded-For': '203.0.113.33'})
    assert response.status_code == 403 and response.json()['code'] == 'ip_not_allowed'


def test_fixed_chart_boundaries_and_error_rules(client, make_source):
    source = make_source()
    end = datetime(2024, 4, 3, 12, tzinfo=timezone.utc)
    entries = [(-24, 200, False, None), (-22, 503, False, None), (-21, None, False, None),
               (-1, 503, True, None), (0, 500, False, None), (-25, 500, False, None)]
    def insert(c):
        for hours, status, cached, error in entries:
            c.exec_driver_sql("""INSERT INTO api_request_log (api_source_id, request_url, http_status, from_cache, error_message, created_at)
                                 VALUES (%s, 'https://example.test', %s, %s, %s, %s)""",
                              (source['id'], status, cached, error, end + timedelta(hours=hours)))
    db(insert)
    buckets = db(lambda c: api_chart(c, end), readonly=True)
    assert len(buckets) == 12
    assert (buckets[0]['requests'], buckets[0]['errors']) == (1, 0)
    assert (buckets[1]['requests'], buckets[1]['errors']) == (2, 2)
    assert (buckets[-1]['requests'], buckets[-1]['errors'], buckets[-1]['cached']) == (1, 0, 1)
    assert sum(i['requests'] for i in buckets) == 4 and sum(i['errors'] for i in buckets) == 2
    assert buckets[0]['start_at'] == end - timedelta(hours=24) and buckets[-1]['end_at'] == end


def test_fresh_tiles_source_status_and_scrubbed_recent_audit(client, admin, shop, make_source):
    source = make_source()
    first = call(client, 'GET', PATH, admin)
    assert first.status_code == 200, first.text
    before = first.json()
    assert first.headers['cache-control'] == 'no-store'
    assert len(before['api_chart']) == 12 and before['services']['database'] == 'ok'
    assert before['services']['backup'] == 'unknown'
    assert before['services']['scheduler'] == 'disabled'
    assert any(s['id'] == source['id'] for s in before['sources'])
    assert isinstance(before['summary']['revenue_24h'], str)
    make_order(shop['ivan']['id'], [(shop['parter'], 1)], 'new')
    db(lambda c: c.exec_driver_sql("""INSERT INTO api_request_log (api_source_id, request_url, http_status)
                                       VALUES (%s, 'https://example.test', 503)""", (source['id'],)))
    secret = 'password-never-show-dashboard'
    db(lambda c: c.exec_driver_sql("""INSERT INTO audit_log (user_id, action, entity_type, severity, new_values)
                    VALUES (%s, 'update', 'dashboard_probe', 'info', CAST(%s AS jsonb))""",
                    (admin['id'], json.dumps({'nested': {'password': secret}}))))
    second = call(client, 'GET', PATH, admin)
    assert second.status_code == 200, second.text
    data = second.json()
    assert data['summary']['orders_24h'] == before['summary']['orders_24h'] + 1
    assert data['summary']['api_errors_24h'] == before['summary']['api_errors_24h'] + 1
    assert data['summary']['api_requests_24h'] == before['summary']['api_requests_24h'] + 1
    assert data['summary']['audit_24h'] > before['summary']['audit_24h']
    assert secret not in second.text
    record = next(a for a in data['recent_actions'] if a['entity_type'] == 'dashboard_probe')
    assert record['new_values']['nested']['password'] == '***'
    assert '/api/v1/admin/dashboard' in client.app.openapi()['paths']
