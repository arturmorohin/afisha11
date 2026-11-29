"""Регрессии инструментов backup без обращения к боевой БД."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

path = Path(__file__).resolve().parents[2] / 'db' / 'tools' / 'backup.py'
spec = importlib.util.spec_from_file_location('backup_tool', path)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


def args(tmp_path, daily=2, weekly=2):
    return SimpleNamespace(dir=str(tmp_path), db='afisha11', keep_daily=daily, keep_weekly=weekly)


def make_copy(tmp_path, date, *, verified=False, db='afisha11'):
    fn = tmp_path / f'{db}_{date}_120000.dump'
    fn.write_bytes(('dump ' + date).encode())
    digest = backup.sha256(fn)
    meta = {'file': fn.name, 'db': db, 'sha256': digest, 'counts': {'city': 5}}
    if verified:
        meta['verified_sha256'] = digest
    Path(str(fn) + '.json').write_text(json.dumps(meta))
    return fn


def test_zero_zero_keeps_all_and_negative_rejected(tmp_path):
    files = [make_copy(tmp_path, day, verified=True) for day in ('20260101', '20260108')]
    backup.rotate(args(tmp_path, 0, 0))
    assert all(f.exists() and Path(str(f) + '.json').exists() for f in files)
    with pytest.raises(SystemExit):
        backup.rotate(args(tmp_path, -1, 1))
    assert all(f.exists() for f in files)


def test_rotation_retains_last_verified_and_ignores_other_databases(tmp_path):
    f = [make_copy(tmp_path, day, verified=(day == '20260101')) for day in ('20260101', '20260108', '20260109', '20260110', '20260115', '20260116')]
    other = make_copy(tmp_path, '20260101', db='other')
    backup.rotate(args(tmp_path))
    assert [x.name for x in f if x.exists()] == [f[0].name, f[1].name, f[4].name, f[5].name]
    assert other.exists() and Path(str(other) + '.json').exists()
    assert not Path(str(f[2]) + '.json').exists()


def test_rotation_without_verified_copy_never_deletes(tmp_path):
    verified = make_copy(tmp_path, '20260101', verified=True)
    newer = make_copy(tmp_path, '20260108')
    verified.write_bytes(b'changed')  # повреждение инвалидирует старую отметку
    backup.rotate(args(tmp_path, 1, 0))
    assert verified.exists() and newer.exists()


def test_latest_is_scoped_to_database(tmp_path):
    one = make_copy(tmp_path, '20260101')
    make_copy(tmp_path, '20270101', db='other')
    a = args(tmp_path)
    a.file = None
    assert backup.latest(a) == str(one)


def test_nonzero_restore_exit_is_rejected_without_echoing_secrets(monkeypatch):
    monkeypatch.setattr(backup.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=17, stdout='', stderr='password=secret-value role bad does not exist'))
    with pytest.raises(SystemExit) as exc:
        backup.restore_archive('admin', 'testdb', '/tmp/test.dump')
    message = str(exc.value)
    assert 'pg_restore' in message and '17' in message and 'роль' in message.lower()
    assert 'secret-value' not in message


def test_file_hash_mismatch_rejected_before_restore(tmp_path):
    f = make_copy(tmp_path, '20260101')
    meta = backup.read_meta(str(f), 'afisha11')
    f.write_bytes(b'corrupt')
    with pytest.raises(SystemExit, match='контрольная сумма'):
        backup.check_hash(str(f), meta)


def test_legacy_backup_requires_explicit_locale():
    a = SimpleNamespace(lc_collate=None, lc_ctype=None)
    with pytest.raises(SystemExit, match='нет локали'):
        backup.restore_locale({}, a)
    a.lc_collate, a.lc_ctype = 'C', 'C.UTF-8'
    locale = backup.restore_locale({}, a)
    assert locale == {'provider': 'c', 'collate': 'C', 'ctype': 'C.UTF-8'}
    with pytest.raises(SystemExit, match='не совпадают'):
        backup.restore_locale({'locale': {'provider': 'c', 'collate': 'C', 'ctype': 'C'}}, a)


def test_reject_unsafe_or_unsupported_locale():
    a = SimpleNamespace(lc_collate=None, lc_ctype=None)
    for locale in ({'provider': 'i', 'collate': 'C', 'ctype': 'C'},
                   {'provider': 'c', 'collate': "C'; SELECT 1;--", 'ctype': 'C'}):
        with pytest.raises(SystemExit):
            backup.restore_locale({'locale': locale}, a)
