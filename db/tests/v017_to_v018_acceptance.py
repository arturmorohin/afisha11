#!/usr/bin/env python3
"""V017→V018: расходная база; ошибки, зависимости, данные, метаданные и down/up.

PGHOST должен указывать на расходный изолированный кластер с ролями afisha_*.
Ни реальные учётные данные, ни пользовательские строки не печатаются.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import uuid

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
BASE = '5d2b4f99ce5fef18ded05118781eb70719e7a789'
VIEWS = ('v_event_catalog', 'v_event_sales', 'v_event_trash', 'v_order_summary', 'v_review_queue', 'v_user_ticket')


def run(*cmd, env=None, input=None, check=True):
    result = subprocess.run(cmd, text=True, input=input, capture_output=True, env=env, cwd=ROOT)
    if check and result.returncode:
        raise RuntimeError(f'{Path(cmd[0]).name}: код {result.returncode}; подробности скрыты')
    return result


def snapshot(admin, database):
    with psycopg.connect(user=admin, dbname=database) as conn:
        conn.execute('SET search_path=afisha,public')
        tables = [x[0] for x in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='afisha' ORDER BY 1")]
        data = {}
        for table in tables:
            data[table] = conn.execute(sql.SQL("SELECT count(*), md5(COALESCE(string_agg(md5(to_jsonb(t)::text),',' ORDER BY md5(to_jsonb(t)::text)),'')) FROM afisha.{} t").format(sql.Identifier(table))).fetchone()
        views = {}
        for name in VIEWS:
            views[name] = conn.execute(sql.SQL("SELECT count(*), md5(COALESCE(string_agg(md5(to_jsonb(t)::text),',' ORDER BY md5(to_jsonb(t)::text)),'')) FROM afisha.{} t").format(sql.Identifier(name))).fetchone()
        meta = conn.execute("""SELECT c.relname,c.relkind,pg_get_userbyid(c.relowner),c.relacl::text,c.reloptions,
                     obj_description(c.oid,'pg_class') FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                     WHERE n.nspname='afisha' AND c.relname = ANY(%s) ORDER BY c.relname""", (list(VIEWS)+['event','ft_event_search_vector','ft_event_title_trgm'],)).fetchall()
        cols = conn.execute("""SELECT c.relname,a.attname,a.attacl::text,a.attnotnull,a.attstattarget,a.attstorage,a.attcompression::text,
                     a.attoptions,col_description(c.oid,a.attnum) FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
                     JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='afisha' AND a.attnum>0 AND NOT a.attisdropped
                     AND (c.relname=ANY(%s) OR (c.relname='event' AND a.attname IN ('title','search_vector'))) ORDER BY 1,2""", (list(VIEWS),)).fetchall()
        indexes = conn.execute("SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='afisha' AND indexname IN ('ft_event_search_vector','ft_event_title_trgm') ORDER BY indexname").fetchall()
        triggers = conn.execute("""SELECT tgname,pg_get_triggerdef(oid),tgenabled,obj_description(oid,'pg_trigger')
            FROM pg_trigger WHERE tgrelid='afisha.event'::regclass AND NOT tgisinternal ORDER BY 1""").fetchall()
        versions = conn.execute('SELECT version,checksum FROM schema_migration ORDER BY version').fetchall()
        vector_ok = conn.execute("SELECT bool_and(search_vector = to_tsvector('russian',coalesce(title,'') || ' ' || coalesce(description,''))) FROM event").fetchone()[0]
        fts = conn.execute("SELECT count(*) FROM event WHERE search_vector @@ plainto_tsquery('russian','концерт')").fetchone()[0]
        dtype = conn.execute("SELECT format_type(atttypid,atttypmod) FROM pg_attribute WHERE attrelid='afisha.event'::regclass AND attname='title'").fetchone()[0]
        expr = conn.execute("SELECT pg_get_expr(adbin,adrelid) FROM pg_attrdef WHERE adrelid='afisha.event'::regclass AND adnum=(SELECT attnum FROM pg_attribute WHERE attrelid='afisha.event'::regclass AND attname='search_vector')").fetchone()[0]
        definitions = conn.execute("SELECT relname,pg_get_viewdef(oid,false) FROM pg_class WHERE oid=ANY(SELECT to_regclass('afisha.'||x) FROM unnest(%s::text[]) x) ORDER BY relname", (list(VIEWS),)).fetchall()
        helper = conn.execute("SELECT to_regprocedure('afisha.fn_v018_change_title_type(text)') IS NOT NULL, to_regprocedure('afisha.fn_event_strip(text)') IS NOT NULL").fetchone()
        helper_defs = conn.execute("""SELECT p.proname,pg_get_functiondef(p.oid),pg_get_userbyid(p.proowner),
                   p.proacl::text,obj_description(p.oid,'pg_proc') FROM pg_proc p
                   WHERE p.oid IN (to_regprocedure('afisha.fn_v018_change_title_type(text)'),
                                   to_regprocedure('afisha.fn_event_strip(text)')) ORDER BY p.proname""").fetchall()
        constraints = conn.execute("""SELECT conname,pg_get_constraintdef(oid),convalidated,obj_description(oid,'pg_constraint')
                    FROM pg_constraint WHERE conrelid='afisha.event'::regclass ORDER BY conname""").fetchall()
        return dict(data=data, views=views, meta=meta, cols=cols, indexes=indexes, triggers=triggers, versions=versions, vector_ok=vector_ok, fts=fts, dtype=dtype, expr=expr, definitions=definitions, helper=helper, helper_defs=helper_defs, constraints=constraints)


def normalize_attver(s):
    s = dict(s)
    cols = []
    for row in s['cols']:
        row = list(row)
        if row[7] is not None:
            row[7] = [x for x in row[7] if not x.startswith('pg_attver=')] or None
        cols.append(tuple(row))
    s['cols'] = cols
    return s


def assert_unchanged(a, b):
    assert a == b, 'после отказа изменились данные/метаданные/журнал'


def checkpoint(name):
    print('UPGRADE_STEP=' + name, flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--admin-user', default='postgres')
    args = parser.parse_args()
    if not os.environ.get('PGHOST'):
        parser.error('PGHOST должен указывать на расходный кластер')
    database = 'a11_v018_' + uuid.uuid4().hex[:12]
    created = False
    try:
        with psycopg.connect(user=args.admin_user, dbname='postgres', autocommit=True) as c:
            c.execute(sql.SQL("CREATE DATABASE {} OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'").format(sql.Identifier(database)))
            created = True
            c.execute(sql.SQL('ALTER DATABASE {} SET search_path=afisha,public').format(sql.Identifier(database)))
            c.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO afisha_app,afisha_readonly,afisha_backup').format(sql.Identifier(database)))
        run('psql','-X','-U',args.admin_user,'-d',database,'-v','ON_ERROR_STOP=1','-c',
            'CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup; GRANT CREATE ON SCHEMA public TO afisha_owner')
        old = run('git','show',BASE+':db/out/afisha11_schema_full.sql').stdout
        run('psql','-X','-U',args.admin_user,'-d',database,'-v','ON_ERROR_STOP=1',input='SET ROLE afisha_owner;\n'+old)
        run('psql','-X','-U',args.admin_user,'-d',database,'-v','ON_ERROR_STOP=1','-f',str(ROOT/'db/out/seed_demo.sql'))
        env=os.environ.copy(); env['AFISHA_DB_DSN']=f'postgresql://afisha_owner@/{database}?host={env["PGHOST"]}'
        tool=str(ROOT/'db/tools/migrate.py')

        def inject_statistics_mismatch(target):
            # Синтетически меняем уже восстановленное свойство перед проверкой IF.
            # Оригинальная защита должна остановить миграцию и откатить всю транзакцию.
            before_mismatch = snapshot(args.admin_user, database)
            # Проверяем SQL напрямую в отдельной транзакции: политика checksum
            # сознательно не позволяет скармливать мигратору изменённый файл.
            text = (ROOT/'db/out/migrations/V018__event_text_contract.up.sql').read_text(encoding='utf8')
            needle = '    -- Отказ вместо приблизительного восстановления, даже если PostgreSQL принял DDL.'
            assert text.count(needle) == 1
            injected = text.replace(needle, f'    ALTER TABLE afisha.event ALTER COLUMN search_vector SET STATISTICS {target};\n' + needle)
            with psycopg.connect(user='afisha_owner', dbname=database) as c:
                try:
                    c.execute(injected)
                    raise AssertionError('синтетическое расхождение свойств не обнаружено')
                except psycopg.Error as exc:
                    assert 'свойства объектов не восстановлены точно' in str(exc)
                    c.rollback()
            assert_unchanged(before_mismatch, snapshot(args.admin_user, database))

        # По умолчанию PG15/16 возвращает -1, а PG17+ — NULL. Оба значения
        # должны сохраняться без переназначения и без ложного отказа.
        checkpoint('default_statistics_mismatch_rollback_and_up_down')
        default_before = snapshot(args.admin_user, database)
        with psycopg.connect(user='afisha_owner', dbname=database) as c:
            target, version = c.execute("SELECT attstattarget, current_setting('server_version_num')::int FROM pg_attribute WHERE attrelid='afisha.event'::regclass AND attname='search_vector'").fetchone()
            assert target == (None if version >= 170000 else -1), (target, version)
        inject_statistics_mismatch(37)
        run(sys.executable,tool,'up',env=env); run(sys.executable,tool,'verify',env=env)
        default_after = snapshot(args.admin_user, database)
        for key in ('views', 'meta', 'cols', 'indexes', 'triggers', 'fts'):
            assert normalize_attver(default_before)[key] == normalize_attver(default_after)[key], ('default', key)
        for key in default_before['data']:
            if key != 'schema_migration': assert default_before['data'][key] == default_after['data'][key], ('default', key)
        run(sys.executable,tool,'down','--steps','1',env=env)
        assert_unchanged(normalize_attver(default_before), normalize_attver(snapshot(args.admin_user, database)))
        # Проверяем нестандартные, но поддерживаемые ACL/комментарии/options, а не только defaults.
        with psycopg.connect(user='afisha_owner',dbname=database) as c:
            c.execute("COMMENT ON COLUMN afisha.v_event_catalog.title IS 'synthetic column comment'")
            c.execute("COMMENT ON COLUMN afisha.event.search_vector IS 'synthetic vector comment'")
            c.execute("COMMENT ON INDEX afisha.ft_event_search_vector IS 'synthetic index comment'")
            c.execute("COMMENT ON TRIGGER trg_event_audit ON afisha.event IS 'synthetic trigger comment'")
            c.execute('ALTER VIEW afisha.v_event_catalog SET (security_barrier=true)')
            c.execute('GRANT SELECT (title) ON afisha.v_event_catalog TO afisha_app WITH GRANT OPTION')
            c.execute('GRANT SELECT (search_vector) ON afisha.event TO afisha_readonly')
            c.execute('ALTER TABLE afisha.event ALTER COLUMN search_vector SET STATISTICS 37')
        baseline=snapshot(args.admin_user,database)
        assert baseline['dtype']=='character varying(200)' and baseline['vector_ok'] is True
        checkpoint('incompatible_data_rollback')
        # Несовместимые данные: короткое название, короткое и NULL-описание опубликованного события.
        # Маркер не должен попадать в диагностику; V018 данные не исправляет.
        marker='secret_marker_'+uuid.uuid4().hex
        with psycopg.connect(user='afisha_owner',dbname=database) as c:
            originals=c.execute("SELECT id,title,description FROM afisha.event WHERE api_source_id IS NULL AND status='published' ORDER BY id LIMIT 3").fetchall()
            assert len(originals)==3
            c.execute("UPDATE afisha.event SET title='abc', description=%s WHERE id=%s",(marker,originals[0][0]))
            c.execute("UPDATE afisha.event SET description='tiny' WHERE id=%s",(originals[1][0],))
            c.execute("UPDATE afisha.event SET description=NULL WHERE id=%s",(originals[2][0],))
        invalid=snapshot(args.admin_user,database)
        p=run(sys.executable,tool,'up',env=env,check=False)
        assert p.returncode != 0 and marker not in p.stdout+p.stderr and 'V018' in p.stdout+p.stderr
        assert_unchanged(invalid,snapshot(args.admin_user,database))
        with psycopg.connect(user='afisha_owner',dbname=database) as c:
            for eid,title,description in originals:
                c.execute("UPDATE afisha.event SET title=%s,description=%s WHERE id=%s",(title,description,eid))
        checkpoint('unknown_dependencies_rollback')
        # Неизвестный зависимый объект должен вызвать предварительный отказ.
        with psycopg.connect(user='afisha_owner',dbname=database) as c:
            c.execute('CREATE VIEW afisha.extra_v018_probe AS SELECT title FROM afisha.event')
        unknown=snapshot(args.admin_user,database)
        p=run(sys.executable,tool,'up',env=env,check=False)
        assert p.returncode != 0 and 'зависимост' in (p.stdout+p.stderr)
        assert_unchanged(unknown,snapshot(args.admin_user,database))
        with psycopg.connect(user='afisha_owner',dbname=database) as c:
            assert c.execute("SELECT to_regclass('afisha.extra_v018_probe') IS NOT NULL").fetchone()[0]
            c.execute('DROP VIEW afisha.extra_v018_probe RESTRICT')
        with psycopg.connect(user='afisha_owner',dbname=database) as c:
            c.execute('CREATE VIEW afisha.extra_v018_probe AS SELECT title FROM afisha.v_event_catalog')
        nested=snapshot(args.admin_user,database)
        p=run(sys.executable,tool,'up',env=env,check=False)
        assert p.returncode != 0 and 'зависимост' in (p.stdout+p.stderr)
        assert_unchanged(nested,snapshot(args.admin_user,database))
        with psycopg.connect(user='afisha_owner',dbname=database) as c:
            assert c.execute("SELECT to_regclass('afisha.extra_v018_probe') IS NOT NULL").fetchone()[0]
            c.execute('DROP VIEW afisha.extra_v018_probe RESTRICT')
        checkpoint('explicit_statistics_mismatch_rollback_and_injected_failure')
        before=snapshot(args.admin_user,database)
        # Проверка сравнения и rollback для явного значения (37 → default).
        inject_statistics_mismatch(-1)
        # Инъекция ошибки ПОСЛЕ удаления view/триггеров/search_vector в копии runner и миграции.
        text=(ROOT/'db/out/migrations/V018__event_text_contract.up.sql').read_text(encoding='utf8')
        needle='    ALTER TABLE afisha.event DROP COLUMN search_vector RESTRICT;'
        assert text.count(needle)==1
        injected=text.replace(needle,needle+"\n    RAISE EXCEPTION 'synthetic rollback probe';")
        with psycopg.connect(user='afisha_owner',dbname=database) as c:
            try:
                c.execute(injected)
                raise AssertionError('принудительная ошибка не возникла')
            except psycopg.Error as exc:
                assert 'synthetic rollback probe' in str(exc)
                c.rollback()
        assert_unchanged(before,snapshot(args.admin_user,database))
        checkpoint('explicit_statistics_up_verify_fts_down_up')
        run(sys.executable,tool,'up',env=env); run(sys.executable,tool,'verify',env=env)
        after=snapshot(args.admin_user,database)
        assert after['dtype']=='text' and after['vector_ok'] is True
        with psycopg.connect(user='afisha_owner', dbname=database) as c:
            c.execute('SET LOCAL enable_seqscan=off')
            plan = '\n'.join(row[0] for row in c.execute("EXPLAIN SELECT id FROM afisha.event WHERE search_vector @@ plainto_tsquery('russian','концерт')"))
            assert 'ft_event_search_vector' in plan
            assert c.execute("SELECT bool_and(search_vector=to_tsvector('russian',coalesce(title,'')||' '||coalesce(description,''))) FROM afisha.event").fetchone()[0]
        for key in ('views','meta','cols','indexes','triggers','fts'):
            assert normalize_attver(before)[key]==normalize_attver(after)[key], key
        for key in before['data']:
            if key != 'schema_migration': assert before['data'][key] == after['data'][key], key
        assert after['versions'][:-1] == before['versions'] and after['versions'][-1][0]=='V018'
        run(sys.executable,tool,'down','--steps','1',env=env)
        down=snapshot(args.admin_user,database)
        assert_unchanged(normalize_attver(before), normalize_attver(down))
        run(sys.executable,tool,'up',env=env);run(sys.executable,tool,'verify',env=env)
        checkpoint('complete')
        print('V017→V018: совместимые данные, строки, результаты view, FTS, индексы, ACL, комментарии, опции, триггеры; отказ данных и неизвестной зависимости; инъекция ошибки с полным rollback; down/up и verify — OK')
    finally:
        if created:
            with psycopg.connect(user=args.admin_user,dbname='postgres',autocommit=True) as c:
                c.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(database)))


if __name__=='__main__':
    main()
