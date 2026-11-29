#!/usr/bin/env python3
"""Проверка локали на временных БД Debian: C и C.utf8. Нужны тестовый PGHOST и существующие роли afisha_*."""
import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('backup_acc', ROOT / 'db/tests/backup_restore_acceptance.py')
acc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acc)

CHECK = r'''
from fastapi.testclient import TestClient
from app.main import create_app
import os
expected = os.environ['A11_EXPECT']
if expected == 'invalid':
    try:
        with TestClient(create_app()):
            raise AssertionError('Неподходящая локаль была принята')
    except RuntimeError as exc:
        assert 'Локаль базы' in str(exc) and 'кириллице' in str(exc)
else:
    with TestClient(create_app()) as client:
        response = client.get('/api/v1/health/ready')
        assert response.status_code == 200 and response.json()['locale'] == 'ok'
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--admin-user', default='postgres')
    args = ap.parse_args()
    if not os.environ.get('PGHOST'):
        ap.error('Нужен PGHOST расходного кластера')
    suffix = uuid.uuid4().hex[:10]
    databases = []
    with tempfile.TemporaryDirectory(prefix='a11-locale-') as tmp:
        try:
            for ctype, expected in [('C', 'invalid'), ('C.utf8', 'valid')]:
                name = 'a11_locale_' + expected + '_' + suffix
                with acc.connect(args.admin_user, 'postgres') as c:
                    c.autocommit = True
                    c.execute(sql.SQL("CREATE DATABASE {} OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE {}").format(sql.Identifier(name), sql.Literal(ctype)))
                    databases.append(name)
                    c.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO afisha_app').format(sql.Identifier(name)))
                    c.execute(sql.SQL('ALTER DATABASE {} SET search_path=afisha,public').format(sql.Identifier(name)))
                if expected == 'valid':
                    acc.cmd('psql', '-U', args.admin_user, '-d', name, '-v', 'ON_ERROR_STOP=1', '-c', 'CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; GRANT USAGE ON SCHEMA public TO afisha_owner, afisha_app, afisha_readonly, afisha_backup; GRANT CREATE ON SCHEMA public TO afisha_owner')
                    schema = 'SET ROLE afisha_owner;\n' + (ROOT / 'db/out/afisha11_schema_full.sql').read_text(encoding='utf8')
                    acc.cmd('psql', '-U', args.admin_user, '-d', name, '-v', 'ON_ERROR_STOP=1', input=schema)
                with psycopg.connect(user=args.admin_user, dbname=name) as c:
                    lower, matches = c.execute("SELECT lower('ЁЖ'), 'ЁЖ' ILIKE 'ёж'").fetchone()
                    assert (lower == 'ёж' and matches) == (expected == 'valid')
                env = os.environ.copy()
                env.update({'AFISHA_DB_DSN': f'postgresql+psycopg://afisha_app@/{name}?host={env["PGHOST"]}',
                            'AFISHA_SECRET_KEY': 'discardable-key-for-tests', 'AFISHA_JWT_SECRET': 'discardable-jwt-key-for-tests-012345',
                            'AFISHA_ENV': 'dev', 'AFISHA_SCHEDULER': '0', 'AFISHA_NO_AUTOAPP': '1', 'A11_EXPECT': expected,
                            'AFISHA_LOG_DIR': tmp + '/logs', 'AFISHA_DATA_DIR': tmp + '/data'})
                result = subprocess.run([sys.executable, '-c', CHECK], cwd=ROOT / 'server', env=env, capture_output=True, text=True)
                if result.returncode:
                    raise RuntimeError(f'Проверка {ctype} не прошла, exit={result.returncode}; вывод скрыт')
                print(f'LC_CTYPE={ctype}: ' + ('неподходящая локаль отклонена с объяснением' if expected == 'invalid' else 'локаль принята, readiness=200'))
        finally:
            with acc.connect(args.admin_user, 'postgres') as c:
                c.autocommit = True
                for name in reversed(databases):
                    c.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))

if __name__ == '__main__':
    main()
