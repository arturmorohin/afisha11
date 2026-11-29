"""ПТ-01–04, 06 и 07: приёмочные серверные сценарии на основной БД."""
import pytest

from app.core import security
from app.core.context import get_settings
from tests.conftest import API, auth_header, call, db, scalar, uniq
from tests.helpers import setting


def test_registration_duplicate_password_hash_and_login(client):
    login = uniq('a')
    password = 'Z7testPassword'
    data = {'login': login, 'email': f'{login}@example.test', 'full_name': 'Тест Человек', 'password': password}
    response = call(client, 'POST', '/auth/register', json=data)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result['user']['role'] == 'user' and result['access_token'] and result['refresh_token']
    assert call(client, 'GET', '/me', headers=auth_header(result['access_token'])).status_code == 200
    stored = scalar('SELECT password_hash FROM user_account WHERE id=%s', result['user']['id'])
    assert stored.startswith('$argon2id$') and password not in stored and security.verify_password(stored, password)
    duplicate = call(client, 'POST', '/auth/register', json={**data, 'email': uniq('e') + '@example.test'})
    assert duplicate.status_code == 409
    weak = call(client, 'POST', '/auth/register', json={**data, 'login': uniq('b'), 'email': uniq('e') + '@example.test', 'password': 'weak'})
    assert weak.status_code == 422
    assert scalar('SELECT count(*) FROM audit_log WHERE old_values::text LIKE %s OR new_values::text LIKE %s', f'%{password}%', f'%{password}%') == 0


def test_five_failed_logins_lock_and_expiry(client, make_user):
    user = make_user()
    with setting('max_login_attempts', 5), setting('login_lock_minutes', 15):
        for _ in range(4):
            assert call(client, 'POST', '/auth/login', json={'login': user['login'], 'password': 'incorrect'}).status_code == 401
        fifth = call(client, 'POST', '/auth/login', json={'login': user['login'], 'password': 'incorrect'})
        assert fifth.status_code == 423 and fifth.json()['code'] == 'login_locked'
        assert 895 <= fifth.json()['retry_after_seconds'] <= 901
        assert scalar("SELECT count(*) FROM audit_log WHERE user_id=%s AND action='login_failed'", user['id']) == 5
        correct = call(client, 'POST', '/auth/login', json={'login': user['login'], 'password': user['password']})
        assert correct.status_code == 423
        db(lambda c: c.exec_driver_sql("UPDATE user_account SET locked_until=now()-interval '1 second' WHERE id=%s", (user['id'],)))
        assert call(client, 'POST', '/auth/login', json={'login': user['login'], 'password': user['password']}).status_code == 200


def test_admin_login_totp_wrong_then_correct_and_network(client, make_user, monkeypatch):
    admin = make_user('admin', two_factor=False)
    secret = security.new_totp_secret()
    key = get_settings().secret_key
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET two_factor_enabled=true, two_factor_secret_enc=pgp_sym_encrypt(%s,%s) WHERE id=%s", (secret, key, admin['id'])))
    response = call(client, 'POST', '/auth/login', json={'login': admin['login'], 'password': admin['password']})
    assert response.status_code == 200 and response.json()['two_factor_required']
    challenge = response.json()['challenge_token']
    assert call(client, 'GET', '/admin/settings', headers=auth_header(challenge)).status_code == 401
    at = 1760000010.0
    code = security.totp_at(secret, moment=at)
    wrong = '000000' if code != '000000' else '111111'
    original = security.totp_counter
    monkeypatch.setattr(security, 'totp_counter', lambda sec, value, **kw: original(sec, value, moment=at, **kw))
    assert call(client, 'POST', '/auth/2fa/verify', json={'challenge_token': challenge, 'code': wrong}).status_code == 401
    valid = call(client, 'POST', '/auth/2fa/verify', json={'challenge_token': challenge, 'code': code})
    assert valid.status_code == 200, valid.text
    assert call(client, 'GET', '/admin/settings', headers=auth_header(valid.json()['access_token'])).status_code == 200
    assert call(client, 'POST', '/auth/2fa/verify', json={'challenge_token': challenge, 'code': code}).status_code == 401


def test_two_devices_and_refresh_revocation(client, make_user):
    u = make_user()
    login = lambda: call(client, 'POST', '/auth/login', json={'login': u['login'], 'password': u['password']}).json()
    second, third = login(), login()
    sessions = call(client, 'GET', '/me/sessions', u).json()
    current = next(s['id'] for s in sessions if s['current'])
    others = [s['id'] for s in sessions if not s['current']]
    assert len(others) == 2 and current not in others
    # Устанавливаем соответствие сеанса второму refresh через его подпись.
    second_sid = security.parse_refresh_token(get_settings().jwt_secret, second['refresh_token'])
    assert call(client, 'DELETE', f'/me/sessions/{second_sid}', u).status_code == 204
    assert call(client, 'GET', '/me', headers=auth_header(second['access_token'])).status_code == 401
    assert call(client, 'POST', '/auth/refresh', json={'refresh_token': second['refresh_token']}).status_code == 401
    assert scalar('SELECT revoked_at IS NOT NULL FROM user_session WHERE id=%s', second_sid)
    assert call(client, 'POST', '/me/sessions/revoke-others', u).json()['revoked'] == 1
    assert call(client, 'GET', '/me', headers=auth_header(third['access_token'])).status_code == 401
    assert call(client, 'POST', '/auth/refresh', json={'refresh_token': third['refresh_token']}).status_code == 401
    assert call(client, 'GET', '/me', u).status_code == 200


@pytest.mark.parametrize('path,allowed', [
    ('/me', {'user', 'organizer', 'moderator', 'admin'}),
    ('/me/favorites', {'user', 'organizer', 'moderator', 'admin'}),
    ('/me/sessions', {'user', 'organizer', 'moderator', 'admin'}),
    ('/orders', {'user', 'organizer', 'moderator', 'admin'}),
    ('/organizer/events', {'organizer', 'admin'}),
    ('/organizer/events/trash', {'organizer', 'admin'}),
    ('/templates', {'organizer', 'admin'}),
    ('/export/columns?entity_type=event', {'organizer', 'admin'}),
    ('/admin/users', {'admin'}),
    ('/admin/settings', {'admin'}),
    ('/admin/audit', {'admin'}),
    ('/admin/sync/queue', {'admin'}),
])
def test_twelve_role_matrix_requests(client, make_user, path, allowed):
    assert call(client, 'GET', path).status_code == 401
    for role in ('user', 'organizer', 'moderator', 'admin'):
        u = make_user(role)
        response = call(client, 'GET', path, u)
        assert response.status_code == (200 if role in allowed else 403), (path, role, response.status_code, response.text)


def test_two_factor_challenge_cannot_be_reused_in_another_process(client, make_user, monkeypatch):
    import json
    import os
    import subprocess
    import sys

    admin = make_user('admin', two_factor=False)
    secret = security.new_totp_secret()
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET two_factor_enabled=true, two_factor_secret_enc=pgp_sym_encrypt(%s,%s) WHERE id=%s",
                                  (secret, get_settings().secret_key, admin['id'])))
    challenge = call(client, 'POST', '/auth/login', json={'login': admin['login'], 'password': admin['password']}).json()['challenge_token']
    at = 1760000010.0
    code = security.totp_at(secret, moment=at)
    original = security.totp_counter
    monkeypatch.setattr(security, 'totp_counter', lambda sec, value, **kw: original(sec, value, moment=at, **kw))
    assert call(client, 'POST', '/auth/2fa/verify', json={'challenge_token': challenge, 'code': code}).status_code == 200
    script = '''
import json, sys
from fastapi.testclient import TestClient
from app.core import security
from app.main import create_app
original = security.totp_counter
security.totp_counter = lambda sec, value, **kw: original(sec, value, moment=1760000010.0, **kw)
with TestClient(create_app(), base_url='http://testserver') as client:
    r = client.post('/api/v1/auth/2fa/verify', json=json.load(sys.stdin))
    print(json.dumps({'status':r.status_code,'code':r.json().get('code')}))
'''
    child = subprocess.run([sys.executable, '-c', script], input=json.dumps({'challenge_token': challenge, 'code': code}),
                           text=True, capture_output=True, env=os.environ.copy(), timeout=40)
    assert child.returncode == 0, child.stderr
    result = json.loads(child.stdout.strip())
    assert result['status'] == 401, result
