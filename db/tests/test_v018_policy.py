"""Адресная проверка узкой политики V018 без правки журнала БД."""
import importlib.util
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'db'))
import v018_policy as policy

spec = importlib.util.spec_from_file_location('afisha_migrate', ROOT / 'db/tools/migrate.py')
migrate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migrate)


def test_exact_variants_only_and_other_versions_unchanged():
    it = next(x for x in migrate.load() if x['version'] == 'V018')
    assert it['checksum'] == policy.FIXED_UP
    assert migrate.checksum_matches(it, policy.FIXED_UP)
    assert migrate.checksum_matches(it, policy.ORIGINAL_UP)
    assert not migrate.checksum_matches(it, '0' * 64)
    other = {'version': 'V017', 'checksum': 'a' * 64}
    assert migrate.checksum_matches(other, 'a' * 64)
    assert not migrate.checksum_matches(other, policy.ORIGINAL_UP)


@pytest.mark.parametrize('relative', [
    'approved_v018/V018.original.up.sql', 'approved_v018/V018.original.down.sql',
    'approved_v018/V018.compat_helper.sql', 'out/migrations/V018__event_text_contract.up.sql',
    'out/migrations/V018__event_text_contract.down.sql',
])
@pytest.mark.parametrize('mutation', ['change', 'remove'])
def test_corrupt_or_missing_v018_artifact_is_rejected(tmp_path, relative, mutation):
    shutil.copytree(ROOT / 'db/out/migrations', tmp_path / 'db/out/migrations')
    shutil.copytree(ROOT / 'db/approved_v018', tmp_path / 'db/approved_v018')
    shutil.copytree(ROOT / 'db/tools', tmp_path / 'db/tools')
    shutil.copy(ROOT / 'db/v018_policy.py', tmp_path / 'db/v018_policy.py')
    path = tmp_path / 'db' / relative
    if mutation == 'change':
        path.write_bytes(path.read_bytes() + b'-- changed\n')
    else:
        path.unlink()
    clone_spec = importlib.util.spec_from_file_location('afisha_migrate_clone', tmp_path / 'db/tools/migrate.py')
    clone = importlib.util.module_from_spec(clone_spec)
    clone_spec.loader.exec_module(clone)
    with pytest.raises((ValueError, FileNotFoundError)):
        clone.load()


class FakeCursor:
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def execute(self, sql, *args): self.commands.append(sql)
    def __init__(self): self.commands = []


class FakeConn:
    def __init__(self): self.cur = FakeCursor(); self.commits = 0
    def cursor(self): return self.cur
    def commit(self): self.commits += 1


def test_unknown_history_rejected_before_bootstrap_or_down():
    conn = FakeConn()
    with mock.patch.object(migrate, 'applied', return_value={'V018': ('0' * 64, None)}):
        with pytest.raises(SystemExit):
            migrate.cmd_up(conn, SimpleNamespace(to=None))
        with pytest.raises(SystemExit):
            migrate.cmd_down(conn, SimpleNamespace(steps=1))
        with pytest.raises(SystemExit) as e:
            migrate.cmd_verify(conn, None)
        assert e.value.code == 1
    assert conn.commits == 0 and conn.cur.commands == []


def test_compat_helper_is_exactly_the_fixed_function():
    it = next(x for x in migrate.load() if x['version'] == 'V018')
    fixed = it['up']
    start = fixed.index('CREATE FUNCTION fn_v018_change_title_type(target text)')
    end = fixed.index('\n$fn$;', start) + len('\n$fn$;')
    assert it['v018_compat'] == fixed[start:end].replace('CREATE FUNCTION ', 'CREATE OR REPLACE FUNCTION ', 1)


def test_down_rejects_changed_historical_row():
    it = next(x for x in migrate.load() if x['version'] == 'V018')
    cur = FakeCursor()
    cur.fetchone = lambda: (policy.FIXED_UP,)
    with pytest.raises(ValueError, match='запись миграции изменилась'):
        migrate.v018_prepare_down(cur, it, policy.ORIGINAL_UP)
    assert all('CREATE OR REPLACE' not in statement for statement in cur.commands)


def test_actual_helper_state_must_match_the_historical_variant():
    it = next(x for x in migrate.load() if x['version'] == 'V018')
    cur = FakeCursor()
    rows = iter([(policy.ORIGINAL_UP,), ('not the approved helper', True, True, 'plpgsql', True, 'f', 'v', 'u', False, False, False, None)])
    cur.fetchone = lambda: next(rows)
    with pytest.raises(ValueError, match='функция отката'):
        migrate.v018_prepare_down(cur, it, policy.ORIGINAL_UP)
    assert all('CREATE OR REPLACE' not in statement for statement in cur.commands)
