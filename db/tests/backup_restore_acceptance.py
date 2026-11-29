#!/usr/bin/env python3
"""Проверка полного цикла на расходном PostgreSQL. Нужны psycopg, серверные зависимости и pg_* в PATH.

PGHOST должен указывать на тестовый кластер с установленными ролями afisha_*.
Запуск из корня: python db/tests/backup_restore_acceptance.py --admin-user postgres
Создаются и удаляются две временные БД; никакая существующая БД не изменяется.
"""
import argparse
import importlib.util
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import uuid

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / 'db'


def cmd(*args, **kwargs):
    r = subprocess.run(args, text=True, capture_output=True, **kwargs)
    if r.returncode:
        raise RuntimeError(f'{Path(args[0]).name}: exit {r.returncode}; вывод скрыт во избежание утечек')
    return r.stdout


def connect(admin, database):
    return psycopg.connect(user=admin, dbname=database)


def inspect_database(admin, database):
    with connect(admin, database) as c, c.cursor() as cur:
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='afisha' ORDER BY 1")
        tables = [r[0] for r in cur.fetchall()]
        rows = {}
        for name in tables:
            cur.execute(sql.SQL("SELECT count(*), md5(COALESCE(string_agg(md5(to_jsonb(t)::text), ',' ORDER BY md5(to_jsonb(t)::text)),'')) FROM afisha.{} t").format(sql.Identifier(name)))
            rows[name] = cur.fetchone()
        queries = [
            "SELECT datlocprovider,datcollate,datctype FROM pg_database WHERE datname=current_database()",
            "SELECT lower('ЁЖ')",
            "SELECT nspname,pg_get_userbyid(nspowner),nspacl::text FROM pg_namespace WHERE nspname='afisha'",
            "SELECT pg_get_userbyid(d.defaclrole),d.defaclobjtype,d.defaclacl::text FROM pg_default_acl d JOIN pg_namespace n ON n.oid=d.defaclnamespace WHERE n.nspname='afisha' ORDER BY 1,2",
            "SELECT c.relname,c.relkind,pg_get_userbyid(c.relowner),c.relacl::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='afisha' AND c.relkind IN ('r','p','v','m','S') ORDER BY 1",
            "SELECT p.proname,pg_get_function_identity_arguments(p.oid),pg_get_userbyid(p.proowner),p.proacl::text FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='afisha' ORDER BY 1,2",
            "SELECT sequencename,last_value FROM pg_sequences WHERE schemaname='afisha' ORDER BY 1",
            "SELECT role.rolname,c.relname,c.relkind,perm,has_table_privilege(role.oid,c.oid,perm) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace CROSS JOIN pg_roles role CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) perm WHERE n.nspname='afisha' AND c.relkind IN ('r','p','v','m') AND role.rolname IN ('afisha_app','afisha_readonly','afisha_backup','afisha_owner') ORDER BY 1,2,3,4",
            "SELECT role.rolname,c.relname,perm,has_sequence_privilege(role.oid,c.oid,perm) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace CROSS JOIN pg_roles role CROSS JOIN unnest(ARRAY['USAGE','SELECT','UPDATE']) perm WHERE n.nspname='afisha' AND c.relkind='S' AND role.rolname IN ('afisha_app','afisha_readonly','afisha_backup','afisha_owner') ORDER BY 1,2,3",
            "SELECT role.rolname,c.relname,a.attname,perm,has_column_privilege(role.oid,c.oid,a.attnum,perm) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid CROSS JOIN pg_roles role CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) perm WHERE n.nspname='afisha' AND c.relkind IN ('r','p','v','m') AND a.attnum>0 AND NOT a.attisdropped AND role.rolname IN ('afisha_app','afisha_readonly','afisha_backup','afisha_owner') ORDER BY 1,2,3,4",
            "SELECT role.rolname,p.proname,pg_get_function_identity_arguments(p.oid),has_function_privilege(role.oid,p.oid,'EXECUTE') FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace CROSS JOIN pg_roles role WHERE n.nspname='afisha' AND role.rolname IN ('afisha_app','afisha_readonly','afisha_backup','afisha_owner') ORDER BY 1,2,3",
        ]
        comparisons = []
        for query in queries:
            cur.execute(query)
            comparisons.append(cur.fetchall())
        return rows, comparisons


def start_server(database):
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    env = os.environ.copy()
    env.update({'AFISHA_DB_DSN': f'postgresql+psycopg://afisha_app@/{database}?host={env["PGHOST"]}',
                'AFISHA_SECRET_KEY': 'discardable-key-for-tests', 'AFISHA_JWT_SECRET': 'discardable-jwt-key-for-tests-012345',
                'AFISHA_SCHEDULER': '0', 'AFISHA_RATE_LIMIT': '0', 'AFISHA_AUTH_RATE_LIMIT': '0', 'AFISHA_ENV': 'dev'})
    with tempfile.TemporaryDirectory(prefix='a11-server-') as tmp:
        env['AFISHA_DATA_DIR'] = tmp + '/data'
        env['AFISHA_LOG_DIR'] = tmp + '/logs'
        with open(os.devnull, 'wb') as null:
            proc = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', str(port)],
                                    cwd=ROOT / 'server', env=env, stdout=null, stderr=null)
            try:
                import urllib.request
                for _ in range(100):
                    if proc.poll() is not None:
                        raise RuntimeError('Сервер завершился до готовности')
                    try:
                        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/v1/health/ready', timeout=1) as response:
                            if response.status == 200:
                                return
                    except OSError:
                        time.sleep(.1)
                raise RuntimeError('Сервер не стал готов')
            finally:
                proc.terminate()
                proc.wait(timeout=10)


def next_migration(database):
    spec = importlib.util.spec_from_file_location('migrate_acceptance', DB / 'tools/migrate.py')
    migrate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migrate)
    with tempfile.TemporaryDirectory(prefix='a11-migrations-') as directory:
        for src in (DB / 'out/migrations').glob('V*'):
            shutil.copy(src, directory)
        Path(directory, 'V017__acceptance_probe.up.sql').write_text('CREATE TABLE acceptance_probe (id integer PRIMARY KEY);', encoding='utf-8')
        Path(directory, 'V017__acceptance_probe.down.sql').write_text('DROP TABLE acceptance_probe;', encoding='utf-8')
        migrate.MIG_DIR = directory
        with psycopg.connect(user='afisha_owner', dbname=database) as conn:
            migrate.cmd_up(conn, SimpleNamespace(to='V017'))
            with conn.cursor() as cur:
                cur.execute("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid='afisha.acceptance_probe'::regclass")
                assert cur.fetchone()[0] == 'afisha_owner'
                cur.execute("SELECT version FROM afisha.schema_migration WHERE version='V017'")
                assert cur.fetchone() == ('V017',)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--admin-user', default='postgres')
    a = parser.parse_args()
    if not os.environ.get('PGHOST'):
        parser.error('PGHOST должен указывать на расходный PostgreSQL')
    suffix = uuid.uuid4().hex[:10]
    source, target = 'a11_source_' + suffix, 'a11_restore_' + suffix
    databases = []
    with tempfile.TemporaryDirectory(prefix='a11-backup-') as directory:
        try:
            with connect(a.admin_user, 'postgres') as c:
                c.autocommit = True
                c.execute(sql.SQL("CREATE DATABASE {} OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'").format(sql.Identifier(source)))
                databases.append(source)
                c.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO afisha_app, afisha_readonly, afisha_backup').format(sql.Identifier(source)))
                c.execute(sql.SQL('ALTER DATABASE {} SET search_path=afisha,public').format(sql.Identifier(source)))
            cmd('psql', '-U', a.admin_user, '-d', source, '-v', 'ON_ERROR_STOP=1', '-c', 'CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT USAGE ON SCHEMA public TO afisha_owner, afisha_app, afisha_readonly, afisha_backup; GRANT CREATE ON SCHEMA public TO afisha_owner')
            schema = 'SET ROLE afisha_owner;\n' + (DB / 'out/afisha11_schema_full.sql').read_text(encoding='utf-8')
            cmd('psql', '-U', a.admin_user, '-d', source, '-v', 'ON_ERROR_STOP=1', input=schema)
            cmd('psql', '-U', a.admin_user, '-d', source, '-f', str(DB / 'tests/backup_consistent_fixture.sql'))
            common = [sys.executable, str(DB / 'tools/backup.py')]
            options = ['--db', source, '--dir', directory, '--admin-user', a.admin_user]
            cmd(*(common + ['backup'] + options))
            cmd(*(common + ['verify'] + options))
            with connect(a.admin_user, 'postgres') as c:
                if c.execute('SELECT 1 FROM pg_database WHERE datname=%s', (target,)).fetchone():
                    raise RuntimeError('Случайное имя целевой базы занято')
            databases.append(target)
            cmd(*(common + ['restore'] + options + ['--target-db', target]))
            left, right = inspect_database(a.admin_user, source), inspect_database(a.admin_user, target)
            assert left[0] == right[0], 'Не совпали отпечатки строк'
            assert left[1] == right[1], 'Не совпали владельцы, последовательности или права'
            print(f'Строки {len(left[0])} таблиц, владельцы, ACL, последовательности и эффективные права совпали')
            start_server(target)
            print('Сервер на восстановленной БД: health/ready 200')
            cmd('psql', '-U', a.admin_user, '-d', target, '-f', str(DB / 'tests/privileges_test.sql'))
            print('SQL-проверки прикладных прав пройдены на согласованном наборе')
            next_migration(target)
            print('Следующая тестовая миграция применена штатным владельцем')
        finally:
            with connect(a.admin_user, 'postgres') as c:
                c.autocommit = True
                for name in reversed(databases):
                    c.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))


if __name__ == '__main__':
    main()
