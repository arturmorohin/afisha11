"""Регрессия общей Swagger Bearer-зависимости с настоящей БД и JWT.

Только расходная БД AFISHA_TEST_DSN; вход, роль и отзыв используют существующий API.
"""
from datetime import timedelta

from app.core import security
from app.core.context import get_settings
from tests.conftest import auth_header, call, db


def _problem(response, status, code, rid):
    assert response.status_code == status
    assert response.headers['content-type'].split(';')[0] == 'application/problem+json'
    body = response.json()
    assert body['status'] == status and body['code'] == code
    assert body['request_id'] == response.headers['x-request-id'] == rid


def test_bearer_auth_real_session_and_role(client, make_user):
    buyer = make_user('user')
    token = buyer['access']
    sid = security.decode_token(get_settings().jwt_secret, token, 'access')['sid']
    expired = security.create_token(get_settings().jwt_secret, buyer['id'], 'access', timedelta(seconds=-60), sid=sid)
    rid = 'bearer-contract-regression'
    for header, code in ((None, 'unauthorized'), ('Basic abc', 'unauthorized'),
                         ('Bearer damaged', 'invalid_token'), ('Bearer ' + expired, 'token_expired')):
        headers = {'X-Request-ID': rid}
        if header is not None:
            headers['Authorization'] = header
        _problem(call(client, 'GET', '/me', headers=headers), 401, code, rid)
    good = call(client, 'GET', '/me', headers={**auth_header(token), 'X-Request-ID': rid})
    assert good.status_code == 200 and good.json()['id'] == buyer['id']
    assert good.headers['x-request-id'] == rid
    denied = call(client, 'GET', '/admin/settings', headers={**auth_header(token), 'X-Request-ID': rid})
    _problem(denied, 403, 'forbidden', rid)
    organizer = make_user('organizer')
    assert call(client, 'GET', '/organizer/events', organizer).status_code == 200
    assert call(client, 'GET', '/organizer/events', buyer).status_code == 403
    assert call(client, 'POST', '/auth/logout', buyer).status_code == 204
    assert db(lambda c: c.exec_driver_sql('SELECT revoked_at IS NOT NULL FROM user_session WHERE id=%s', (sid,)).scalar_one())
    revoked = call(client, 'GET', '/me', headers={**auth_header(token), 'X-Request-ID': rid})
    _problem(revoked, 401, 'session_ended', rid)
