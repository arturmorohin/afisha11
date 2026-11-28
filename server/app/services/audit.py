"""Запись в журнал аудита событий уровня приложения (вход, выход, доступ запрещён, импорт, экспорт, синхронизация).

Изменения данных пишут триггеры БД (fn_audit_row), автор берётся из set_config('afisha.user_id', …).
Журнал только дополняется: изменение и удаление записей запрещены триггером (UA030) и правами роли afisha_app.
"""
import logging
from typing import Any, Dict, Optional

from sqlalchemy.engine import Connection

from ..db import sql as q
from ..db.session import run_tx

log = logging.getLogger("afisha.audit")

ACTIONS = ("insert", "update", "delete", "restore", "status_change", "login", "login_failed", "logout", "import",
           "export", "sync", "access_denied", "purge")
SEVERITIES = ("info", "warning", "error", "security")

_SENSITIVE = {"password", "password_hash", "new_password", "current_password", "token", "refresh_token", "access_token",
              "api_key", "api_key_encrypted", "two_factor_secret_enc", "secret", "gateway_token"}


def clean(values: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Удаляет секреты из снимка значений перед записью в журнал."""
    if values is None:
        return None
    return {k: ("***" if k in _SENSITIVE else v) for k, v in values.items()}


def scrub(value: Any) -> Any:
    """Секреты в снимке любой вложенности заменяются на «***» (для выгрузки журнала: вдруг запись попала в журнал без очистки)."""
    if isinstance(value, dict):
        return {k: ("***" if k in _SENSITIVE else scrub(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


def write(conn: Connection, user_id: Optional[int], action: str, entity_type: str, entity_id: Optional[int] = None,
          severity: str = "info", old: Optional[Dict[str, Any]] = None, new: Optional[Dict[str, Any]] = None,
          ip: Optional[str] = None) -> None:
    """Добавляет запись в текущей транзакции."""
    q.execute(conn, """
        INSERT INTO audit_log (user_id, action, entity_type, entity_id, severity, old_values, new_values, ip_address)
        VALUES (:u, :a, :t, :e, :s, CAST(:o AS jsonb), CAST(:n AS jsonb), CAST(:ip AS inet))
    """, {"u": user_id, "a": action, "t": entity_type, "e": entity_id, "s": severity,
          "o": q.jb(clean(old)) if old is not None else None,
          "n": q.jb(clean(new)) if new is not None else None, "ip": ip})


def write_separate(user_id: Optional[int], action: str, entity_type: str, entity_id: Optional[int] = None,
                   severity: str = "info", old: Optional[Dict[str, Any]] = None, new: Optional[Dict[str, Any]] = None,
                   ip: Optional[str] = None) -> None:
    """Запись в отдельной короткой транзакции (событие должно сохраниться, даже если основная операция откатывается).
    Ошибка записи в аудит не прерывает запрос, но попадает в журнал приложения."""
    try:
        run_tx(lambda c: write(c, user_id, action, entity_type, entity_id, severity, old, new, ip))
    except Exception as exc:  # noqa: BLE001
        log.error("Не удалось записать событие аудита %s/%s: %s", action, entity_type, exc)
