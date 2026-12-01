"""ПТ-16: наблюдение только трёх ранее неявных допустимых переходов."""
from app.services import jobs, sync_queue
from tests.conftest import db, scalar
from tests.sync_support import op, push_one, stored


def test_queued_to_running_is_observed(make_user):
    owner = make_user('organizer')
    job_id = db(lambda c: jobs.create(c, owner['id'], 'import', 'event', 'test.csv', 'csv', None, {}, limit=False))
    assert scalar('SELECT status::text FROM import_job WHERE id=%s', job_id) == 'queued'
    assert jobs.claim(job_id) is not None
    assert scalar('SELECT status::text FROM import_job WHERE id=%s', job_id) == 'running'


def test_pending_to_applied_and_conflict_are_observed_inside_transaction(client, make_user, make_venue, make_event, monkeypatch):
    user, org = make_user(), make_user('organizer')
    venue = make_venue()
    eid = make_event(org['id'], venue['id'], status='draft')
    published = make_event(org['id'], venue['id'], status='published')  # избранное не принимает черновики
    db(lambda c: c.exec_driver_sql('UPDATE event SET description=%s WHERE id=%s', ('Изменение на сервере', eid)))
    real = sync_queue.record
    observed = []
    def record(conn, operation_id, outcome, resolution=None):
        before = conn.exec_driver_sql('SELECT status::text FROM sync_operation WHERE id=%s', (operation_id,)).scalar_one()
        real(conn, operation_id, outcome, resolution)
        after = conn.exec_driver_sql('SELECT status::text FROM sync_operation WHERE id=%s', (operation_id,)).scalar_one()
        observed.append((operation_id, before, after))
    monkeypatch.setattr(sync_queue, 'record', record)
    a = op('favorite', 'insert', {'event_id': published})
    b = op('event', 'update', {'description': 'Клиентское изменение события'}, eid, ago=10)
    applied = push_one(client, user, a)
    conflict = push_one(client, org, b)
    assert applied['status'] == 'applied' and conflict['status'] == 'conflict'
    assert observed == [(applied['operation_id'], 'pending', 'applied'), (conflict['operation_id'], 'pending', 'conflict')]
    assert stored(a['client_uuid'])['status'] == 'applied' and stored(b['client_uuid'])['status'] == 'conflict'
