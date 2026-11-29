"""Файловые блокировки жизненного цикла задач и временных загрузок.

Ограниченное число постоянных файлов блокировки: удалять их нельзя, иначе новый
процесс может заблокировать другой inode. Все процессы должны видеть один data_dir
на файловой системе с поддержкой межпроцессных блокировок.
"""
import hashlib
from pathlib import Path

from filelock import FileLock, UnixFileLock, WindowsFileLock

from .context import get_settings

STRIPES = 128


def _lock(kind: str, stripe: int) -> FileLock:
    if FileLock not in (UnixFileLock, WindowsFileLock):
        # SoftFileLock удаляет lock-файл и не даёт нужной гарантии для нашего
        # протокола; предупреждение библиотеки недостаточно — отказываем явно.
        raise RuntimeError("Не поддерживается системная файловая блокировка")
    directory = Path(get_settings().data_dir) / ".file-locks" / kind
    directory.mkdir(parents=True, exist_ok=True)
    # Ответ FileResponse исполняется в другом потоке относительно обработчика.
    return FileLock(directory / ("%03d.lock" % stripe), thread_local=False)


def job_stripe(job_id: int) -> int:
    return int(job_id) % STRIPES


def job_lock(job_id: int) -> FileLock:
    return _lock("jobs", job_stripe(job_id))


def upload_lock(name: str) -> FileLock:
    stripe = int.from_bytes(hashlib.sha256(name.encode("utf-8")).digest()[:8], "big") % STRIPES
    return _lock("uploads", stripe)
