"""Автоматическое применение миграций при запуске (AFISHA_AUTO_MIGRATE=1).

Запускает раннер репозитория db/tools/migrate.py с командой up от имени владельца схемы (AFISHA_OWNER_DSN):
роль afisha_app, под которой работает сервер, менять структуру БД не может. Параметры подключения передаются
раннеру и стандартными переменными libpq (PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD), и в AFISHA_DB_DSN.
"""
import logging
import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy.engine import make_url

from ..core.config import Settings

log = logging.getLogger("afisha.migrate")


def repo_root() -> Path:
    # server/app/db/migrate.py -> корень репозитория на три уровня выше папки app
    return Path(__file__).resolve().parents[3]


def run_migrations(settings: Settings, timeout: int = 600) -> None:
    if not settings.owner_dsn:
        raise RuntimeError("AFISHA_AUTO_MIGRATE=1 требует AFISHA_OWNER_DSN — строку подключения владельца схемы (afisha_owner)")
    script = repo_root() / "db" / "tools" / "migrate.py"
    if not script.is_file():
        raise RuntimeError("Не найден раннер миграций %s" % script)
    url = make_url(settings.owner_dsn)
    env = dict(os.environ)
    env.update({
        "AFISHA_DB_DSN": url.set(drivername="postgresql").render_as_string(hide_password=False),
        "PGHOST": url.host or "", "PGPORT": str(url.port or 5432), "PGDATABASE": url.database or "",
        "PGUSER": url.username or "", "PGPASSWORD": url.password or "",
    })
    proc = subprocess.run([sys.executable, str(script), "up"], cwd=str(repo_root()), env=env, capture_output=True,
                          text=True, timeout=timeout)
    for line in (proc.stdout or "").splitlines():
        log.info("migrate: %s", line)
    if proc.returncode != 0:
        raise RuntimeError("Раннер миграций завершился с ошибкой (код %d): %s" % (proc.returncode, (proc.stderr or "").strip()[-500:]))
