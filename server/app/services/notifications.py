"""Уведомления: создание с учётом настроек пользователя (БП-27)."""
from typing import Optional

from sqlalchemy.engine import Connection

from ..db import sql as q

# тип уведомления -> ключ в настройках пользователя (user_account.notification_prefs)
PREF_KEY = {
    "new_event": "new_event",
    "review_moderated": "review",
    "system": "system",
    "order_paid": "order",
    "order_expired": "order",
    "event_changed": "order",
    "event_cancelled": "order",
}


def notify(conn: Connection, user_id: int, ntype: str, title: str, body: Optional[str] = None,
           event_id: Optional[int] = None, order_id: Optional[int] = None) -> bool:
    """Создаёт уведомление, если тип включён у пользователя; возвращает, создано ли оно."""
    prefs = q.scalar(conn, "SELECT notification_prefs FROM user_account WHERE id = :u AND deleted_at IS NULL", {"u": user_id})
    if prefs is None:
        return False
    if prefs.get(PREF_KEY[ntype], True) is False:
        return False
    q.execute(conn, """
        INSERT INTO notification (user_id, notification_type, title, body, event_id, order_id)
        VALUES (:u, :t, :title, :body, :e, :o)
    """, {"u": user_id, "t": ntype, "title": title[:200], "body": body, "e": event_id, "o": order_id})
    return True
