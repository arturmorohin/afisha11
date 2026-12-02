"""Win32 ACL assertions: real Windows tests are never simulated on Linux."""
import os
import subprocess
from pathlib import Path
import pytest
from client.app import windows_security
from client.app.config import ConfigStore
from client.app.windows_acl_policy import evaluate


def test_adapter_rejects_untrusted_and_accepts_safe(monkeypatch):
    user = 'S-1-5-21-1-2-3-1001'
    def ace(sid, mask):
        return dict(sid=sid, mask=mask, access='allow', inherited=False, inherit_only=False,
                    object_inherit=False, container_inherit=False)
    data = dict(current_sid=user, owner_sid=user, elevated=False, is_directory=True, dacl_present=True,
                aces=[ace(user, 0x1f01ff)])
    monkeypatch.setattr(windows_security, 'snapshot', lambda path: data)
    windows_security.assert_safe('unused')
    data['aces'].append(ace('S-1-1-0', 0x40000))
    with pytest.raises(OSError, match='UNTRUSTED_CHANGE'):
        windows_security.assert_safe('unused')


@pytest.mark.skipif(os.name != 'nt', reason='Windows ACL проверяются только на Windows')
def test_windows_config_private_creation_and_unsafe_existing_dacl(tmp_path):
    good = tmp_path / 'new-settings'
    store = ConfigStore(good / 'client.json')
    store.save('https://example.test')
    assert store.load() == 'https://example.test'
    assert evaluate(windows_security.snapshot(good))['acceptable']
    assert evaluate(windows_security.snapshot(store.path))['acceptable']

    bad = tmp_path / 'unsafe-settings'
    windows_security.create_private_directory(bad)
    target = bad / 'client.json'; target.write_text('original', encoding='utf8')
    exe = Path(os.environ['SystemRoot']) / 'System32' / 'icacls.exe'
    result = subprocess.run([str(exe), str(bad), '/grant', '*S-1-1-0:(OI)(CI)F'],
                            capture_output=True, timeout=20)
    assert result.returncode == 0, 'Не удалось добавить контрольный ACE в собственном тестовом каталоге'
    assert not evaluate(windows_security.snapshot(bad))['acceptable']
    assert ConfigStore(target).load() == ''
    with pytest.raises(OSError):
        ConfigStore(target).save('https://example.test')
    assert target.read_text(encoding='utf8') == 'original'


def test_config_windows_path_fails_closed_on_acl_and_ancestor(monkeypatch, tmp_path):
    import client.app.config as config
    monkeypatch.setattr(config, '_on_windows', lambda: True)
    state = {'bad': None, 'ancestors': False}
    def assert_safe(path):
        if Path(path) == state['bad']:
            raise OSError('UNTRUSTED_WRITE_OR_CONTROL')
    def ancestors(path):
        if state['ancestors']:
            raise OSError('UNTRUSTED_ANCESTOR_REPLACE_OR_CONTROL')
    monkeypatch.setattr(windows_security, 'assert_safe', assert_safe)
    monkeypatch.setattr(windows_security, 'assert_safe_ancestors', ancestors)
    monkeypatch.setattr(windows_security, 'create_private_directory', lambda path: Path(path).mkdir())
    store = ConfigStore(tmp_path / 'settings' / 'client.json')
    store.save('https://example.test')
    assert store.load() == 'https://example.test'
    original = store.path.read_bytes()
    for bad in (store.path.parent, store.path):
        state['bad'] = bad
        assert store.load() == ''
        with pytest.raises(OSError, match='UNTRUSTED'):
            store.save('https://different.test')
        assert store.path.read_bytes() == original
    state['bad'] = None; state['ancestors'] = True
    assert store.load() == ''
    with pytest.raises(OSError, match='ANCESTOR'):
        store.save('https://different.test')
    assert store.path.read_bytes() == original


@pytest.mark.skipif(os.name != 'nt', reason='Windows ACL проверяются только на Windows')
def test_windows_config_known_ancestor_refusal(tmp_path):
    """Фактический отказ в данной цепочке; безопасная цепочка не является доказательством отказа."""
    store = ConfigStore(tmp_path / 'protected' / 'client.json')
    windows_security.create_private_directory(store.path.parent)
    store.path.write_text('{"server_url":"https://example.test"}\n', encoding='utf8')
    before = store.path.read_bytes()
    try:
        windows_security.assert_safe_ancestors(store.path.parent)
    except OSError as exc:
        if 'UNTRUSTED_DELETE_CHILD_OR_CONTROL' not in str(exc):
            raise
    else:
        pytest.skip('В этой цепочке нет известного отказа предка; прежние ACL могли измениться')
    assert store.load() == ''
    with pytest.raises(OSError, match='UNTRUSTED_DELETE_CHILD_OR_CONTROL'):
        store.save('https://different.test')
    assert store.path.read_bytes() == before
