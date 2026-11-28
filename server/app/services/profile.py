"""Профиль пользователя: изменение личных данных и настроек (метод 14; офлайн-правка профиля при синхронизации).

Правило одно и для REST-метода, и для синхронизации: меняются только переданные поля, типы уведомлений и настройки интерфейса
объединяются с сохранёнными (а не заменяются), сочетания клавиш не должны повторяться.
"""
from typing import Any, Dict

from sqlalchemy.engine import Connection

from ..core.errors import unprocessable
from ..db import sql as q
from ..schemas.auth import DEFAULT_HOTKEYS, duplicate_hotkey

COLUMNS = ("full_name", "email", "phone", "city_id", "birth_date", "locale")


def patch(conn: Connection, user_id: int, data: Dict[str, Any]) -> None:
    """Применяет изменение профиля. `data` — только переданные поля (model_dump(exclude_unset=True))."""
    row = q.one(conn, "SELECT notification_prefs FROM user_account WHERE id = :id FOR UPDATE", {"id": user_id})
    prefs = dict(row["notification_prefs"] or {})
    columns: Dict[str, Any] = {k: data[k] for k in COLUMNS if k in data}
    if columns.get("city_id") is not None and q.scalar(conn, "SELECT 1 FROM city WHERE id = :c AND is_active", {"c": columns["city_id"]}) is None:
        raise unprocessable("Город не найден", "city_id")
    if "notification_prefs" in data and data["notification_prefs"]:
        prefs.update({k: v for k, v in data["notification_prefs"].items() if v is not None})
    if "ui" in data and data["ui"]:
        ui = dict(prefs.get("ui") or {})
        if data["ui"].get("theme") is not None:
            ui["theme"] = data["ui"]["theme"]
        if data["ui"].get("hotkeys") is not None:
            saved = dict(ui.get("hotkeys") or {})
            saved.update(data["ui"]["hotkeys"])
            effective = dict(DEFAULT_HOTKEYS)
            effective.update(saved)
            problem = duplicate_hotkey(effective)
            if problem:
                raise unprocessable(problem, "ui.hotkeys")
            ui["hotkeys"] = saved
        prefs["ui"] = ui
    if "notification_prefs" in data or "ui" in data:
        columns["notification_prefs"] = prefs
    if columns:
        q.update(conn, "user_account", "id", user_id, columns,
                 ["full_name", "email", "phone", "city_id", "birth_date", "locale", "notification_prefs"],
                 json_cols=("notification_prefs",), returning="id")
