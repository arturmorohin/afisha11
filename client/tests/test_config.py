import json
import os
import stat
import pytest
from client.app.config import ConfigStore
from pathlib import Path


def test_only_valid_server_url_is_saved(tmp_path):
    store = ConfigStore(tmp_path / 'config' / 'client.json')
    assert store.load() == ''
    store.save('https://example.test:443/')
    assert store.load() == 'https://example.test:443'
    data = json.loads(store.path.read_text(encoding='utf8'))
    assert data == {'server_url': 'https://example.test:443'}
    if os.name != 'nt':
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
        assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700


def test_invalid_or_corrupt_settings_never_restore(tmp_path):
    store = ConfigStore(tmp_path / 'config' / 'client.json')
    with pytest.raises(ValueError): store.save('http://example.test')
    with pytest.raises(ValueError): store.save('https://user:pass@example.test')
    assert not store.path.exists()
    store.path.parent.mkdir()
    store.path.write_text('{"server_url":"https://user:pass@example.test"}')
    assert store.load() == ''
    store.path.write_text('{not-json')
    assert store.load() == ''


def test_config_rejects_symlink(tmp_path):
    store = ConfigStore(tmp_path / 'client.json')
    other = tmp_path / 'other'; other.write_text('original')
    try: store.path.symlink_to(other)
    except (OSError, NotImplementedError):
        if os.name == 'nt': pytest.skip('Windows: символьная ссылка недоступна без дополнительных прав')
        raise
    assert store.load() == ''
    with pytest.raises(OSError): store.save('https://example.test')
    assert other.read_text() == 'original'


def test_insecure_permissions_do_not_restore(tmp_path):
    if os.name == 'nt': pytest.skip('права ACL Windows проверяются отдельно')
    store = ConfigStore(tmp_path / 'config' / 'client.json')
    store.save('https://example.test')
    store.path.chmod(0o666)
    assert store.load() == ''
    store.path.chmod(0o600)
    store.path.parent.chmod(0o777)
    assert store.load() == ''
    with pytest.raises(OSError): store.save('https://example.test')


def test_reparse_attribute_rejected_without_following(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from client.app.config import _redirects_path
    fake = tmp_path / 'fake'
    monkeypatch.setattr(type(fake), 'lstat', lambda self: SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400))
    assert _redirects_path(fake)


@pytest.mark.skipif(os.name != 'nt', reason='Windows junction проверяется только на Windows')
def test_windows_config_rejects_junction(tmp_path):
    import subprocess
    target = tmp_path / 'actual'; target.mkdir()
    existing = target / 'client.json'; existing.write_text('original', encoding='utf8')
    junction = tmp_path / 'junction'
    # cmd.exe имеет собственный синтаксис; запрещаем метасимволы вместо
    # подстановки непроверенного пути в командную строку.
    for path in (junction, target):
        assert not any(c in str(path) for c in '"&|<>^%!\r\n'), 'Небезопасный временный путь'
    cmd = str(Path(os.environ['SystemRoot']) / 'System32' / 'cmd.exe')
    result = subprocess.run([cmd, '/d', '/s', '/c', f'mklink /J "{junction}" "{target}"'],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, 'Не удалось создать тестовый NTFS junction; не повышайте привилегии автоматически'
    try:
        store = ConfigStore(junction / 'client.json')
        assert store.load() == ''
        with pytest.raises(OSError): store.save('https://example.test')
        assert existing.read_text(encoding='utf8') == 'original'
    finally:
        os.rmdir(junction)
