"""Проверяет право создавать ссылку только в собственном временном каталоге."""
import sys
from pathlib import Path


def main(path):
    root = Path(path)
    target = root / 'link-target'
    link = root / 'link-test'
    if target.exists() or link.exists() or link.is_symlink():
        return 1
    try:
        target.write_text('x', encoding='ascii')
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            return 3
        return 0
    finally:
        if link.is_symlink():
            link.unlink()
        if target.exists():
            target.unlink()


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
