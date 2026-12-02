import json
import os
import stat
import pytest
from client.app.config import ConfigStore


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
    except (OSError, NotImplementedError): pytest.skip('нет возможности создать символическую ссылку')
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
