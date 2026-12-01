"""V018 only: exact approved artifacts, never infer trust from disk or DB."""
import hashlib
from pathlib import Path

ORIGINAL_UP = '942540607f46277bf8d34c49ad4626f28ad30f45f386380905194fc7ed39f0d9'
FIXED_UP = 'eb318bad54c9992c0ed5cd39ec4f27116f76127b131007c2173fcf2a8ec8164d'
ORIGINAL_DOWN = 'b471f322690a2a071cc3baa3a0ab8d15ca01ebab7c5bbe53752d8c75df7d3a5b'
COMPAT_HELPER = '553af3f8ca4bc57171c7df9beafdcb0ebded3792502056c779d07c08e6b30800'
APPROVED_UP = frozenset((ORIGINAL_UP, FIXED_UP))


def checked(path, expected):
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f'V018: изменён или не утверждён артефакт {Path(path).name}')
    return raw.decode('utf-8')


def body(sql):
    start = sql.index('CREATE FUNCTION fn_v018_change_title_type(target text)')
    start = sql.index('AS $fn$', start) + len('AS $fn$')
    end = sql.index('$fn$;', start)
    return sql[start:end]
