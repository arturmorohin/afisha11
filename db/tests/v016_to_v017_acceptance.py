#!/usr/bin/env python3
"""Настоящий переход с зафиксированного V016 demo, в отдельной расходной БД."""
import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
BASE = '55d6102f8fc908f0cd400b551b7e00fb1fa722a4'
spec = importlib.util.spec_from_file_location('backup_acc', ROOT / 'db/tests/backup_restore_acceptance.py')
acc = importlib.util.module_from_spec(spec); spec.loader.exec_module(acc)


def run(*cmd, **kwargs):
    result = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    if result.returncode:
        raise RuntimeError(f'{Path(cmd[0]).name}: ошибка {result.returncode}, вывод скрыт')
    return result.stdout


def main():
    parser = argparse.ArgumentParser(); parser.add_argument('--admin-user', default='postgres'); args = parser.parse_args()
    if not os.environ.get('PGHOST'):
        parser.error('PGHOST должен указывать на расходный кластер')
    database = 'a11_v017_' + uuid.uuid4().hex[:10]; created = False
    with tempfile.TemporaryDirectory(prefix='a11-v017-') as tmp:
        old = Path(tmp) / 'old'; old.mkdir(); archive = Path(tmp) / 'old.tar'
        with archive.open('wb') as out:
            subprocess.run(['git', 'archive', BASE], cwd=ROOT, stdout=out, check=True)
        run('tar', '-xf', str(archive), '-C', str(old))
        try:
            with acc.connect(args.admin_user, 'postgres') as c:
                c.autocommit = True
                c.execute(sql.SQL("CREATE DATABASE {} OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'").format(sql.Identifier(database)))
                created = True
                c.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO afisha_app, afisha_readonly, afisha_backup').format(sql.Identifier(database)))
                c.execute(sql.SQL('ALTER DATABASE {} SET search_path=afisha,public').format(sql.Identifier(database)))
            run('psql', '-U', args.admin_user, '-d', database, '-v', 'ON_ERROR_STOP=1', '-c', 'CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; GRANT USAGE ON SCHEMA public TO afisha_owner, afisha_app, afisha_readonly, afisha_backup; GRANT CREATE ON SCHEMA public TO afisha_owner')
            schema = 'SET ROLE afisha_owner;\n' + (old / 'db/out/afisha11_schema_full.sql').read_text(encoding='utf8')
            run('psql', '-U', args.admin_user, '-d', database, '-v', 'ON_ERROR_STOP=1', input=schema)
            run('psql', '-U', args.admin_user, '-d', database, '-v', 'ON_ERROR_STOP=1', '-f', str(old / 'db/out/seed_demo.sql'))
            # Непустой результат оплаты также должен пережить обновление.
            with acc.connect(args.admin_user, database) as c:
                assert c.execute('SELECT max(version) FROM afisha.schema_migration').fetchone()[0] == 'V016'
                c.execute("""INSERT INTO afisha.payment_idempotency(user_id,key_hash,fingerprint,expires_at,status_code,response_body)
                    SELECT id,repeat('a',64),repeat('b',64),now()+interval '1 day',200,'{"id":123}'::jsonb
                    FROM afisha.user_account ORDER BY id LIMIT 1""")
            before = acc.inspect_database(args.admin_user, database)[0]; assert len(before) == 33
            before.pop('schema_migration')
            env = os.environ.copy(); env['AFISHA_DB_DSN'] = f'postgresql://afisha_owner@/{database}?host={env["PGHOST"]}'
            tool = str(ROOT / 'db/tools/migrate.py')
            run(sys.executable, tool, 'up', '--to', 'V017', env=env); run(sys.executable, tool, 'verify', env=env)
            after = acc.inspect_database(args.admin_user, database)[0]; after.pop('schema_migration')
            assert after.pop('order_creation_idempotency')[0] == 0 and before == after
            with acc.connect(args.admin_user, database) as c:
                assert c.execute('SELECT max(version) FROM afisha.schema_migration').fetchone()[0] == 'V017'
                assert c.execute("SELECT NOT has_table_privilege('afisha_readonly','afisha.order_creation_idempotency','SELECT')").fetchone()[0]
                assert c.execute("SELECT has_table_privilege('afisha_app','afisha.order_creation_idempotency','SELECT,INSERT,UPDATE,DELETE')").fetchone()[0]
                assert c.execute('SELECT count(*) FROM afisha.payment_idempotency').fetchone()[0] == 1
            acc.start_server(database)
            run(sys.executable, tool, 'down', '--steps', '1', env=env)
            with acc.connect(args.admin_user, database) as c:
                assert c.execute('SELECT count(*) FROM afisha.payment_idempotency').fetchone()[0] == 1
                assert c.execute("SELECT to_regclass('afisha.order_creation_idempotency') IS NULL").fetchone()[0]
            run(sys.executable, tool, 'up', '--to', 'V017', env=env); run(sys.executable, tool, 'verify', env=env)
            print('V016 demo → V017: 32 прежние таблицы сохранили отпечатки; запись оплаты, ACL, readiness, down/up и verify проверены')
        finally:
            if created:
                with acc.connect(args.admin_user, 'postgres') as c:
                    c.autocommit = True; c.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(database)))

if __name__ == '__main__':
    main()
