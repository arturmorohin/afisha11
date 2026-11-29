"""Атомарность 2FA на общей PostgreSQL, без доверия к памяти процесса."""
import json
import os
import subprocess
import sys
from datetime import timedelta

import pytest

from app.core import security
from app.core.context import get_settings
from app.services import auth
from tests.conftest import API, auth_header, call, db, scalar
from tests.helpers import setting

AT = 1790000010.0


def setup_2fa(client, make_user, monkeypatch):
    user = make_user('user')
    secret = security.new_totp_secret()
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET two_factor_enabled=true, two_factor_secret_enc=pgp_sym_encrypt(%s,%s) WHERE id=%s", (secret, get_settings().secret_key, user['id'])))
    original = security.totp_counter
    monkeypatch.setattr(security, 'totp_counter', lambda secret, code: original(secret, code, moment=AT))
    def challenge():
        response = call(client, 'POST', '/auth/login', json={'login': user['login'], 'password': user['password']})
        assert response.status_code == 200, response.text
        return response.json()['challenge_token']
    return user, secret, challenge


def verify(client, challenge, code):
    return call(client, 'POST', '/auth/2fa/verify', json={'challenge_token': challenge, 'code': code})


def test_challenge_once_even_with_new_step_and_step_once_with_different_challenge(client, make_user, monkeypatch):
    u, secret, challenge = setup_2fa(client, make_user, monkeypatch)
    first, second = challenge(), challenge()
    code = security.totp_at(secret, AT)
    assert verify(client, first, code).status_code == 200
    assert verify(client, second, code).status_code == 401
    assert verify(client, first, security.totp_at(secret, AT + 30)).status_code == 401
    # Попытка использовать уже применённый challenge не расходует новый шаг.
    assert verify(client, second, security.totp_at(secret, AT + 30)).status_code == 200
    assert scalar('SELECT count(*) FROM two_factor_challenge_used WHERE user_id=%s', u['id']) == 2


def test_totp_window_and_expired_challenge(client, make_user, monkeypatch):
    u, secret, challenge = setup_2fa(client, make_user, monkeypatch)
    expired = security.create_token(get_settings().jwt_secret, u['id'], 'challenge', timedelta(seconds=-1))
    assert verify(client, expired, security.totp_at(secret, AT)).status_code == 401
    # Проверяем допустимое окно детерминированно, исключая случайную коллизию шестизначных кодов.
    for delta in (-1, 0, 1):
        assert security.totp_counter(secret, security.totp_at(secret, AT + 30*delta)) is not None
    for delta in (-2, 2):
        candidate = security.totp_at(secret, AT + 30*delta)
        if candidate not in [security.totp_at(secret, AT + 30*d) for d in (-1, 0, 1)]:
            assert security.totp_counter(secret, candidate) is None
    assert verify(client, challenge(), security.totp_at(secret, AT-30)).status_code == 200


def test_failed_codes_count_even_when_password_reentered(client, make_user, monkeypatch):
    u, secret, challenge = setup_2fa(client, make_user, monkeypatch)
    wrong = '000000'
    if security.totp_counter(secret, wrong) is not None:
        wrong = '111111'
    with setting('max_login_attempts', 5), setting('login_lock_minutes', 15):
        for _ in range(4):
            assert verify(client, challenge(), wrong).status_code == 401
        r = verify(client, challenge(), wrong)
        assert r.status_code == 423
        assert 895 <= r.json()['retry_after_seconds'] <= 901
        assert call(client, 'POST', '/auth/login', json={'login': u['login'], 'password': u['password']}).status_code == 423


def test_failure_after_token_creation_rolls_back_everything(client, make_user, monkeypatch):
    u, secret, challenge = setup_2fa(client, make_user, monkeypatch)
    token, code = challenge(), security.totp_at(secret, AT)
    count = scalar('SELECT count(*) FROM user_session WHERE user_id=%s', u['id'])
    saved = {}
    original = auth._success
    def fail_after_creation(*args, **kwargs):
        saved.update(original(*args, **kwargs))
        raise RuntimeError('injected failure after creating the session and token')
    monkeypatch.setattr(auth, '_success', fail_after_creation)
    with pytest.raises(RuntimeError, match='injected failure'):
        verify(client, token, code)
    assert scalar('SELECT count(*) FROM user_session WHERE user_id=%s', u['id']) == count
    assert scalar('SELECT count(*) FROM two_factor_challenge_used WHERE user_id=%s', u['id']) == 0
    assert scalar('SELECT count(*) FROM two_factor_state WHERE user_id=%s', u['id']) == 0
    assert call(client, 'GET', '/me', headers=auth_header(saved['access_token'])).status_code == 401
    monkeypatch.setattr(auth, '_success', original)
    assert verify(client, token, code).status_code == 200


CHILD = r'''
import json, sys
from fastapi.testclient import TestClient
from app.core import security
from app.main import create_app
original = security.totp_counter
security.totp_counter = lambda secret, code: original(secret, code, moment=1790000010.0)
params=json.loads(sys.stdin.readline())
with TestClient(create_app(), base_url='http://testserver') as client:
    print('READY', flush=True)
    sys.stdin.readline()
    result=client.post('/api/v1/auth/2fa/verify', json=params)
    print(json.dumps({'status':result.status_code}), flush=True)
'''


@pytest.mark.parametrize('same_challenge', [True, False])
def test_concurrent_independent_processes_only_one_succeeds(client, make_user, monkeypatch, same_challenge):
    u, secret, challenge = setup_2fa(client, make_user, monkeypatch)
    one = challenge()
    two = one if same_challenge else challenge()
    code = security.totp_at(secret, AT)
    processes = []
    try:
        for token in (one, two):
            p = subprocess.Popen([sys.executable, '-c', CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, env=os.environ.copy())
            processes.append(p)
            p.stdin.write(json.dumps({'challenge_token': token, 'code': code}) + '\n')
            p.stdin.flush()
        for p in processes:
            assert p.stdout.readline().strip() == 'READY'
        for p in processes:
            p.stdin.write('\n')
            p.stdin.flush()
        results = []
        for p in processes:
            out, err = p.communicate(timeout=30)
            assert p.returncode == 0, err
            results.append(json.loads(out.strip())['status'])
        assert sorted(results) == [200, 401]
        assert scalar('SELECT count(*) FROM two_factor_challenge_used WHERE user_id=%s', u['id']) == 1
        assert scalar('SELECT count(*) FROM user_session WHERE user_id=%s', u['id']) == 2  # registration + one login
    finally:
        for p in processes:
            if p.poll() is None:
                p.kill()
                p.wait()


def test_2fa_values_not_in_audit_or_app_logs(client, make_user, monkeypatch, caplog):
    u, secret, challenge = setup_2fa(client, make_user, monkeypatch)
    code = security.totp_at(secret, AT)
    token = challenge()
    assert verify(client, token, code).status_code == 200
    records = db(lambda c: c.exec_driver_sql('SELECT old_values, new_values FROM audit_log WHERE user_id=%s', (u['id'],)).fetchall())
    for value in (secret, code, token):
        assert value not in str(records)
        assert value not in caplog.text


def test_step_is_shared_between_profile_and_login_and_secret_replacement(client, make_user, monkeypatch):
    user = make_user()
    current = [AT]
    original = security.totp_counter
    monkeypatch.setattr(security, 'totp_counter', lambda s, code: original(s, code, moment=current[0]))
    secret = call(client, 'POST', '/me/2fa/setup', user).json()['secret']
    assert call(client, 'POST', '/me/2fa/enable', user, json={'code': security.totp_at(secret, current[0])}).status_code == 204
    login = call(client, 'POST', '/auth/login', json={'login': user['login'], 'password': user['password']}).json()['challenge_token']
    assert verify(client, login, security.totp_at(secret, current[0])).status_code == 401
    current[0] += 30
    assert call(client, 'POST', '/me/2fa/disable', user, json={'password': user['password'], 'code': security.totp_at(secret, current[0])}).status_code == 204
    replacement = call(client, 'POST', '/me/2fa/setup', user).json()['secret']
    assert call(client, 'POST', '/me/2fa/enable', user, json={'code': security.totp_at(replacement, current[0])}).status_code == 422
    current[0] += 30
    assert call(client, 'POST', '/me/2fa/enable', user, json={'code': security.totp_at(replacement, current[0])}).status_code == 204


def test_challenge_expiring_while_waiting_for_row_lock_is_rejected(client, make_user, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import time
    from app.db.session import get_engine

    user, secret, _ = setup_2fa(client, make_user, monkeypatch)
    token = security.create_token(get_settings().jwt_secret, user['id'], 'challenge', timedelta(seconds=2))
    code = security.totp_at(secret, AT)
    with get_engine().connect() as conn, conn.begin(), ThreadPoolExecutor(max_workers=1) as pool:
        conn.exec_driver_sql('SELECT id FROM user_account WHERE id=%s FOR UPDATE', (user['id'],))
        future = pool.submit(verify, client, token, code)
        time.sleep(2.5)
        assert not future.done()
        conn.commit()
        assert future.result(timeout=10).status_code == 401
    assert scalar('SELECT count(*) FROM two_factor_challenge_used WHERE user_id=%s', user['id']) == 0


def test_database_failure_does_not_log_2fa_inputs(client, make_user, monkeypatch, caplog):
    from pathlib import Path
    from sqlalchemy import text
    user, secret, challenge = setup_2fa(client, make_user, monkeypatch)
    token = challenge()
    code = security.totp_at(secret, AT)
    original = auth.q.one
    def fail(conn, sql, params=None):
        if 'pgp_sym_decrypt' in sql:
            conn.execute(text('SELECT :s, :c, :t FROM afisha.no_such_2fa_table'),
                         {'s': secret, 'c': code, 't': token})
        return original(conn, sql, params)
    monkeypatch.setattr(auth.q, 'one', fail)
    response = verify(client, token, code)
    assert response.status_code == 500
    text_logs = caplog.text + Path(get_settings().log_dir, 'afisha.log').read_text(encoding='utf-8')
    for value in (secret, code, token):
        assert value not in text_logs and value not in response.text
