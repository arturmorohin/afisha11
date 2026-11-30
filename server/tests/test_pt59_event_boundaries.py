"""Характеризация границ API и существующей БД, НЕ тест устранения ПТ-59.

МЕР-01 относится к форме организатора; импорт допускает пустое описание.
Успешный SQL для невалидного значения воспроизводит расхождение, а не приёмку.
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
    ('title', ' \t' + 'я' * 5 + '\n ', True, 'я' * 5),
    ('title', ' \t' + 'я' * 4 + '\n ', False, None),
    ('title', ' \t\n ', False, None),
    ('description', None, False, None),
    ('description', 'д' * 19, False, None),
    ('description', 'д' * 20, True, 'д' * 20),
    ('description', 'д' * 5000, True, 'д' * 5000),
    ('description', 'д' * 5001, False, None),
    ('description', ' \t' + 'д' * 20 + '\n ', True, 'д' * 20),
    ('description', ' \t' + 'д' * 19 + '\n ', False, None),
    ('description', ' \t\n ', False, None),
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
        # NOT NULL, не CHECK длины. Остальные SQL-примеры пока принимаются.
        exercise(EVENT_SQL, row(good), row(candidate), '23502', None)
    else:
        exercise(EVENT_SQL, row(good), row(candidate), None, None,
                 accepted_field=field, accepted_value=value)


def test_import_draft_without_description_is_current_contract(client, make_user, make_venue):
    """ИМП-02: описание не входит в обязательные поля импорта."""
    from tests.test_import import events_of, line, make_csv, run
    organizer = make_user('organizer')
    venue = make_venue()
    job = run(client, organizer, make_csv([line(venue, **{'Описание': ''})]))
    assert job['status'] == 'done' and job['rows_ok'] == 1
    [(title, status, venue_id, category_id, age, start, end, description, image, event_id)] = events_of(organizer)
    assert status == 'draft' and description is None and venue_id == venue['id']
