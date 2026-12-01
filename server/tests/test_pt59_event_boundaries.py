"""ПТ-59: границы и пробелы формы организатора и CHECK локальных событий.

NULL описания допустим у неполного draft, но не у опубликованного события.
"""
import pytest

from tests.conftest import call
from tests.helpers import errors_of, event_body
from tests.test_pt37_pt59_boundaries import context, exercise, EVENT_SQL  # noqa: F401


@pytest.mark.parametrize('field,value,api_ok,normalized', [
    ('title', None, False, None),
    ('title', 'я' * 4, False, None),
    ('title', 'я' * 5, True, 'я' * 5),
    ('title', 'я' * 120, True, 'я' * 120),
    ('title', 'я' * 121, False, None),
    ('title', 'я' * 120 + ' ' * 80, True, 'я' * 120),
    ('title', 'я' * 120 + ' ' * 81, False, None),
    ('title', '\u3000' * 195 + 'я' * 5, True, 'я' * 5),
    ('title', '\u3000' * 196 + 'я' * 5, False, None),
    ('title', ' \t' + 'я' * 5 + '\n ', True, 'я' * 5),
    ('title', ' \t' + 'я' * 4 + '\n ', False, None),
    ('title', ' \t\n ', False, None),
    ('title', '\u00a0\u2003' + 'я' * 5 + '\u3000', True, 'я' * 5),
    ('title', '\u00a0' + 'я' * 4 + '\u2003', False, None),
    ('title', '\u200b' + 'я' * 4, True, '\u200b' + 'я' * 4),
    ('description', None, False, None),
    ('description', 'д' * 19, False, None),
    ('description', 'д' * 20, True, 'д' * 20),
    ('description', 'д' * 5000, True, 'д' * 5000),
    ('description', 'д' * 5001, False, None),
    ('description', ' \t' + 'д' * 20 + '\n ', True, 'д' * 20),
    ('description', ' \t' + 'д' * 19 + '\n ', False, None),
    ('description', ' \t\n ', False, None),
    ('description', '\u202f' + 'д' * 20 + '\u3000', True, 'д' * 20),
    ('description', '\u202f' + 'д' * 19 + '\u3000', False, None),
])
def test_organizer_api_and_current_sql_boundaries(client, context, field, value, api_ok, normalized):
    x = context
    good = event_body(x['venue']['id'])
    candidate = {**good, field: value}
    response = call(client, 'POST', '/organizer/events', x['org'], json=candidate)
    if api_ok:
        assert response.status_code == 201, response.text
        assert response.json()[field] == normalized
    else:
        assert field in errors_of(response)

    def row(data):
        return (x['org']['id'], data['venue_id'], data['category_id'], data['title'], data['description'],
                data['start_at'], data['end_at'], data['age_limit'])

    if field == 'title' and value is None:
        exercise(EVENT_SQL, row(good), row(candidate), '23502', None)
    elif api_ok or (field == 'description' and value is None):
        # INSERT не преобразует сохранённую строку; длина считается по её краям без пробелов.
        exercise(EVENT_SQL, row(good), row(candidate), None, None,
                 accepted_field=field, accepted_value=value)
    else:
        constraint = ('chk_event_title_raw_length' if field == 'title' and len(value) > 200 else
                      'chk_event_local_title_length' if field == 'title' else 'chk_event_local_description_length')
        exercise(EVENT_SQL, row(good), row(candidate), '23514', constraint)


def test_import_draft_without_description_is_current_contract(client, make_user, make_venue):
    """ИМП-02: описание не входит в обязательные поля импорта."""
    from tests.test_import import events_of, line, make_csv, run
    organizer = make_user('organizer')
    venue = make_venue()
    job = run(client, organizer, make_csv([line(venue, **{'Описание': ''})]))
    assert job['status'] == 'done' and job['rows_ok'] == 1
    [(title, status, venue_id, category_id, age, start, end, description, image, event_id)] = events_of(organizer)
    assert status == 'draft' and description is None and venue_id == venue['id']


def test_imported_draft_requires_description_to_publish(client, make_user, make_venue):
    from tests.conftest import db
    from tests.test_import import events_of, line, make_csv, run
    organizer = make_user('organizer')
    venue = make_venue()
    job = run(client, organizer, make_csv([line(venue, **{'Описание': ''})]))
    assert job['status'] == 'done' and job['rows_ok'] == 1
    [event] = events_of(organizer)
    eid = event[-1]
    assert event[1] == 'draft' and event[7] is None
    path = '/organizer/events/%d' % eid
    view = call(client, 'GET', path, organizer)
    assert view.status_code == 200
    assert 'description' in {x['field'] for x in view.json()['publish_blockers']}
    response = call(client, 'POST', path + '/publish', organizer)
    assert 'description' in errors_of(response)
    assert db(lambda c: c.exec_driver_sql('SELECT status::text, description FROM event WHERE id=%s', (eid,)).fetchone()) == ('draft', None)
    response = call(client, 'PATCH', path, organizer, json={'description': 'Подробное описание импортированного мероприятия.'})
    assert response.status_code == 200, response.text
    response = call(client, 'POST', path + '/publish', organizer)
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'published'


def test_organizer_cannot_spoof_source_through_rest_or_offline(client, make_user, make_venue):
    from tests.conftest import db
    from tests.sync_support import op, push_one
    user = make_user('organizer')
    venue = make_venue()
    body = event_body(venue['id'], api_source_id=1, external_id='spoof', source_url='https://example.test/')
    bad = {**body, 'title': 'Да', 'description': None}
    assert 'title' in errors_of(call(client, 'POST', '/organizer/events', user, json=bad))
    assert push_one(client, user, op('event', 'insert', bad))['status'] == 'failed'
    response = call(client, 'POST', '/organizer/events', user, json=body)
    assert response.status_code == 201, response.text
    eid = response.json()['id']
    assert db(lambda c: c.exec_driver_sql('SELECT api_source_id, external_id, source_url FROM event WHERE id=%s', (eid,)).fetchone()) == (None, None, None)
    response = call(client, 'PATCH', '/organizer/events/%d' % eid, user,
                    json={'api_source_id': 1, 'external_id': 'spoof', 'title': 'Valid new title'})
    assert response.status_code == 200, response.text
    assert db(lambda c: c.exec_driver_sql('SELECT api_source_id, external_id FROM event WHERE id=%s', (eid,)).fetchone()) == (None, None)
    result = push_one(client, user, op('event', 'insert', body))
    assert result['status'] == 'applied'
    assert db(lambda c: c.exec_driver_sql('SELECT api_source_id, external_id FROM event WHERE id=%s', (result['entity_id'],)).fetchone()) == (None, None)


def test_explicit_unicode_whitespace_matches_database():
    from app.db.session import get_engine
    from app.schemas.organizer import EVENT_EDGE_WHITESPACE, event_strip
    # Каждый зафиксированный код отдельно и вместе; ZWSP не является пробелом.
    with get_engine().connect() as conn:
        for edges in [*EVENT_EDGE_WHITESPACE, EVENT_EDGE_WHITESPACE, '\u200b', '\u2060']:
            value = edges + 'я\nд' + edges
            sql = conn.exec_driver_sql('SELECT afisha.fn_event_strip(%s), char_length(afisha.fn_event_strip(%s))', (value, value)).one()
            assert sql == (event_strip(value), len(event_strip(value)))


def test_file_import_title_input_length_before_normalization(client, make_user, make_venue):
    from tests.test_import import line, make_csv, preview
    organizer = make_user('organizer')
    venue = make_venue()
    result = preview(client, organizer, make_csv([line(venue, title='я' * 120 + ' ' * 81)]))
    # Предпросмотр не должен принимать строку, которую позже нельзя записать по контракту.
    assert result['rows_failed'] == 1 and [e['field'] for e in result['errors']] == ['title']


def test_pending_event_rechecks_current_role_and_ignores_source(client, make_user, make_venue):
    import json
    from app.db.session import get_engine
    from app.services import sync_queue
    from tests.conftest import db
    from tests.sync_support import op, stored
    organizer = make_user('organizer')
    venue = make_venue()
    body = event_body(venue['id'], api_source_id=1, external_id='spoof', source_url='https://example.test/')
    item = op('event', 'insert', body)
    def insert(c):
        return c.exec_driver_sql("""INSERT INTO sync_operation (user_id,client_uuid,entity_type,operation,payload,client_updated_at)
            VALUES (%s,%s,'event','insert',CAST(%s AS jsonb),%s) RETURNING id""",
            (organizer['id'], item['client_uuid'], json.dumps(body), item['client_updated_at'])).scalar_one()
    oid = db(insert)
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET role_id=(SELECT id FROM user_role WHERE code='user') WHERE id=%s", (organizer['id'],)))
    with get_engine().connect() as c, c.begin():
        c.exec_driver_sql("SELECT id FROM sync_operation WHERE status='pending' AND id<>%s FOR UPDATE", (oid,)).fetchall()
        assert sync_queue.process_pending(limit=1) == 1
    assert stored(item['client_uuid'])['status'] == 'failed'
    assert db(lambda c: c.exec_driver_sql('SELECT count(*) FROM event WHERE organizer_id=%s', (organizer['id'],)).scalar_one()) == 0


def test_external_raw_title_max_is_enforced_without_truncation(make_venue):
    from sqlalchemy.exc import DBAPIError
    from app.db.session import get_engine
    venue = make_venue()
    sql = '''INSERT INTO event (api_source_id, external_id, venue_id, category_id, title, description, start_at, end_at, status)
             VALUES (1, %s, %s, 1, %s, NULL, now()+interval '10 days', now()+interval '11 days', 'published') RETURNING id'''
    with get_engine().connect() as c, c.begin():
        sp=c.begin_nested()
        title='я'*120+' '*80
        eid=c.exec_driver_sql(sql, ('test-raw-length',venue['id'],title)).scalar_one()
        assert c.exec_driver_sql('SELECT title FROM event WHERE id=%s',(eid,)).scalar_one() == title
        sp.rollback()
        sp=c.begin_nested()
        with pytest.raises(DBAPIError) as error:
            c.exec_driver_sql(sql, ('test-raw-length',venue['id'],title+' '))
        assert error.value.orig.sqlstate == '23514'
        assert error.value.orig.diag.constraint_name == 'chk_event_title_raw_length'
        sp.rollback()
        assert c.exec_driver_sql("SELECT count(*) FROM event WHERE external_id='test-raw-length'").scalar_one()==0


def test_file_import_preserves_inner_spaces_and_uses_event_edge_set(client, make_user, make_venue):
    from tests.test_import import events_of, line, make_csv, run
    organizer = make_user('organizer')
    venue = make_venue()
    title = '\u00a0а  бв\u3000'
    description = '\u202fОписание  с внутренним пробелом и переносом\nстроки\u3000'
    job = run(client, organizer, make_csv([line(venue, title=title, **{'Описание': description})]))
    assert job['status'] == 'done' and job['rows_ok'] == 1
    [row] = events_of(organizer)
    assert row[0] == 'а  бв' and row[7] == 'Описание  с внутренним пробелом и переносом\nстроки'
