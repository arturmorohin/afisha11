#!/usr/bin/env python3
"""Обновление существующей демо-БД V014 до V015 на расходном кластере.

PGHOST должен указывать на тестовый кластер с ролями afisha_*. Нужны git, psql,
PostgreSQL 15+ и серверные зависимости. Команда ничего не меняет в имеющихся БД:
python db/tests/v014_to_v015_acceptance.py --admin-user postgres
"""
import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

import psycopg
from psycopg import sql
from jose import jwt

ROOT = Path(__file__).resolve().parents[2]
BASE = '0fba8b6641d506b9c3171a1112f6bdaeb99cae2c'
spec = importlib.util.spec_from_file_location('backup_acc', ROOT / 'db/tests/backup_restore_acceptance.py')
acc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acc)

OLD = r'''
from dataclasses import replace
from fastapi.testclient import TestClient
from app.core.config import load_settings
from app.main import create_app
import os
settings = load_settings()
assert settings.challenge_token_seconds == 300
seconds = int(os.environ['A11_CHALLENGE_SECONDS'])
if seconds != 300:
    settings = replace(settings, challenge_token_seconds=seconds)
with TestClient(create_app(settings)) as client:
    r = client.post('/api/v1/auth/login', json={'login':'admin','password':'Admin#2026'})
    assert r.status_code == 200 and r.json()['two_factor_required'], (r.status_code, r.json().get('code'))
    with open(os.environ['A11_TOKEN_FILE'], 'w', encoding='utf8') as f:
        f.write(r.json()['challenge_token'])
    assert r.json()['expires_in'] == seconds
'''
NEW = r'''
from fastapi.testclient import TestClient
from app.core import security
from app.main import create_app
import os
with open(os.environ['A11_TOKEN_FILE'], encoding='utf8') as f:
    old = f.read()
with TestClient(create_app()) as client:
    assert client.get('/api/v1/health/ready').status_code == 200
    r = client.post('/api/v1/auth/2fa/verify', json={'challenge_token':old,'code':security.totp_at('JBSWY3DPEHPK3PXP')})
    assert r.status_code == 401
    r = client.post('/api/v1/auth/login', json={'login':'admin','password':'Admin#2026'})
    assert r.status_code == 200 and r.json()['two_factor_required'], (r.status_code, r.json().get('code'))
    challenge = r.json()['challenge_token']
    code = security.totp_at('JBSWY3DPEHPK3PXP')
    r = client.post('/api/v1/auth/2fa/verify', json={'challenge_token':challenge,'code':code})
    assert r.status_code == 200, (r.status_code, r.json().get('code'))
    assert client.get('/api/v1/admin/settings', headers={'Authorization':'Bearer ' + r.json()['access_token']}).status_code == 200
    assert client.post('/api/v1/auth/2fa/verify', json={'challenge_token':challenge,'code':code}).status_code == 401
'''


def run(*args, **kwargs):
    r = subprocess.run(args, capture_output=True, text=True, **kwargs)
    if r.returncode:
        raise RuntimeError(f'{Path(args[0]).name} failed, exit={r.returncode}; вывод скрыт')
    return r.stdout


def user_env(database, token_file, directory):
    env = os.environ.copy()
    env.update({'AFISHA_DB_DSN': f'postgresql+psycopg://afisha_app@/{database}?host={env["PGHOST"]}',
                'AFISHA_SECRET_KEY': 'change_me_secret', 'AFISHA_JWT_SECRET': 'test-jwt-secret-0123456789-abcdefghijkl',
                'AFISHA_ENV': 'dev', 'AFISHA_SCHEDULER': '0', 'AFISHA_RATE_LIMIT': '0', 'AFISHA_AUTH_RATE_LIMIT': '0',
                'AFISHA_NO_AUTOAPP': '1', 'AFISHA_LOG_DIR': directory + '/logs', 'AFISHA_DATA_DIR': directory + '/data',
                'A11_TOKEN_FILE': str(token_file)})
    return env


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--admin-user', default='postgres')
    parser.add_argument('--challenge-seconds', type=int, default=300, help='по умолчанию штатный TTL V014 300 с')
    args = parser.parse_args()
    if args.challenge_seconds < 1:
        parser.error('challenge-seconds должен быть положительным')
    if not os.environ.get('PGHOST'):
        parser.error('PGHOST должен указывать на расходный кластер')
    database = 'a11_upgrade_' + uuid.uuid4().hex[:10]
    created = False
    with tempfile.TemporaryDirectory(prefix='a11-v014-upgrade-') as tmp:
        old = Path(tmp, 'old')
        old.mkdir()
        archive = Path(tmp, 'base.tar')
        with archive.open('wb') as out:
            subprocess.run(['git', 'archive', BASE], cwd=ROOT, stdout=out, check=True)
        run('tar', '-xf', str(archive), '-C', str(old))
        token = Path(tmp, 'challenge')
        token.touch(mode=0o600)
        try:
            with acc.connect(args.admin_user, 'postgres') as c:
                c.autocommit = True
                c.execute(sql.SQL("CREATE DATABASE {} OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'").format(sql.Identifier(database)))
                created = True
                c.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO afisha_app, afisha_readonly, afisha_backup').format(sql.Identifier(database)))
                c.execute(sql.SQL('ALTER DATABASE {} SET search_path=afisha,public').format(sql.Identifier(database)))
            run('psql', '-U', args.admin_user, '-d', database, '-v', 'ON_ERROR_STOP=1', '-c',
                'CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; GRANT USAGE ON SCHEMA public TO afisha_owner, afisha_app, afisha_readonly, afisha_backup; GRANT CREATE ON SCHEMA public TO afisha_owner')
            schema = 'SET ROLE afisha_owner;\n' + (old / 'db/out/afisha11_schema_full.sql').read_text(encoding='utf8')
            run('psql', '-U', args.admin_user, '-d', database, '-v', 'ON_ERROR_STOP=1', input=schema)
            run('psql', '-U', args.admin_user, '-d', database, '-v', 'ON_ERROR_STOP=1', '-f', str(old / 'db/out/seed_demo.sql'))
            with acc.connect(args.admin_user, database) as c:
                assert c.execute('SELECT max(version) FROM afisha.schema_migration').fetchone()[0] == 'V014'
                assert c.execute("SELECT two_factor_enabled AND two_factor_secret_enc IS NOT NULL FROM afisha.user_account WHERE login='admin'").fetchone()[0]
                assert c.execute('SELECT count(*) FROM afisha.event').fetchone()[0] > 0
            env = user_env(database, token, tmp)
            env['A11_CHALLENGE_SECONDS'] = str(args.challenge_seconds)
            run(sys.executable, '-c', OLD, cwd=old / 'server', env=env)  # завершает старый процесс
            before = acc.inspect_database(args.admin_user, database)[0]
            assert len(before) == 30
            before.pop('schema_migration')
            expires = int(jwt.get_unverified_claims(token.read_text(encoding='utf8'))['exp'])
            time.sleep(max(0, expires - time.time() + 1.1))
            env['AFISHA_DB_DSN'] = f'postgresql://afisha_owner@/{database}?host={env["PGHOST"]}'
            run(sys.executable, str(ROOT / 'db/tools/migrate.py'), 'up', '--to', 'V015', env=env)
            run(sys.executable, str(ROOT / 'db/tools/migrate.py'), 'verify', env=env)
            after = acc.inspect_database(args.admin_user, database)[0]
            for extra in ('schema_migration', 'two_factor_state', 'two_factor_challenge_used'):
                after.pop(extra)
            assert before == after, 'Строки исходных таблиц изменились при миграции'
            with acc.connect(args.admin_user, database) as c:
                assert c.execute('SELECT max(version) FROM afisha.schema_migration').fetchone()[0] == 'V015'
                assert c.execute("SELECT two_factor_enabled AND two_factor_secret_enc IS NOT NULL FROM afisha.user_account WHERE login='admin'").fetchone()[0]
            run(sys.executable, str(ROOT / 'db/tools/migrate.py'), 'up', '--to', 'V017', env=env)
            run(sys.executable, str(ROOT / 'db/tools/migrate.py'), 'verify', env=env)
            env = user_env(database, token, tmp)
            run(sys.executable, '-c', NEW, cwd=ROOT / 'server', env=env)
            print(f'V014 demo → V015: прежний процесс остановлен, challenge TTL {args.challenge_seconds} с истёк, данные 29 таблиц сохранены')
            print('После V017 новый процесс: старый challenge отклонён, действующая 2FA и админ-доступ работают, повтор отклонён')
        finally:
            if created:
                with acc.connect(args.admin_user, 'postgres') as c:
                    c.autocommit = True
                    c.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(database)))


if __name__ == '__main__':
    main()
