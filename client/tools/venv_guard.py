"""Проверка конкретного окружения; только tzdata может потребовать установки."""
import importlib.metadata
import json
import re
import sys
from pathlib import Path


def compare(path, version_getter=importlib.metadata.version):
    differences = []
    for line in Path(path).read_text(encoding='utf8').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        m = re.fullmatch(r'([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+-]+)', line)
        if not m:
            raise ValueError('invalid pinned requirements')
        name, expected = m.groups()
        try:
            found = version_getter(name)
        except importlib.metadata.PackageNotFoundError:
            found = None
        if found != expected:
            differences.append({'name': name, 'expected': expected, 'installed': found})
    return differences


def main():
    if sys.prefix == sys.base_prefix:
        print('VENV=FAIL: не venv', file=sys.stderr)
        return 12
    if sys.platform != 'win32' or sys.implementation.name != 'cpython' or not ((3, 11) <= sys.version_info[:2] <= (3, 13)):
        print('VENV=FAIL: нужна Windows CPython 3.11–3.13', file=sys.stderr)
        return 12
    import platform
    if platform.machine().lower() not in ('amd64', 'x86_64') or sys.maxsize <= 2**32:
        print('VENV=FAIL: нужен 64-битный x86_64 Python', file=sys.stderr)
        return 12
    diff = compare('client/requirements-windows-acceptance.txt')
    print(json.dumps({'python': sys.version.split()[0], 'differences': diff}, ensure_ascii=False))
    if any(item['name'].lower() != 'tzdata' for item in diff):
        return 11
    return 10 if diff else 0


if __name__ == '__main__':
    sys.exit(main())
