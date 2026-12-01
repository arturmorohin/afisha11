#!/usr/bin/env python3
"""V018: отрицательные SQL-пробы и положительный up/verify/down через мигратор.

Требуется собственный расходный кластер, PGHOST указывает на его Unix-сокет,
роли afisha_owner/afisha_app/afisha_readonly/afisha_backup уже существуют.
Создаёт и удаляет только новую базу с непредсказуемым именем. Отдельно требуются clean install и проверки policy/старого варианта.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import uuid

import psycopg
from psycopg import sql

from v017_to_v018_acceptance import snapshot

ROOT = Path(__file__).resolve().parents[2]
BASE = '5d2b4f99ce5fef18ded05118781eb70719e7a789'


def norm(s):
    # Только задокументированная внутренняя версия не является пользовательским свойством.
    s = dict(s)
    rows = []
    for row in s['cols']:
        row = list(row)
        if row[7] is not None:
            row[7] = [x for x in row[7] if not x.startswith('pg_attver=')] or None
        rows.append(tuple(row))
    s['cols'] = rows
    return s


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--admin-user', required=True)
    args = parser.parse_args()
    if not os.environ.get('PGHOST', '').startswith('/'):
        parser.error('PGHOST должен быть Unix-сокетом отдельного расходного кластера')
    db = 'a11_candidate_' + uuid.uuid4().hex[:12]
    created = False
    try:
        with psycopg.connect(user=args.admin_user, dbname='postgres', autocommit=True) as c:
            c.execute(sql.SQL("CREATE DATABASE {} OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'").format(sql.Identifier(db)))
            created = True
            c.execute(sql.SQL('ALTER DATABASE {} SET search_path=afisha,public').format(sql.Identifier(db)))
            c.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO afisha_app,afisha_readonly,afisha_backup').format(sql.Identifier(db)))
        with psycopg.connect(user=args.admin_user, dbname=db, autocommit=True) as c:
            c.execute('CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup; GRANT CREATE ON SCHEMA public TO afisha_owner')
        base = subprocess.run(['git', 'show', BASE + ':db/out/afisha11_schema_full.sql'], cwd=ROOT, check=True, capture_output=True, text=True).stdout
        with psycopg.connect(user=args.admin_user, dbname=db) as c:
            c.execute('SET ROLE afisha_owner'); c.execute(base)
            c.execute((ROOT / 'db/out/seed_demo.sql').read_text())
            c.execute('ALTER TABLE afisha.event ALTER COLUMN search_vector SET (n_distinct=0.5, n_distinct_inherited=0.25)')
            c.execute('ALTER TABLE afisha.event ALTER COLUMN search_vector SET STATISTICS 37')
            c.execute('GRANT SELECT (search_vector) ON afisha.event TO afisha_readonly')
        before = snapshot(args.admin_user, db)
        assert before['vector_ok'] and before['data']['event'][0] > 0
        old = (ROOT/'db/approved_v018/V018.original.up.sql').read_text()
        fixed = (ROOT/'db/src/V018_event_text_contract.pg_attver.up.sql').read_text()
        down = (ROOT/'db/approved_v018/V018.original.down.sql').read_text()
        with psycopg.connect(user=args.admin_user, dbname=db) as c:
            v = c.execute("SELECT current_setting('server_version_num')::int").fetchone()[0]
        if 150020 <= v < 160000:
            with psycopg.connect(user='afisha_owner', dbname=db) as c:
                try:
                    c.execute(old)
                    raise AssertionError('исходная V018 неожиданно прошла PG15.20')
                except psycopg.Error as exc:
                    assert 'свойства объектов не восстановлены точно' in str(exc), str(exc)
                    c.rollback()
            assert before == snapshot(args.admin_user, db), 'исходная V018 не откатилась'
            print('ORIGINAL_FAIL_AND_ROLLBACK=PASS', flush=True)
        # Новые недопустимые данные запрещают up, сохраняя саму строку и схему.
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            event_id, original_title = c.execute("SELECT id,title FROM afisha.event WHERE api_source_id IS NULL AND status='published' ORDER BY id LIMIT 1").fetchone()
            c.execute('UPDATE afisha.event SET title=%s WHERE id=%s', ('x', event_id))
        incompatible = snapshot(args.admin_user, db)
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            try:
                c.execute(fixed)
                raise AssertionError('недопустимое название принято')
            except psycopg.Error as exc:
                assert 'несовместимые события' in str(exc)
                c.rollback()
        assert incompatible == snapshot(args.admin_user, db)
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            c.execute('UPDATE afisha.event SET title=%s WHERE id=%s', (original_title, event_id))
        # Дополнительное представление — неизвестная зависимость, запрещающая up.
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            c.execute('CREATE VIEW afisha.candidate_extra_dependency AS SELECT search_vector FROM afisha.event')
        dependent = snapshot(args.admin_user, db)
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            try:
                c.execute(fixed)
                raise AssertionError('неизвестная зависимость принята')
            except psycopg.Error as exc:
                assert 'зависимост' in str(exc)
                c.rollback()
            assert c.execute("SELECT to_regclass('afisha.candidate_extra_dependency') IS NOT NULL").fetchone()[0]
            c.execute('DROP VIEW afisha.candidate_extra_dependency')
        assert dependent == snapshot(args.admin_user, db)
        # Снимок строки может содержать updated_at после двух UPDATE; берём новый baseline.
        before = snapshot(args.admin_user, db)
        print('INCOMPATIBLE_DATA_AND_DEPENDENCY_ROLLBACK=PASS', flush=True)
        # Отказ в конце миграции: DDL, вспомогательные функции и данные откатываются.
        bad = fixed.replace('    -- Отказ вместо приблизительного восстановления, даже если PostgreSQL принял DDL.',
                            "    RAISE EXCEPTION 'synthetic forced failure';\n    -- Отказ вместо приблизительного восстановления, даже если PostgreSQL принял DDL.")
        assert bad != fixed
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            try:
                c.execute(bad)
                raise AssertionError('нет ожидаемой ошибки')
            except psycopg.Error as exc:
                assert 'synthetic forced failure' in str(exc)
                c.rollback()
        assert before == snapshot(args.admin_user, db), 'принудительная ошибка не откатилась'
        print('FORCED_FAILURE_ROLLBACK=PASS', flush=True)
        env = os.environ.copy()
        env['AFISHA_DB_DSN'] = f"postgresql://afisha_owner@/{db}?host={env['PGHOST']}&port={env.get('PGPORT', '5432')}"
        tool = ROOT/'db/tools/migrate.py'
        def migrate(*arguments):
            result = subprocess.run([sys.executable, str(tool), *arguments], env=env, capture_output=True, text=True)
            if result.returncode:
                raise RuntimeError(f'migrate {arguments}: {result.stdout} {result.stderr}')
        migrate('up')
        migrate('verify')
        migrate('up')
        after = snapshot(args.admin_user, db)
        assert after['dtype'] == 'text' and after['vector_ok']
        for key in ('meta', 'cols', 'indexes', 'triggers', 'fts'):
            assert norm(before)[key] == norm(after)[key], key
        for key in before['data']:
            if key != 'schema_migration':
                assert before['data'][key] == after['data'][key], key
        print('CANDIDATE_UP_DATA_METADATA_FTS=PASS', flush=True)
        # Синтетическая несовместимость: подмена ограничения только в расходной БД,
        # затем строка >200. Down обязан откатить также DROP других ограничений.
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            c.execute('ALTER TABLE afisha.event DROP CONSTRAINT chk_event_title_raw_length')
            c.execute('ALTER TABLE afisha.event ADD CONSTRAINT chk_event_title_raw_length CHECK (true)')
            c.execute("UPDATE afisha.event SET title=rpad(title, 201, ' ') WHERE id=%s", (event_id,))
        long_title = snapshot(args.admin_user, db)
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            try:
                c.execute(down)
                raise AssertionError('длинная строка принята при down')
            except psycopg.Error as exc:
                assert 'длина title превышает 200 символов' in str(exc)
                c.rollback()
        assert long_title == snapshot(args.admin_user, db)
        with psycopg.connect(user='afisha_owner', dbname=db) as c:
            c.execute('UPDATE afisha.event SET title=%s WHERE id=%s', (original_title, event_id))
            c.execute('ALTER TABLE afisha.event DROP CONSTRAINT chk_event_title_raw_length')
            c.execute('ALTER TABLE afisha.event ADD CONSTRAINT chk_event_title_raw_length CHECK (char_length(title) <= 200)')
        # updated_at меняется при тестовых UPDATE; используем новую data-снимок.
        current = snapshot(args.admin_user, db)
        migrate('down', '--steps', '1')
        migrate('verify')
        final = norm(snapshot(args.admin_user, db))
        expected = norm(before)
        expected['data'] = dict(current['data'])
        expected['data']['schema_migration'] = before['data']['schema_migration']
        assert expected == final, 'down не восстановил данные и метаданные'
        print('INCOMPATIBLE_DOWN_ROLLBACK=PASS', flush=True)
        print('CANDIDATE_DOWN=PASS', flush=True)
    finally:
        if created:
            with psycopg.connect(user=args.admin_user, dbname='postgres', autocommit=True) as c:
                c.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(db)))
            print('DATABASE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    main()
