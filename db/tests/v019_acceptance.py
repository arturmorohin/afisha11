#!/usr/bin/env python3
"""V018→V019 и защищённый откат на ТОЛЬКО расходной БД стенда pt27_event_stand."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import psycopg

ROOT = Path(__file__).resolve().parents[2]
assert os.environ.get('PGHOST', '').startswith('/home/user/afisha11/.agent-work/')
assert os.environ.get('PGPORT') == '55442'
DSN = 'postgresql://afisha_owner@/afisha_check?host=' + os.environ['PGHOST'] + '&port=' + os.environ['PGPORT']
env = dict(os.environ, AFISHA_DB_DSN=DSN)


def migrate(*args, ok=True):
    p = subprocess.run([sys.executable, str(ROOT / 'db/tools/migrate.py'), *args], env=env, capture_output=True, text=True)
    if (p.returncode == 0) != ok:
        raise AssertionError('migrate %s unexpected exit %s: %s' % (args, p.returncode, p.stdout + p.stderr))
    return p


def query(sql):
    with psycopg.connect(DSN) as c:
        return c.execute(sql).fetchall()


def snapshot(v019):
    projection = "to_jsonb(e)-'source_fetched_at'-'source_stale'" if v019 else 'to_jsonb(e)'
    data = query("SELECT %s FROM afisha.event e ORDER BY id" % projection)
    structures = query("""SELECT c.relowner::regrole::text, c.relacl::text,
         has_table_privilege('afisha_app',c.oid,'SELECT,INSERT,UPDATE,DELETE'),
         has_table_privilege('afisha_readonly',c.oid,'SELECT')
      FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='afisha' AND c.relname='event'""")
    triggers = query("SELECT tgname FROM pg_trigger WHERE tgrelid='afisha.event'::regclass AND NOT tgisinternal ORDER BY tgname")
    views = query("SELECT viewname FROM pg_views WHERE schemaname='afisha' ORDER BY viewname")
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest(), structures, triggers, views


# Начальная clean V019, затем честный V018 через штатный мигратор и настоящие demo-данные.
assert query('SELECT max(version) FROM afisha.schema_migration')[0][0] == 'V019'
migrate('verify'); migrate('down', '--steps', '1'); migrate('verify')
assert query('SELECT max(version) FROM afisha.schema_migration')[0][0] == 'V018'
subprocess.run(['psql', '-X', '-q', '-v', 'ON_ERROR_STOP=1', '-d', 'afisha_check', '-f', str(ROOT / 'db/out/seed_demo.sql')], env=os.environ, check=True, stdout=subprocess.DEVNULL)
before = snapshot(False)
assert query('SELECT count(*) FROM afisha.event')[0][0] > 0
migrate('up'); migrate('verify')
assert query('SELECT max(version) FROM afisha.schema_migration')[0][0] == 'V019'
assert before == snapshot(True)
assert query('SELECT count(*) FROM afisha.event WHERE source_fetched_at IS NOT NULL OR source_stale IS NOT NULL')[0][0] == 0
# Блокировка потери метаданных должна откатить всю транзакцию и сохранить запись миграции.
with psycopg.connect(DSN) as c:
    row = c.execute("UPDATE afisha.event SET source_fetched_at='2020-01-01T00:00:00Z',source_stale=true WHERE id=(SELECT min(id) FROM afisha.event WHERE api_source_id IS NOT NULL) RETURNING id,source_fetched_at,source_stale").fetchone()
    assert row
failed = migrate('down', '--steps', '1', ok=False)
assert 'V019' in failed.stdout + failed.stderr
assert query('SELECT max(version) FROM afisha.schema_migration')[0][0] == 'V019'
assert query('SELECT source_fetched_at,source_stale FROM afisha.event WHERE id=%d' % row[0])[0] == row[1:]
assert before == snapshot(True)
migrate('verify')
# Только на этой расходной базе явно очищаем synthetic метаданные; содержимое событий сохраняется.
with psycopg.connect(DSN) as c:
    c.execute('UPDATE afisha.event SET source_fetched_at=NULL,source_stale=NULL WHERE id=%s', (row[0],))
migrate('down', '--steps', '1'); migrate('verify')
assert before == snapshot(False)
migrate('up'); migrate('verify')
assert before == snapshot(True)
print('V019=PASS clean/V018_demo_upgrade/verify/guarded_down/data_acl_owner_triggers_views/down/up')
