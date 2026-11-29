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
