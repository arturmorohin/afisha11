"""ПТ-37 и серверная часть ПТ-59: реальные INSERT и их диагностика на полной схеме.

Два теста несовпадений намеренно фиксируют текущее поведение, а не объявляют
ПТ-59 пройденным: см. состояние/ПТ59_СЕРВЕРНЫЙ_НАБОР.md.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import DBAPIError

from app.db.session import get_engine
from tests.conftest import buy_ticket, call, uniq
from tests.helpers import errors_of, event_body, ticket_body

HASH = '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA'
VALID_CONTENT = 'Замечательное мероприятие, обязательно придём снова.'
TABLES = ('user_account', 'event', 'ticket_type', 'order_header', 'order_item',
          'ticket', 'review', 'category', 'audit_log', 'notification')


def snapshot(c):
    # Полные строки, в том числе аудит и побочные эффекты триггеров. Последовательности
    # PostgreSQL нетранзакционны и в этот снимок намеренно не входят.
    return {t: c.exec_driver_sql(f'SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY x.id), \'[]\'::jsonb) FROM {t} x').scalar_one()
            for t in TABLES}


def exercise(sql, valid, invalid, state, constraint, *, accepted_field=None, accepted_value=None):
    """Сначала контрольный INSERT/DELETE с откатом, затем негативный в savepoint.

    Сравнение данных выполняется после отката обоих операторов; исключение проверяется
    до отката savepoint. accepted_field — воспроизведение расхождения с проверкой записанного значения.
    """
    with get_engine().connect() as c, c.begin():
        before = snapshot(c)
        sp = c.begin_nested()
        assert c.exec_driver_sql(sql, valid).fetchone() is not None
        sp.rollback()
        assert snapshot(c) == before
        sp = c.begin_nested()
        if accepted_field is not None:
            row_id = c.exec_driver_sql(sql, invalid).scalar_one()
            assert accepted_field in ('title', 'description')
            stored = c.exec_driver_sql(f'SELECT {accepted_field} FROM event WHERE id=%s', (row_id,)).scalar_one()
            assert stored == accepted_value
        else:
            with pytest.raises(DBAPIError) as err:
                c.exec_driver_sql(sql, invalid)
            assert err.value.orig.sqlstate == state
            assert err.value.orig.diag.constraint_name == constraint
        sp.rollback()
        assert snapshot(c) == before


@pytest.fixture()
def context(make_user, make_venue, make_event, make_ticket_type):
    org, buyer = make_user('organizer'), make_user()
    venue = make_venue()
    event = make_event(org['id'], venue['id'], status='draft')
    started = make_event(org['id'], venue['id'], start_in_hours=-2, duration_hours=6)
    ticket = make_ticket_type(started)
    buy_ticket(buyer['id'], ticket, status='paid')
    return dict(org=org, buyer=buyer, venue=venue, event=event, started=started)


def user_insert(login, email):
    return (login, email, HASH, 'Тест Пользователь')

USER_SQL = """INSERT INTO user_account (role_id, login, email, password_hash, full_name)
              VALUES ((SELECT id FROM user_role WHERE code='user'), %s, %s, %s, %s) RETURNING id"""
TICKET_SQL = """INSERT INTO ticket_type (event_id, name, price, quantity_total, quantity_available, max_per_order)
                VALUES (%s,%s,%s,%s,%s,%s) RETURNING id"""
REVIEW_SQL = 'INSERT INTO review (user_id,event_id,rating,content) VALUES (%s,%s,%s,%s) RETURNING id'
EVENT_SQL = """INSERT INTO event (organizer_id,venue_id,category_id,title,description,start_at,end_at,age_limit)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id"""
ORDER_SQL = "INSERT INTO order_header (user_id,status,expires_at) VALUES (%s,'new',%s) RETURNING id"


def test_pt37_five_exact_sql_inserts(context):
    x = context
    name = uniq('тип')
    t = (x['event'], name, 1, 10, 10, 6)
    exercise(TICKET_SQL, t, (t[0], t[1], -1, *t[3:]), '23514', 'chk_ticket_type_price_nonnegative')
    rv = (x['buyer']['id'], x['started'], 5, VALID_CONTENT)
    exercise(REVIEW_SQL, rv, (*rv[:3], 'abcde'), '23514', 'chk_review_content_length')
    login = uniq('login')
    email = uniq('e') + '@example.test'
    exercise(USER_SQL, user_insert(login, email), user_insert('a b', email), '23514', 'chk_user_account_login_format')
    expiry = datetime.now(timezone.utc) + timedelta(minutes=15)
    exercise(ORDER_SQL, (x['buyer']['id'], expiry), (x['buyer']['id'], None), '23514', 'chk_order_header_expires_at')
    new_login = uniq('login')
    exercise(USER_SQL, user_insert(new_login, email), user_insert(new_login, x['buyer']['email']), '23505', 'uniq_user_account_email')


def test_pt59_registration_login(client):
    email = uniq('e') + '@example.test'
    bad = {'login': 'a b', 'email': email, 'full_name': 'Тест Пользователь', 'password': 'Test12345'}
    assert 'login' in errors_of(call(client, 'POST', '/auth/register', json=bad))
    exercise(USER_SQL, user_insert(uniq('good'), email), user_insert('a b', email), '23514', 'chk_user_account_login_format')


@pytest.mark.parametrize('field,value,constraint', [
    ('title', 'Да', None), ('description', 'коротко', None),
    ('age_limit', 7, 'chk_event_age_limit'), ('end_at', 'before_start', 'chk_event_dates_correct'),
])
def test_pt59_event_fields(client, context, field, value, constraint):
    x = context
    start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=10)
    end = start + timedelta(hours=3)
    body = event_body(x['venue']['id'], start_at=start.isoformat(), end_at=end.isoformat())
    value = (start - timedelta(hours=1)).isoformat() if value == 'before_start' else value
    bad = {**body, field: value}
    assert field in errors_of(call(client, 'POST', '/organizer/events', x['org'], json=bad))
    def row(data):
        return (x['org']['id'], data['venue_id'], data['category_id'], data['title'], data['description'],
                data['start_at'], data['end_at'], data['age_limit'])
    # Для title и description успешный INSERT — воспроизведение расхождения, не приёмка.
    exercise(EVENT_SQL, row(body), row(bad), '23514', constraint,
             accepted_field=field if constraint is None else None, accepted_value=value)


@pytest.mark.parametrize('field,value,constraint', [
    ('price', '-1', 'chk_ticket_type_price_nonnegative'),
    ('quantity_total', 0, 'chk_ticket_type_quantity_total_positive'),
    ('max_per_order', 21, 'chk_ticket_type_max_per_order'),
])
def test_pt59_ticket_fields(client, context, field, value, constraint):
    x = context
    body = ticket_body(name=uniq('Тип '), price='100', quantity_total=10, max_per_order=6)
    bad = {**body, field: value}
    response = call(client, 'POST', '/organizer/events/%s/ticket-types' % x['event'], x['org'], json=bad)
    assert field in errors_of(response)
    def row(data):
        # 0 допустим как остаток и при валидном общем количестве 10.
        return (x['event'], data['name'], data['price'], data['quantity_total'], 0, data['max_per_order'])
    exercise(TICKET_SQL, row(body), row(bad), '23514', constraint)


@pytest.mark.parametrize('field,value,constraint', [
    ('rating', 0, 'chk_review_rating_range'), ('content', 'abcde', 'chk_review_content_length'),
])
def test_pt59_review_fields(client, context, field, value, constraint):
    x = context
    body = {'rating': 5, 'content': VALID_CONTENT}
    bad = {**body, field: value}
    response = call(client, 'PUT', '/events/%s/reviews/me' % x['started'], x['buyer'], json=bad)
    assert field in errors_of(response)
    def row(data):
        return (x['buyer']['id'], x['started'], data['rating'], data['content'])
    exercise(REVIEW_SQL, row(body), row(bad), '23514', constraint)
