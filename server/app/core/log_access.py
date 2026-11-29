"""Ограниченное по памяти и объёму чтение только штатных журналов приложения.

Каждый файл открывается без следования символическим ссылкам; чтение идёт с
снимка размера открытого дескриптора. Ротация между открытиями может пропустить
строки, но не даёт доступа к постороннему файлу. ZIP содержит очищенные записи.
"""
import json
import logging
import os
import re
import stat
import tempfile
import zipfile
from contextlib import ExitStack
from datetime import datetime, timezone
from typing import Any

from . import applog

CHUNK_BYTES = 8192
MAX_LINE_BYTES = 64 * 1024
MAX_SCAN_BYTES = 16 * 1024 * 1024
MAX_SCAN_LINES = 200_000
MAX_ZIP_OUTPUT_BYTES = 16 * 1024 * 1024
_EXTRA_SECRET_KEYS = {'passwd', 'email', 'phone', 'card', 'card_number', 'pan', 'cvc', 'cvv', 'code', 'x_api_key'}


def clean_value(value: Any, depth: int = 0) -> Any:
    from ..services.audit import _SENSITIVE
    if depth > 32:
        return '***'
    if isinstance(value, dict):
        def sensitive(key):
            if not isinstance(key, str):
                return False
            normalized = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', key).replace('-', '_').casefold()
            return normalized in (_SENSITIVE | _EXTRA_SECRET_KEYS)
        return {k: ('***' if sensitive(k) else clean_value(v, depth + 1)) for k, v in value.items()}
    if isinstance(value, list):
        return [clean_value(v, depth + 1) for v in value]
    if isinstance(value, str):
        return applog.mask_secrets(value)
    return value


def _record(raw: bytes) -> dict:
    text = raw.decode('utf-8', errors='replace').strip()
    try:
        result = json.loads(text)
        if not isinstance(result, dict):
            result = {'ts': None, 'level': 'INFO', 'logger': 'raw', 'msg': '[неструктурированная запись скрыта]'}
    except (ValueError, RecursionError):
        # Некорректная строка могла содержать обрезанный секрет: не выдаём её фрагмент.
        result = {'ts': None, 'level': 'INFO', 'logger': 'raw', 'msg': '[неструктурированная запись скрыта]'}
    return clean_value(result)


class _Budget:
    def __init__(self, lines):
        self.bytes_left = MAX_SCAN_BYTES
        self.lines_left = min(lines, MAX_SCAN_LINES)
        self.truncated = False
        self.oversized = 0


def _open_snapshots(stack: ExitStack, root: str):
    """Возвращает только обычные файлы allowlist, не ссылки и не жёсткие ссылки."""
    opened, seen = [], set()
    for n in range(applog.BACKUPS + 1):
        name = applog.LOG_FILE + ('.%d' % n if n else '')
        path = os.path.join(root, name)
        try:
            before = os.lstat(path)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                continue
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
            fd = os.open(path, flags)
            try:
                current = os.fstat(fd)
                if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1 or
                        (before.st_dev, before.st_ino) != (current.st_dev, current.st_ino)):
                    os.close(fd)
                    continue
                ident = (current.st_dev, current.st_ino)
                if ident in seen:
                    os.close(fd)
                    continue
                fh = stack.enter_context(os.fdopen(fd, 'rb'))
                seen.add(ident)
                opened.append((name, fh, current.st_size))
            except BaseException:
                os.close(fd)
                raise
        except (OSError, ValueError):
            continue
    return opened


def _reverse_lines(fh, size: int, budget: _Budget):
    """Обратное чтение по блокам; слишком длинные строки целиком пропускаются."""
    pos, pending, overflow = size, b'', False
    while pos > 0:
        if budget.bytes_left <= 0 or budget.lines_left <= 0:
            budget.truncated = True
            return
        take = min(CHUNK_BYTES, pos, budget.bytes_left)
        pos -= take
        fh.seek(pos)
        block = fh.read(take)
        budget.bytes_left -= take
        if len(block) != take:
            budget.truncated = True
            return
        pieces = block.split(b'\n')
        for part in reversed(pieces[1:]):
            if not overflow:
                if len(part) + len(pending) > MAX_LINE_BYTES:
                    overflow, pending = True, b''
                else:
                    pending = part + pending
            if overflow:
                budget.oversized += 1
                budget.truncated = True
            elif pending.strip():
                if budget.lines_left <= 0:
                    budget.truncated = True
                    return
                budget.lines_left -= 1
                yield pending
            pending, overflow = b'', False
        if not overflow:
            if len(pieces[0]) + len(pending) > MAX_LINE_BYTES:
                pending, overflow = b'', True
            else:
                pending = pieces[0] + pending
    if overflow:
        budget.oversized += 1
        budget.truncated = True
    elif pending.strip():
        if budget.lines_left <= 0:
            budget.truncated = True
        else:
            budget.lines_left -= 1
            yield pending


def _timestamp(value):
    try:
        dt = datetime.fromisoformat(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def read_log(log_dir, level=None, q=None, since=None, until=None, page=1, page_size=50, scan_limit=200000):
    min_level = applog._LEVEL_NO.get((level or 'DEBUG').upper(), logging.DEBUG)
    needle = q.casefold() if q else None
    offset, total, items = (page - 1) * page_size, 0, []
    budget = _Budget(scan_limit)
    with ExitStack() as stack:
        for _name, fh, size in _open_snapshots(stack, log_dir):
            for raw in _reverse_lines(fh, size, budget):
                rec = _record(raw)
                if applog._LEVEL_NO.get(str(rec.get('level', 'INFO')).upper(), logging.INFO) < min_level:
                    continue
                if needle and needle not in json.dumps(rec, ensure_ascii=False, default=str).casefold():
                    continue
                if since or until:
                    ts = _timestamp(rec.get('ts'))
                    if ts is None or (since and ts < since) or (until and ts > until):
                        continue
                if offset <= total < offset + page_size:
                    items.append(rec)
                total += 1
            if budget.bytes_left <= 0 or budget.lines_left <= 0:
                budget.truncated = True
                break
    return {'items': items, 'page': page, 'page_size': page_size, 'total': total,
            'pages': max(1, -(-total // page_size)), 'truncated': budget.truncated,
            'oversized_skipped': budget.oversized}


def zip_logs(log_dir):
    """ZIP в ограниченном временном файле, строки каждого журнала идут от новых к старым."""
    budget = _Budget(MAX_SCAN_LINES)
    output = tempfile.TemporaryFile(mode='w+b')
    try:
        with ExitStack() as stack:
            sources = _open_snapshots(stack, log_dir)
            if not sources:
                output.close()
                return None
            written = 0
            with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
                for name, fh, size in sources:
                    with archive.open(name, 'w') as dest:
                        for raw in _reverse_lines(fh, size, budget):
                            line = (json.dumps(_record(raw), ensure_ascii=False, default=str) + '\n').encode('utf-8')
                            if written + len(line) > MAX_ZIP_OUTPUT_BYTES:
                                budget.truncated = True
                                break
                            dest.write(line)
                            written += len(line)
                    if budget.bytes_left <= 0 or budget.lines_left <= 0 or written + MAX_LINE_BYTES > MAX_ZIP_OUTPUT_BYTES:
                        budget.truncated = True
                        break
                archive.writestr('manifest.json', json.dumps({'truncated': budget.truncated,
                    'oversized_skipped': budget.oversized, 'order': 'newest_first', 'max_scan_bytes': MAX_SCAN_BYTES,
                    'max_output_bytes': MAX_ZIP_OUTPUT_BYTES}, ensure_ascii=False))
        output.seek(0)
        return output
    except BaseException:
        output.close()
        raise
