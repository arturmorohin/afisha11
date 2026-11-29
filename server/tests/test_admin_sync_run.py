"""Фоновая загрузка: административный API и PostgreSQL-блокировка между процессами."""
import os
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from app.core.context import get_context
from app.core.errors import ApiError
from app.db.session import get_engine
from app.jobs import runner
from app.services import audit, external_sync
from tests.conftest import call, db, scalar
from tests.test_external_sync import world  # noqa: F401

PATH = '/admin/sync/run'


def test_permissions_validation_and_ip(client, admin, make_user, world, monkeypatch):
    assert call(client, 'POST', PATH, json={}).status_code == 401
    for role in ('user', 'organizer', 'moderator'):
        assert call(client, 'POST', PATH, make_user(role), json={}).status_code == 403
    assert call(client, 'POST', PATH, make_user('admin', two_factor=False), json={}).json()['code'] == 'two_factor_setup_required'
    for body in ({'source': 'nope'}, {'mode': 'new'}, {'days': 181}, {'max_pages': 21},
                 {'cities': ['москва']}, {'unknown': 'value'}, {'days': 0}):
        assert call(client, 'POST', PATH, admin, json=body).status_code == 422, body
    ctx = get_context()
    monkeypatch.setattr(ctx, 'settings', replace(ctx.settings, trust_proxy=True, admin_allowed_ips=['10.0.0.0/8']))
    r = call(client, 'POST', PATH, admin, json={}, headers={**admin['h'], 'X-Forwarded-For': '203.0.113.5'})
    assert r.status_code == 403 and r.json()['code'] == 'ip_not_allowed'
    assert not external_sync.runs()


def test_run_audit_duplicate_and_completion(client, admin, world, monkeypatch):
    submitted = []
    monkeypatch.setattr(runner, 'submit', lambda fn, *args: submitted.append((fn, args)))
    before = scalar("SELECT count(*) FROM audit_log WHERE entity_type='external_sync_request' AND user_id=%s", admin['id'])
    r = call(client, 'POST', PATH, admin, json={'source': 'kudago', 'mode': 'full', 'cities': ['msk'], 'days': 1, 'max_pages': 1})
    assert r.status_code == 202, r.text
    data = r.json()
    assert data['status'] == 'running' and data['runs_scope'] == 'process' and data['mode'] == 'full'
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type='external_sync_request' AND user_id=%s", admin['id']) == before + 1
    second = call(client, 'POST', PATH, admin, json={'source': 'kudago'})
    assert second.status_code == 409 and second.json()['code'] == 'sync_running'
    assert len(submitted) == 1
    submitted[0][0](*submitted[0][1])
    assert external_sync.get(data['id']).status == 'done'
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type='api_source' AND action='sync' AND user_id=%s", admin['id']) >= 1
    after = call(client, 'POST', PATH, admin, json={'cities': ['msk']})
    assert after.status_code == 202, after.text


def test_interprocess_lock_and_release(world):
    # Дочерний интерпретатор — отдельный процесс с отдельным пулом соединений.
    run = external_sync.start('kudago', cities=['msk'], background=False)
    child_code = '''
import os
from app.db.session import init_engine
from app.core.errors import ApiError
from app.services.external_sync import _acquire_lock, _release_lock, SyncRun
init_engine(os.environ['AFISHA_TEST_DSN'])
try:
    c = _acquire_lock('kudago')
except ApiError as e:
    print(e.code)
else:
    r = SyncRun(0, 'kudago', 'full', [], 1, 1, None, _lock_connection=c)
    _release_lock(r)
    print('acquired')
'''
    def run_child():
        p = subprocess.run([sys.executable, '-c', child_code], capture_output=True, text=True, timeout=30, env=os.environ.copy())
        assert p.returncode == 0, p.stderr
        return p.stdout.strip()
    assert run_child() == 'sync_running'
    external_sync.execute(run.id)
    assert run_child() == 'acquired'


def test_loss_of_lock_stops_database_writes_and_allows_fresh_run(world):
    run = external_sync.start('kudago', cities=['msk'], background=False)
    run._lock_connection.invalidate()  # потерян backend вместе с session lock
    external_sync.execute(run.id)
    assert run.status == 'failed'
    assert world.calls == []  # проверка lock до первого обращения к источнику
    new = external_sync.start('kudago', cities=['msk'], background=False)
    external_sync.execute(new.id)
    assert new.status == 'done'


def test_failure_to_schedule_or_audit_releases_lock(client, admin, world, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError('injected failure')
    monkeypatch.setattr(audit, 'write', fail)
    with pytest.raises(RuntimeError, match='injected'):
        call(client, 'POST', PATH, admin, json={'cities': ['msk']})
    assert external_sync.runs() == []
    monkeypatch.undo()
    monkeypatch.setattr(runner, 'submit', fail)
    with pytest.raises(RuntimeError, match='injected'):
        call(client, 'POST', PATH, admin, json={'cities': ['msk']})
    assert external_sync.runs() == []
    run = external_sync.start('kudago', cities=['msk'], background=False)
    external_sync.execute(run.id)
    assert run.status == 'done'


def test_baseexception_releases_session_lock(world, monkeypatch):
    run = external_sync.start('kudago', cities=['msk'], background=False)
    with monkeypatch.context() as m:
        m.setattr(external_sync, '_locked_tx', lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
        with pytest.raises(KeyboardInterrupt):
            external_sync.execute(run.id)
    assert run.status == 'failed'
    fresh = external_sync.start('kudago', cities=['msk'], background=False)
    external_sync.execute(fresh.id)
    assert fresh.status == 'done'


def test_automatic_rechecks_due_under_lock(world):
    db(lambda c: c.exec_driver_sql("UPDATE api_source SET is_enabled=true, auto_sync_enabled=true, last_sync_at=now(), sync_interval_min=60 WHERE code='kudago'"))
    with pytest.raises(ApiError) as caught:
        external_sync.start('kudago', cities=['msk'], automatic=True, scheduled_at=datetime.now(timezone.utc), background=False)
    assert caught.value.code == 'sync_not_due'
    run = external_sync.start('kudago', cities=['msk'], background=False)
    external_sync.execute(run.id)
    assert run.status == 'done'


def test_external_error_details_not_written_to_audit(world):
    run = external_sync.start('kudago', cities=['msk'], background=False)
    run.errors.append('password=private-from-provider')
    external_sync.execute(run.id)
    data = scalar("SELECT new_values::text FROM audit_log WHERE entity_type='api_source' AND action='sync' ORDER BY id DESC LIMIT 1")
    assert 'private-from-provider' not in data and 'password' not in data


def test_lock_loss_after_first_committed_batch_prevents_later_data_writes(world, monkeypatch):
    from tests.test_external_sync import event, event_row, place, venue_row
    p = place()
    e = event(p)
    world.places['msk'], world.events['msk'] = [p], [e]
    run = external_sync.start('kudago', cities=['msk'], mode='full', max_pages=1, background=False)
    original = external_sync._locked_tx
    calls = []
    def cut(run_arg, fn, **kwargs):
        result = original(run_arg, fn, **kwargs)
        calls.append(True)
        if len(calls) == 2:  # метаданные, затем первая транзакция площадок
            run_arg._lock_connection.invalidate()
        return result
    with monkeypatch.context() as patch:
        patch.setattr(external_sync, '_locked_tx', cut)
        external_sync.execute(run.id)
    assert run.status == 'failed' and venue_row(p['id']) is not None
    assert event_row(e['id']) is None  # потерянная защита не допускает следующую транзакцию
    later = external_sync.start('kudago', cities=['msk'], mode='full', max_pages=1, background=False)
    external_sync.execute(later.id)
    assert later.status == 'done' and event_row(e['id']) is not None
