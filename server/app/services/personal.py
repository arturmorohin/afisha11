"""Личные данные пользователя: избранное, подписки, уведомления, сохранённые фильтры (ЛИЧ-01…ЛИЧ-06)."""
from typing import Any, Dict, Optional

from sqlalchemy.engine import Connection

from ..core.errors import not_found, unprocessable
from ..core.pagination import PageParams, order_by, page_of
from ..db import sql as q
from . import settings as sysset

# ---------------------------------------------------------------- избранное

FAVORITE_SORTS = {"added_at": "fvl.created_at"}


def favorites_page(conn: Connection, user_id: int, params: PageParams) -> Dict[str, Any]:
    """Избранные мероприятия карточками (не удалённые; завершённые и отменённые остаются, у них свой статус)."""
    from . import catalog

    w = q.Where("e.deleted_at IS NULL", "e.status <> 'draft'")
    w.params["fav_user"] = user_id
    return catalog.list_events(
        conn, w, params, me=user_id, default_order="fvl.created_at DESC, e.id", extra_cols=", fvl.created_at AS added_at",
        joins=" JOIN favorite fvl ON fvl.event_id = e.id AND fvl.user_id = :fav_user", sorts=FAVORITE_SORTS)


def add_favorite(conn: Connection, user_id: int, event_id: int) -> Dict[str, Any]:
    """Идемпотентно: повторное добавление возвращает ту же запись, дубликат не создаётся."""
    visible = q.scalar(conn, "SELECT 1 FROM event WHERE id = :e AND deleted_at IS NULL AND status <> 'draft'", {"e": event_id})
    if visible is None:
        raise not_found("Мероприятие")
    q.execute(conn, "INSERT INTO favorite (user_id, event_id) VALUES (:u, :e) ON CONFLICT (user_id, event_id) DO NOTHING",
              {"u": user_id, "e": event_id})
    created = q.scalar(conn, "SELECT created_at FROM favorite WHERE user_id = :u AND event_id = :e", {"u": user_id, "e": event_id})
    return {"event_id": event_id, "is_favorite": True, "added_at": created}


def remove_favorite(conn: Connection, user_id: int, event_id: int) -> bool:
    return q.execute(conn, "DELETE FROM favorite WHERE user_id = :u AND event_id = :e", {"u": user_id, "e": event_id}) > 0


# ---------------------------------------------------------------- подписки

_SUBSCRIPTION_SQL = """
    SELECT s.id, s.is_active, s.notify_in_app, s.created_at,
           CASE WHEN s.category_id IS NOT NULL THEN 'category' WHEN s.interest_id IS NOT NULL THEN 'interest'
                WHEN s.venue_id IS NOT NULL THEN 'venue' ELSE 'organizer' END AS target_type,
           COALESCE(s.category_id, s.interest_id, s.venue_id, s.organizer_id) AS target_id,
           COALESCE(c.name, i.name, v.name, o.full_name) AS target_name
      FROM subscription s
      LEFT JOIN category c ON c.id = s.category_id
      LEFT JOIN interest i ON i.id = s.interest_id
      LEFT JOIN venue v ON v.id = s.venue_id
      LEFT JOIN user_account o ON o.id = s.organizer_id
"""

SUBSCRIPTION_SORTS = {"created_at": "s.created_at", "id": "s.id"}
TARGET_COLUMNS = {"category": "s.category_id", "interest": "s.interest_id", "venue": "s.venue_id", "organizer": "s.organizer_id"}


def get_subscription(conn: Connection, user_id: int, subscription_id: int) -> Optional[Dict[str, Any]]:
    return q.one(conn, _SUBSCRIPTION_SQL + " WHERE s.id = :id AND s.user_id = :u", {"id": subscription_id, "u": user_id})


def all_subscriptions(conn: Connection, user_id: int) -> list:
    """Все подписки пользователя без страниц (у пользователя их единицы): полный набор для синхронизации."""
    return q.rows(conn, _SUBSCRIPTION_SQL + " WHERE s.user_id = :u ORDER BY s.id", {"u": user_id})


def subscriptions_page(conn: Connection, user_id: int, params: PageParams, target_type: Optional[str],
                       active: Optional[bool]) -> Dict[str, Any]:
    w = q.Where("s.user_id = :u")
    w.params["u"] = user_id
    if target_type:
        if target_type not in TARGET_COLUMNS:
            raise unprocessable("Тип цели: category, interest, venue или organizer", "target_type")
        w.add("%s IS NOT NULL" % TARGET_COLUMNS[target_type])
    if active is not None:
        w.add("s.is_active = %s" % w.param(active))
    order = order_by(params, SUBSCRIPTION_SORTS, "s.created_at DESC, s.id DESC", "s.id")
    total = q.scalar(conn, "SELECT count(*) FROM subscription s" + w.sql(), w.params)
    items = q.rows(conn, "%s%s ORDER BY %s LIMIT %d OFFSET %d" % (_SUBSCRIPTION_SQL, w.sql(), order, params.page_size, params.offset), w.params)
    return page_of(items, total, params)


def check_target(conn: Connection, field: str, value: int) -> None:
    """Цель подписки должна существовать: иначе 422 с указанием поля, а не общая ошибка внешнего ключа."""
    checks = {
        "category_id": ("SELECT 1 FROM category WHERE id = :v", "Категория не найдена"),
        "interest_id": ("SELECT 1 FROM interest WHERE id = :v", "Интерес не найден"),
        "venue_id": ("SELECT 1 FROM venue WHERE id = :v AND deleted_at IS NULL", "Площадка не найдена"),
        "organizer_id": ("""SELECT 1 FROM user_account u JOIN user_role r ON r.id = u.role_id
                             WHERE u.id = :v AND u.deleted_at IS NULL AND u.is_active AND r.code IN ('organizer', 'admin')""",
                         "Организатор не найден"),
    }
    sql, message = checks[field]
    if q.scalar(conn, sql, {"v": value}) is None:
        raise unprocessable(message, field)


def create_subscription(conn: Connection, user_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
    field = next(k for k in ("category_id", "interest_id", "venue_id", "organizer_id") if data.get(k) is not None)
    check_target(conn, field, data[field])
    row = q.insert(conn, "subscription", {"user_id": user_id, field: data[field], "notify_in_app": data.get("notify_in_app", True)},
                   ["user_id", field, "notify_in_app"])
    return get_subscription(conn, user_id, row["id"])


def update_subscription(conn: Connection, user_id: int, subscription_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
    owned = q.scalar(conn, "SELECT 1 FROM subscription WHERE id = :id AND user_id = :u FOR UPDATE", {"id": subscription_id, "u": user_id})
    if owned is None:
        raise not_found("Подписка")
    values = {k: v for k, v in data.items() if k in ("is_active", "notify_in_app") and v is not None}
    q.update(conn, "subscription", "id", subscription_id, values, ["is_active", "notify_in_app"], returning="id")
    return get_subscription(conn, user_id, subscription_id)


def delete_subscription(conn: Connection, user_id: int, subscription_id: int) -> bool:
    return q.execute(conn, "DELETE FROM subscription WHERE id = :id AND user_id = :u", {"id": subscription_id, "u": user_id}) > 0


# ---------------------------------------------------------------- рекомендации

def dismiss_recommendation(conn: Connection, user_id: int, event_id: int) -> None:
    """«Не интересно»: запись помечается скрытой; если её не было в кеше, создаётся скрытая — чтобы выбор сохранился."""
    if q.scalar(conn, "SELECT 1 FROM event WHERE id = :e AND deleted_at IS NULL AND status <> 'draft'", {"e": event_id}) is None:
        raise not_found("Мероприятие")
    ttl = int(sysset.get("recommendation_ttl_min", conn))
    q.execute(conn, """
        INSERT INTO recommendation (user_id, event_id, score, reason, generated_at, expires_at, is_dismissed)
        VALUES (:u, :e, 0, '{}'::jsonb, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP + make_interval(mins => :ttl), true)
        ON CONFLICT (user_id, event_id) DO UPDATE SET is_dismissed = true
    """, {"u": user_id, "e": event_id, "ttl": ttl})


# ---------------------------------------------------------------- уведомления

NOTIFICATION_COLS = "n.id, n.notification_type, n.title, n.body, n.event_id, n.order_id, n.is_read, n.created_at, n.read_at"
NOTIFICATION_SORTS = {"created_at": "n.created_at", "id": "n.id"}


def notifications_page(conn: Connection, user_id: int, params: PageParams, unread: bool, ntype: Optional[str]) -> Dict[str, Any]:
    w = q.Where("n.user_id = :u")
    w.params["u"] = user_id
    if unread:
        w.add("NOT n.is_read")
    if ntype:
        w.add("n.notification_type = %s" % w.param(ntype))
    order = order_by(params, NOTIFICATION_SORTS, "n.created_at DESC, n.id DESC", "n.id")
    total = q.scalar(conn, "SELECT count(*) FROM notification n" + w.sql(), w.params)
    items = q.rows(conn, "SELECT %s FROM notification n%s ORDER BY %s LIMIT %d OFFSET %d"
                   % (NOTIFICATION_COLS, w.sql(), order, params.page_size, params.offset), w.params)
    return page_of(items, total, params)


def unread_count(conn: Connection, user_id: int) -> int:
    return int(q.scalar(conn, "SELECT count(*) FROM notification WHERE user_id = :u AND NOT is_read", {"u": user_id}))


def mark_read(conn: Connection, user_id: int, notification_id: int) -> Dict[str, Any]:
    """Идемпотентно: уже прочитанное уведомление возвращается без изменений."""
    q.execute(conn, "UPDATE notification SET is_read = true, read_at = CURRENT_TIMESTAMP WHERE id = :id AND user_id = :u AND NOT is_read",
              {"id": notification_id, "u": user_id})
    row = q.one(conn, "SELECT %s FROM notification n WHERE n.id = :id AND n.user_id = :u" % NOTIFICATION_COLS,
                {"id": notification_id, "u": user_id})
    if row is None:
        raise not_found("Уведомление")
    return row


def mark_all_read(conn: Connection, user_id: int) -> int:
    return q.execute(conn, "UPDATE notification SET is_read = true, read_at = CURRENT_TIMESTAMP WHERE user_id = :u AND NOT is_read",
                     {"u": user_id})


# ---------------------------------------------------------------- сохранённые фильтры

_FILTER_COLS = "id, name, screen, filter_params, is_default, created_at"


def list_filters(conn: Connection, user_id: int, screen: Optional[str]) -> list:
    sql = "SELECT %s FROM saved_filter WHERE user_id = :u" % _FILTER_COLS
    params: Dict[str, Any] = {"u": user_id}
    if screen:
        sql += " AND screen = :s"
        params["s"] = screen
    return q.rows(conn, sql + " ORDER BY is_default DESC, name, id", params)


def save_filter(conn: Connection, user_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
    """Фильтр по умолчанию у экрана один: новый «по умолчанию» снимает отметку с прежнего."""
    if data.get("is_default"):
        q.execute(conn, "UPDATE saved_filter SET is_default = false WHERE user_id = :u AND screen = :s AND is_default",
                  {"u": user_id, "s": data["screen"]})
    row = q.insert(conn, "saved_filter", {
        "user_id": user_id, "name": data["name"], "screen": data["screen"], "filter_params": data["filter_params"],
        "is_default": bool(data.get("is_default")),
    }, ["user_id", "name", "screen", "filter_params", "is_default"], returning=_FILTER_COLS, json_cols=("filter_params",))
    return row


def delete_filter(conn: Connection, user_id: int, filter_id: int) -> bool:
    return q.execute(conn, "DELETE FROM saved_filter WHERE id = :id AND user_id = :u", {"id": filter_id, "u": user_id}) > 0
