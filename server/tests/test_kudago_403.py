"""Отказ KudaGo без реальной сети: состояние загрузки и безопасный повтор."""
from app.integrations import http
from app.integrations.http import TransportResponse
from app.services import external_sync as sync
from tests.conftest import scalar
from tests.test_external_sync import world, place, event, venue_row, event_row  # noqa: F401


def snapshot():
    return tuple(scalar("SELECT count(*) FROM " + table + " WHERE api_source_id=1") for table in ('venue', 'event'))


def test_403_on_categories_stops_run_and_does_not_retry(world):
    calls = []
    def denied(url, params, headers, timeout):
        calls.append(url)
        return TransportResponse(403, b'Forbidden', {})
    http.configure(transport=denied)
    before = snapshot()
    run = sync.start('kudago', mode='full', cities=['msk'], background=False)
    sync.execute(run.id)
    assert run.status == 'failed' and any('HTTP 403' in e for e in run.errors)
    assert snapshot() == before and len(calls) == 1
    assert scalar("SELECT last_status FROM api_source WHERE code='kudago'") == 'error'


def test_403_after_successful_pages_no_partial_import_then_retry(world):
    p = place(); events = [event(p), event(p)]
    world.places['msk'] = [p]; world.events['msk'] = events
    from app.integrations import kudago
    kudago.PAGE_SIZE = 1
    def denied_late(url, params, headers, timeout):
        if '/events/' in url and params['page'] == 2:
            world.calls.append(('/events/', dict(params)))
            return TransportResponse(403, b'Forbidden', {})
        return world(url, params, headers, timeout)
    http.configure(transport=denied_late)
    before = snapshot()
    run = sync.start('kudago', mode='full', cities=['msk'], background=False)
    sync.execute(run.id)
    assert run.status == 'failed' and any('HTTP 403' in e for e in run.errors)
    assert snapshot() == before and venue_row(p['id']) is None
    assert all(event_row(e['id']) is None for e in events)
    assert scalar("SELECT last_status FROM api_source WHERE code='kudago'") == 'error'
    assert len([p for p in world.paths('/events/') if p['page'] == 2]) == 1
    http.configure(transport=world)
    again = sync.start('kudago', mode='full', cities=['msk'], background=False)
    sync.execute(again.id)
    assert again.status == 'done' and venue_row(p['id']) is not None
    assert all(event_row(e['id']) is not None for e in events)


def test_403_not_hidden_by_stale_cache(world):
    from app.integrations import kudago
    import pytest
    from app.integrations.http import ExternalApiError
    assert kudago.categories(use_cache=True)
    from tests.conftest import db
    db(lambda c: c.exec_driver_sql("UPDATE api_cache SET fetched_at=now()-interval '2 hours', expires_at=now()-interval '1 hour' WHERE api_source_id=1"))
    calls = []
    def denied(url, params, headers, timeout):
        calls.append(url); return TransportResponse(403, b'Forbidden', {})
    http.configure(transport=denied)
    with pytest.raises(ExternalApiError) as e:
        kudago.categories(use_cache=True)
    assert e.value.upstream_status == 403 and len(calls) == 1


def test_staging_limit_fails_without_partial_data(world, monkeypatch):
    p = place(); world.places['msk'] = [p]; world.events['msk'] = [event(p)]
    before = snapshot()
    monkeypatch.setattr(sync, 'MAX_STAGED_BYTES', 1)
    run = sync.start('kudago', mode='full', cities=['msk'], background=False)
    sync.execute(run.id)
    assert run.status == 'failed' and any('общий предел данных' in e for e in run.errors)
    assert snapshot() == before and venue_row(p['id']) is None


def test_admin_status_and_fresh_retry_after_403(client, admin, world, monkeypatch):
    from app.jobs import runner
    from tests.conftest import call
    scheduled = []
    monkeypatch.setattr(runner, 'submit', lambda fn, *args: scheduled.append((fn, args)))
    calls = []
    def denied(url, params, headers, timeout):
        calls.append(url); return TransportResponse(403, b'Forbidden', {})
    http.configure(transport=denied)
    before = snapshot()
    response = call(client, 'POST', '/admin/sync/run', admin, json={'mode': 'full', 'cities': ['msk']})
    assert response.status_code == 202
    job_id = response.json()['id']
    fn, args = scheduled.pop(); fn(*args)
    result = call(client, 'GET', '/admin/sync/status', admin)
    row = next(r for r in result.json()['runs'] if r['id'] == job_id)
    assert result.status_code == 200 and row['status'] == 'failed'
    assert 'HTTP 403' in row['step'] and row['finished_at'] is not None
    assert snapshot() == before and len(calls) == 1
    http.configure(transport=world)
    retry = call(client, 'POST', '/admin/sync/run', admin, json={'mode': 'full', 'cities': ['msk']})
    assert retry.status_code == 202 and retry.json()['id'] != job_id
    fn, args = scheduled.pop(); fn(*args)
    assert sync.get(retry.json()['id']).status == 'done'


def test_403_does_not_update_previous_venues(world):
    p = place(); world.places['msk'] = [p]; world.events['msk'] = [event(p)]
    previous = sync.start('kudago', mode='full', cities=['msk'], background=False)
    sync.execute(previous.id)
    assert previous.status == 'done'
    before_row = venue_row(p['id']); before = snapshot()
    p['title'] = 'изменённое название площадки'
    def late(url, params, headers, timeout):
        if '/events/' in url:
            return TransportResponse(403, b'Forbidden', {})
        return world(url, params, headers, timeout)
    http.configure(transport=late)
    run = sync.start('kudago', mode='full', cities=['msk'], background=False)
    sync.execute(run.id)
    assert run.status == 'failed' and snapshot() == before and venue_row(p['id']) == before_row


def test_limit_is_cumulative_across_categories_and_pages(world, monkeypatch):
    import json
    from app.integrations import kudago
    p = place(); ev = event(p)
    world.places['msk'] = [p]; world.events['msk'] = [ev]
    # Каждая часть помещается сама по себе, но общий размер категорий и двух страниц — нет.
    category_bytes = len(json.dumps(world.categories, ensure_ascii=False).encode('utf-8'))
    place_bytes = len(json.dumps([[p], False, False, False], ensure_ascii=False).encode('utf-8')) + 1
    event_bytes = len(json.dumps([[ev], False, False, False], ensure_ascii=False).encode('utf-8')) + 1
    monkeypatch.setattr(sync, 'MAX_STAGED_BYTES', max(category_bytes + place_bytes, event_bytes))
    before = snapshot()
    run = sync.start('kudago', mode='full', cities=['msk'], background=False)
    sync.execute(run.id)
    assert run.status == 'failed' and any('общий предел' in e for e in run.errors)
    assert snapshot() == before and venue_row(p['id']) is None
    monkeypatch.setattr(sync, 'MAX_STAGED_BYTES', 64 * 1024 * 1024)
    again = sync.start('kudago', mode='full', cities=['msk'], background=False)
    sync.execute(again.id)
    assert again.status == 'done' and event_row(ev['id']) is not None


def test_late_503_with_stale_cached_page_fails_and_releases_lock(world, monkeypatch):
    from datetime import datetime, timezone
    from app.integrations import kudago
    from tests.conftest import db
    monkeypatch.setattr(kudago, 'floor_hour', lambda moment: datetime(2026, 12, 1, 10, tzinfo=timezone.utc))
    monkeypatch.setattr(kudago, 'PAGE_SIZE', 1)
    p = place(); e1, e2 = event(p), event(p)
    world.places['msk'] = [p]; world.events['msk'] = [e1, e2]
    first = sync.start('kudago', mode='incremental', cities=['msk'], background=False)
    sync.execute(first.id)
    assert first.status == 'done'
    before, prior = snapshot(), venue_row(p['id'])
    db(lambda c: c.exec_driver_sql("UPDATE api_cache SET fetched_at=now()-interval '2 hours', expires_at=now()-interval '1 hour' WHERE api_source_id=1 AND request_url LIKE '%%/events/%%'"))
    p['title'] = 'изменено'
    def late(url, params, headers, timeout):
        if '/events/' in url and params['page'] == 2:
            return TransportResponse(503, b'unavailable', {})
        return world(url, params, headers, timeout)
    http.configure(transport=late)
    run = sync.start('kudago', mode='incremental', cities=['msk'], background=False)
    sync.execute(run.id)
    assert run.status == 'failed' and snapshot() == before and venue_row(p['id']) == prior
    http.configure(transport=world)
    retry = sync.start('kudago', mode='full', cities=['msk'], background=False)
    sync.execute(retry.id)
    assert retry.status == 'done'


def test_late_second_city_failure_preserves_all_cities_and_allows_retry(world):
    first, second = place(), place()
    e1, e2 = event(first), event(second)
    world.places.update(msk=[first], spb=[second])
    world.events.update(msk=[e1], spb=[e2])
    before = snapshot()
    def late(url, params, headers, timeout):
        if '/events/' in url and params.get('location') == 'spb':
            return TransportResponse(403, b'Forbidden', {})
        return world(url, params, headers, timeout)
    http.configure(transport=late)
    run = sync.start('kudago', mode='full', cities=['msk', 'spb'], background=False)
    sync.execute(run.id)
    assert run.status == 'failed' and snapshot() == before
    assert venue_row(first['id']) is None and venue_row(second['id']) is None
    assert event_row(e1['id']) is None and event_row(e2['id']) is None
    http.configure(transport=world)
    retry = sync.start('kudago', mode='full', cities=['msk', 'spb'], background=False)
    sync.execute(retry.id)
    assert retry.status == 'done' and event_row(e1['id']) is not None and event_row(e2['id']) is not None
