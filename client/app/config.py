"""Только адрес сервера: никакой пользовательской информации или токенов."""
import json
import os
from pathlib import Path
import stat
import tempfile

from .api import server_url


def _on_windows():
    return os.name == 'nt'


def default_config_path():
    if _on_windows():
        base = os.environ.get('APPDATA')
        root = Path(base) if base and Path(base).is_absolute() else Path.home() / 'AppData' / 'Roaming'
    else:
        base = os.environ.get('XDG_CONFIG_HOME')
        root = Path(base) if base and Path(base).is_absolute() else Path.home() / '.config'
    return root / 'afisha11' / 'client.json'


def _redirects_path(path):
    """Отказ симлинкам и Windows reparse points (в том числе junction)."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
    )


class ConfigStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else default_config_path()

    def load(self):
        try:
            if _redirects_path(self.path) or _redirects_path(self.path.parent):
                return ''
            if _on_windows():
                from .windows_security import assert_safe, assert_safe_ancestors
                assert_safe_ancestors(self.path.parent)
                assert_safe(self.path.parent)
                assert_safe(self.path)
            info = self.path.stat()
            parent = self.path.parent.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
                return ''
            if not _on_windows() and (info.st_uid != os.getuid() or parent.st_uid != os.getuid()
                                    or stat.S_IMODE(info.st_mode) & 0o077 or stat.S_IMODE(parent.st_mode) & 0o077):
                return ''
            with self.path.open('r', encoding='utf8') as f:
                config = json.load(f)
            if not isinstance(config, dict) or not isinstance(config.get('server_url'), str):
                return ''
            return server_url(config['server_url'])
        except (OSError, ValueError, TypeError, UnicodeError):
            return ''

    def save(self, url):
        normalized = server_url(url)
        if _redirects_path(self.path):
            raise OSError('Ссылка вместо файла настроек')
        if _on_windows():
            from .windows_security import assert_safe, assert_safe_ancestors, create_private_directory
            assert_safe_ancestors(self.path.parent)
            if not self.path.parent.exists():
                create_private_directory(self.path.parent)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if _redirects_path(self.path.parent):
            raise OSError('Ссылка вместо каталога настроек')
        if _on_windows():
            assert_safe(self.path.parent)
            if self.path.exists():
                assert_safe(self.path)
        if not _on_windows() and (self.path.parent.stat().st_uid != os.getuid() or stat.S_IMODE(self.path.parent.stat().st_mode) & 0o077):
            raise OSError('Небезопасные права каталога настроек')
        fd, temporary = tempfile.mkstemp(prefix='.client-', dir=self.path.parent)
        try:
            if not _on_windows():
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='utf8') as f:
                json.dump({'server_url': normalized}, f, ensure_ascii=False)
                f.write('\n')
            if _redirects_path(self.path):
                raise OSError('Ссылка вместо файла настроек')
            if _on_windows():
                assert_safe_ancestors(self.path.parent)
                assert_safe(self.path.parent)
                assert_safe(temporary)
                if self.path.exists():
                    assert_safe(self.path)
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
