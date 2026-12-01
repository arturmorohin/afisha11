#!/usr/bin/env python3
"""Принятый полный install V018, затем новый verify/up/down/up без правки истории.

Нужен отдельный расходный кластер, роли afisha_* и сервер на котором исходный
V018 может применяться (например PG15.13 или PG17.11). Для перехода с PG15.13
на PG15.20 используйте pg15_minor_v018_policy.sh.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import uuid

import psycopg
from psycopg import sql
from v017_to_v018_acceptance import normalize_attver, snapshot

ROOT = Path(__file__).resolve().parents[2]
OLD_HEAD = '0e6712b12bb6af2dd52015f4eb2bb63f758edfbe'
OLD_HASH = '942540607f46277bf8d34c49ad4626f28ad30f45f386380905194fc7ed39f0d9'
FIXED_HASH = 'eb318bad54c9992c0ed5cd39ec4f27116f76127b131007c2173fcf2a8ec8164d'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--admin-user', required=True)
    args = parser.parse_args()
    if not os.environ.get('PGHOST', '').startswith('/'):
        parser.error('Нужен Unix-сокет расходного кластера')
    db = 'a11_old_' + uuid.uuid4().hex[:12]
    created = False
    try:
        with psycopg.connect(user=args.admin_user, dbname='postgres', autocommit=True) as c:
            c.execute(sql.SQL("CREATE DATABASE {} OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'").format(sql.Identifier(db)))
            created = True
            c.execute(sql.SQL('ALTER DATABASE {} SET search_path=afisha,public').format(sql.Identifier(db)))
            c.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO afisha_app,afisha_readonly,afisha_backup').format(sql.Identifier(db)))
        with psycopg.connect(user=args.admin_user, dbname=db, autocommit=True) as c:
            c.execute('CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup; GRANT CREATE ON SCHEMA public TO afisha_owner')
        old = subprocess.run(['git', 'show', OLD_HEAD + ':db/out/afisha11_schema_full.sql'], cwd=ROOT, check=True, capture_output=True, text=True).stdout
        with psycopg.connect(user=args.admin_user, dbname=db) as c:
            c.execute('SET ROLE afisha_owner'); c.execute(old)
            c.execute((ROOT/'db/out/seed_demo.sql').read_text(encoding='utf8'))
            c.execute('ALTER TABLE afisha.event ALTER COLUMN search_vector SET (n_distinct=0.5, n_distinct_inherited=0.25)')
        env = os.environ.copy()
        env['AFISHA_DB_DSN'] = f"postgresql://afisha_owner@/{db}?host={env['PGHOST']}&port={env.get('PGPORT', '5432')}"
        def run(*argv):
            p = subprocess.run([sys.executable, str(ROOT/'db/tools/migrate.py'), *argv], env=env, capture_output=True, text=True)
            if p.returncode: raise RuntimeError(f'{argv}: {p.stdout} {p.stderr}')
        before = snapshot(args.admin_user, db)
        assert before['versions'][-1] == ('V018', OLD_HASH) and before['vector_ok']
        run('verify'); run('up'); run('verify')
        assert before == snapshot(args.admin_user, db)
        print('ORIGINAL_VERIFY_NOOP_HISTORY_UNCHANGED=PASS', flush=True)
        # Verify проверяет хеши, но не фактическое тело функции в базе.
        # Подменяем helper только в синтетической БД и проверяем отказ down.
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            c.execute("CREATE OR REPLACE FUNCTION afisha.fn_v018_change_title_type(target text) RETURNS void LANGUAGE plpgsql AS $$ BEGIN NULL; END $$")
        tampered = snapshot(args.admin_user, db)
        run('verify')
        p = subprocess.run([sys.executable, str(ROOT/'db/tools/migrate.py'), 'down', '--steps', '1'], env=env, capture_output=True, text=True)
        assert p.returncode != 0 and 'функция отката не соответствует' in p.stdout + p.stderr
        assert tampered == snapshot(args.admin_user, db)
        source = (ROOT/'db/approved_v018/V018.original.up.sql').read_text(encoding='utf8')
        start = source.index('CREATE FUNCTION fn_v018_change_title_type(target text)')
        end = source.index('\n$fn$;', start) + len('\n$fn$;')
        original_helper = source[start:end].replace('CREATE FUNCTION ', 'CREATE OR REPLACE FUNCTION ', 1)
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            c.execute('SET search_path=afisha,public'); c.execute(original_helper)
        assert before == snapshot(args.admin_user, db)
        print('ORIGINAL_TAMPERED_HELPER_REJECTED=PASS', flush=True)
        # Проверяем rollback совместимого обработчика на строке с конечными пробелами:
        # ослабление CHECK делается только в расходной базе до попытки down.
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            event_id, title = c.execute("SELECT id,title FROM afisha.event WHERE api_source_id IS NULL AND status='published' ORDER BY id LIMIT 1").fetchone()
            c.execute('ALTER TABLE afisha.event DROP CONSTRAINT chk_event_title_raw_length')
            c.execute('ALTER TABLE afisha.event ADD CONSTRAINT chk_event_title_raw_length CHECK (true)')
            c.execute("UPDATE afisha.event SET title=rpad(title,201,' ') WHERE id=%s", (event_id,))
        invalid = snapshot(args.admin_user, db)
        p = subprocess.run([sys.executable, str(ROOT/'db/tools/migrate.py'), 'down', '--steps', '1'], env=env, capture_output=True, text=True)
        assert p.returncode != 0 and 'длина title превышает 200 символов' in p.stdout + p.stderr
        assert invalid == snapshot(args.admin_user, db)
        run('verify')
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            c.execute('UPDATE afisha.event SET title=%s WHERE id=%s', (title, event_id))
            c.execute('ALTER TABLE afisha.event DROP CONSTRAINT chk_event_title_raw_length')
            c.execute('ALTER TABLE afisha.event ADD CONSTRAINT chk_event_title_raw_length CHECK (char_length(title) <= 200)')
        before = snapshot(args.admin_user, db)
        assert before['versions'][-1] == ('V018', OLD_HASH)
        print('ORIGINAL_DOWN_INCOMPATIBLE_ROLLBACK=PASS', flush=True)
        run('down', '--steps', '1'); run('verify')
        down = snapshot(args.admin_user, db)
        assert down['dtype'] == 'character varying(200)' and down['versions'][-1][0] == 'V017'
        run('up'); run('verify')
        updated = snapshot(args.admin_user, db)
        assert updated['versions'][-1] == ('V018', FIXED_HASH)
        a, b = normalize_attver(before), normalize_attver(updated)
        for key in ('views', 'meta', 'cols', 'indexes', 'triggers', 'fts', 'dtype', 'expr', 'definitions', 'helper'):
            assert a[key] == b[key], key
        for key in a['data']:
            if key != 'schema_migration': assert a['data'][key] == b['data'][key], key
        print('ORIGINAL_DOWN_FIXED_UP_DATA_METADATA_FTS=PASS', flush=True)
    finally:
        if created:
            with psycopg.connect(user=args.admin_user, dbname='postgres', autocommit=True) as c:
                c.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(db)))
            print('DATABASE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    main()
