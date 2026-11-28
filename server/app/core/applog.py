"""Журнал приложения: структурированные записи JSON с ротацией (10 МБ, 10 файлов), чтение и выгрузка.

Пароли, токены и ключи в журнал не попадают: сообщения проходят через фильтр маскирования (требование 4.10 ТЗ).
Уровень меняется без перезапуска (PUT /admin/logs/level).
"""
import contextvars
import json
import logging
import logging.handlers
import os
import re
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

LOG_NAME = "afisha"
LOG_FILE = "afisha.log"
MAX_BYTES = 10 * 1024 * 1024
BACKUPS = 10
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
_LEVEL_NO = {name: getattr(logging, name) for name in LEVELS}

request_id_var: contextvars.ContextVar = contextvars.ContextVar("request_id", default=None)
user_id_var: contextvars.ContextVar = contextvars.ContextVar("user_id", default=None)

_SECRET_RE = re.compile(
    r"""(?ix)
    (?P<key>"?(?:password|passwd|new_password|current_password|secret|token|access_token|refresh_token|challenge_token|
        gateway_token|api[_-]?key|authorization|code)"?\s*[:=]\s*)
    (?P<val>"[^"]*"|'[^']*'|Bearer\s+\S+|[^\s,;&}\]]+)
    """
)
_EXTRA_FIELDS = ("method", "path", "status", "duration_ms", "ip", "user_id", "code", "job_id", "source")
_HANDLER_TAG = "_afisha_handler"


def mask_secrets(text: str) -> str:
    """Заменяет значения паролей, токенов и ключей в тексте на ***."""
    return _SECRET_RE.sub(lambda m: m.group("key") + "***", text)


class SecretFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - сообщение с неверными аргументами не должно ломать журнал
            message = str(record.msg)
        masked = mask_secrets(message)
        if masked != message:
            record.msg, record.args = masked, ()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data: Dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        rid = getattr(record, "request_id", None) or request_id_var.get()
        if rid:
            data["request_id"] = rid
        for field in _EXTRA_FIELDS:
            value = getattr(record, field, None)
            if value is None and field == "user_id":
                value = user_id_var.get()
            if value is not None:
                data[field] = value
        if record.exc_info:
            data["exc"] = mask_secrets(self.formatException(record.exc_info))
        return json.dumps(data, ensure_ascii=False, default=str)


def setup_logging(log_dir: str, level: str = "INFO", console: bool = True) -> logging.Logger:
    """Настраивает журнал «afisha»; повторный вызов заменяет прежние обработчики (важно для тестов)."""
    logger = logging.getLogger(LOG_NAME)
    for handler in list(logger.handlers):
        if getattr(handler, _HANDLER_TAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(_LEVEL_NO.get(level.upper(), logging.INFO))
    logger.propagate = False

    formatter = JsonFormatter()
    handlers: List[logging.Handler] = []
    if log_dir:
        os.makedirs(log_dir, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            os.path.join(log_dir, LOG_FILE), maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
        handlers.append(fh)
    if console:
        handlers.append(logging.StreamHandler(sys.stderr))
    for handler in handlers:
        handler.setFormatter(formatter)
        handler.addFilter(SecretFilter())
        setattr(handler, _HANDLER_TAG, True)
        logger.addHandler(handler)
    # журналы библиотек (uvicorn, apscheduler) идут в тот же поток
    for name in ("uvicorn.error", "apscheduler"):
        lib = logging.getLogger(name)
        for handler in handlers:
            if handler not in lib.handlers:
                lib.addHandler(handler)
    logging.getLogger("uvicorn.access").disabled = True  # запросы пишет собственное промежуточное звено
    return logger


def current_level() -> str:
    return logging.getLevelName(logging.getLogger(LOG_NAME).level)


def set_level(level: str) -> str:
    level = level.upper()
    if level not in LEVELS:
        raise ValueError("Допустимые уровни: " + ", ".join(LEVELS))
    logging.getLogger(LOG_NAME).setLevel(_LEVEL_NO[level])
    return level


def log_files(log_dir: str) -> List[str]:
    """Текущий файл и ротированные, от новых к старым."""
    files = []
    base = os.path.join(log_dir, LOG_FILE)
    if os.path.exists(base):
        files.append(base)
    for i in range(1, BACKUPS + 1):
        path = "%s.%d" % (base, i)
        if os.path.exists(path):
            files.append(path)
    return files


def _parse_ts(value: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def read_log(log_dir: str, level: Optional[str] = None, q: Optional[str] = None, since: Optional[datetime] = None,
             until: Optional[datetime] = None, page: int = 1, page_size: int = 50, scan_limit: int = 200000) -> Dict[str, Any]:
    """Страница записей журнала (новые первыми) с фильтром по уровню (не ниже), подстроке и периоду."""
    min_no = _LEVEL_NO.get((level or "DEBUG").upper(), logging.DEBUG)
    needle = q.lower() if q else None
    start = (page - 1) * page_size
    items: List[Dict[str, Any]] = []
    total = 0
    scanned = 0
    truncated = False
    for path in log_files(log_dir):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except OSError:
            continue
        for raw in reversed(lines):
            raw = raw.strip()
            if not raw:
                continue
            scanned += 1
            if scanned > scan_limit:
                truncated = True
                break
            try:
                rec = json.loads(raw)
            except ValueError:
                rec = {"ts": None, "level": "INFO", "logger": "raw", "msg": raw}
            if _LEVEL_NO.get(str(rec.get("level", "INFO")).upper(), logging.INFO) < min_no:
                continue
            if needle and needle not in raw.lower():
                continue
            if since or until:
                ts = _parse_ts(rec.get("ts"))
                if ts is None:
                    continue
                if since and ts < since:
                    continue
                if until and ts > until:
                    continue
            if start <= total < start + page_size:
                items.append(rec)
            total += 1
        if truncated:
            break
    return {"items": items, "page": page, "page_size": page_size, "total": total,
            "pages": max(1, -(-total // page_size)), "truncated": truncated}


def zip_logs(log_dir: str) -> Optional[str]:
    """Собирает архив журналов во временный файл; возвращает путь (или None, если файлов нет)."""
    files = log_files(log_dir)
    if not files:
        return None
    fd, tmp = tempfile.mkstemp(prefix="afisha_logs_", suffix=".zip")
    os.close(fd)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            zf.write(path, os.path.basename(path))
    return tmp


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(LOG_NAME + "." + name)


__all__ = ["setup_logging", "set_level", "current_level", "read_log", "zip_logs", "get_logger", "mask_secrets",
           "request_id_var", "user_id_var", "LEVELS"]
