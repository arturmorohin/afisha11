"""Типы билетов мероприятия (МЕР-02, БП-13, приложение Г.7, методы 75–77).

Блокировки. Каждое изменение сначала блокирует строку мероприятия (FOR UPDATE), затем строку типа билета — в том же порядке
«мероприятие → тип билета», в каком берут блокировки заказы (мероприятие FOR SHARE, затем типы по возрастанию номера).
Одинаковый порядок исключает взаимные блокировки, а блокировка мероприятия выстраивает в очередь одновременные
изменения: два организатора не смогут одновременно «втиснуть» билетов больше вместимости площадки.
"""
from decimal import Decimal
from typing import Any, Dict, List

from sqlalchemy.engine import Connection

from ..core.errors import ApiError, HTTP_TITLES, not_found
from ..db import sql as q
from . import organizer
from .catalog import zone

_SELECT = """
    SELECT tt.id, tt.event_id, tt.name, tt.description, tt.price, tt.quantity_total, tt.quantity_available, tt.max_per_order,
           tt.sales_start_at, tt.sales_end_at, tt.is_active, tt.created_at, tt.updated_at,
           COALESCE(s.sold, 0)::int AS sold, COALESCE(s.reserved, 0)::int AS reserved,
           COALESCE(s.orders_count, 0)::int AS orders_count, (COALESCE(s.orders_count, 0) = 0) AS can_delete
      FROM ticket_type tt
      LEFT JOIN LATERAL (
            SELECT sum(oi.quantity) FILTER (WHERE o.status IN ('paid', 'completed')) AS sold,
                   sum(oi.quantity) FILTER (WHERE o.status = 'new') AS reserved,
                   count(DISTINCT o.id) AS orders_count
              FROM order_item oi JOIN order_header o ON o.id = oi.order_id
             WHERE oi.ticket_type_id = tt.id) s ON TRUE
"""

WRITABLE = ("event_id", "name", "description", "price", "quantity_total", "quantity_available", "max_per_order",
            "sales_start_at", "sales_end_at", "is_active")


def list_for_event(conn: Connection, event_id: int) -> List[Dict[str, Any]]:
    return q.rows(conn, _SELECT + " WHERE tt.event_id = :e ORDER BY tt.id", {"e": event_id})


def get(conn: Connection, type_id: int) -> Dict[str, Any]:
    row = q.one(conn, _SELECT + " WHERE tt.id = :id", {"id": type_id})
    if row is None:
        raise not_found("Тип билета")
    return row


def _name_taken(conn: Connection, event_id: int, name: str, exclude: int = 0) -> bool:
    return q.scalar(conn, "SELECT 1 FROM ticket_type WHERE event_id = :e AND lower(name) = lower(:n) AND id <> :x",
                    {"e": event_id, "n": name, "x": exclude}) is not None


def add(conn: Connection, user: Any, event_id: int, body: Any) -> int:
    """Новый тип билета: остаток равен общему количеству. Допустим для черновика и опубликованного мероприятия."""
    event = organizer.load_event(conn, user, event_id, lock=True)
    organizer.ensure_editable(event, user)
    venue = organizer.venue_of(conn, event["venue_id"], only_active=False, share=True)
    tz = zone(venue["timezone"] if venue else None)
    start, end = organizer.aware(body.sales_start_at, tz), organizer.aware(body.sales_end_at, tz)
    errors = organizer.Problems()
    if _name_taken(conn, event_id, body.name):
        errors.add("name", "Тип билета с таким названием уже есть")
    organizer.check_sales_period(errors, "", start, end)
    if body.is_active:
        organizer.check_capacity(errors, "quantity_total", organizer.active_tickets_total(conn, event_id) + body.quantity_total,
                                 venue["capacity"] if venue else None)
    errors.raise_if_any()
    row = q.insert(conn, "ticket_type", {"event_id": event_id, "name": body.name, "description": body.description, "price": body.price,
                                         "quantity_total": body.quantity_total, "quantity_available": body.quantity_total,
                                         "max_per_order": body.max_per_order, "sales_start_at": start, "sales_end_at": end,
                                         "is_active": body.is_active}, WRITABLE)
    return row["id"]


def _locked_type(conn: Connection, user: Any, type_id: int):
    """Тип билета вместе с блокировкой его мероприятия и самой строки. Чужой или несуществующий тип — 404."""
    event_id = q.scalar(conn, "SELECT event_id FROM ticket_type WHERE id = :id", {"id": type_id})
    if event_id is None:
        raise not_found("Тип билета")
    event = organizer.load_event(conn, user, event_id, lock=True, what="Тип билета")
    row = q.one(conn, """SELECT id, event_id, name, description, price, quantity_total, quantity_available, max_per_order,
                                sales_start_at, sales_end_at, is_active
                           FROM ticket_type WHERE id = :id FOR UPDATE""", {"id": type_id})
    if row is None:  # удалён, пока мы ждали блокировку мероприятия
        raise not_found("Тип билета")
    return event, row


def update(conn: Connection, user: Any, type_id: int, body: Any) -> None:
    """БП-13: общее количество нельзя сделать меньше проданного и зарезервированного; остаток сдвигается на ту же величину."""
    event, row = _locked_type(conn, user, type_id)
    organizer.ensure_editable(event, user)
    given = body.model_fields_set
    venue = organizer.venue_of(conn, event["venue_id"], only_active=False, share=True)
    tz = zone(venue["timezone"] if venue else None)
    errors = organizer.Problems()
    name = body.name if "name" in given else row["name"]
    total = body.quantity_total if "quantity_total" in given else row["quantity_total"]
    active = body.is_active if "is_active" in given else row["is_active"]
    start = organizer.aware(body.sales_start_at, tz) if "sales_start_at" in given else row["sales_start_at"]
    end = organizer.aware(body.sales_end_at, tz) if "sales_end_at" in given else row["sales_end_at"]
    taken = row["quantity_total"] - row["quantity_available"]  # проданные и зарезервированные билеты
    if "name" in given and name != row["name"] and _name_taken(conn, event["id"], name, exclude=type_id):
        errors.add("name", "Тип билета с таким названием уже есть")
    if total < taken:
        errors.add("quantity_total", "Нельзя установить меньше, чем уже продано и зарезервировано (%d)" % taken)
    if "sales_start_at" in given or "sales_end_at" in given:
        organizer.check_sales_period(errors, "", start, end)
    if active and ("quantity_total" in given or "is_active" in given):
        others = organizer.active_tickets_total(conn, event["id"], exclude_type=type_id)
        organizer.check_capacity(errors, "quantity_total", others + total, venue["capacity"] if venue else None)
    errors.raise_if_any()
    changes: Dict[str, Any] = {}
    for field in ("name", "description", "max_per_order", "is_active"):
        if field in given and getattr(body, field) != row[field]:
            changes[field] = getattr(body, field)
    if "price" in given and body.price != Decimal(row["price"]):  # цена из выборки — строка «500.00»
        changes["price"] = body.price
    if "sales_start_at" in given and start != row["sales_start_at"]:
        changes["sales_start_at"] = start
    if "sales_end_at" in given and end != row["sales_end_at"]:
        changes["sales_end_at"] = end
    if total != row["quantity_total"]:
        changes["quantity_total"] = total
        changes["quantity_available"] = row["quantity_available"] + (total - row["quantity_total"])
    if changes:
        q.update(conn, "ticket_type", "id", type_id, changes, WRITABLE, returning="id")


def delete(conn: Connection, user: Any, type_id: int) -> None:
    """МЕР-02: тип с продажами удалить нельзя. «Продажа» — любой заказ на этот тип, в том числе отменённый и возвращённый:
    на строки заказов ссылается внешний ключ, и история покупок должна сохраняться. Вместо удаления тип можно отключить."""
    event, row = _locked_type(conn, user, type_id)
    organizer.ensure_editable(event, user)
    orders = q.scalar(conn, "SELECT count(DISTINCT order_id) FROM order_item WHERE ticket_type_id = :t", {"t": type_id})
    if orders:
        raise ApiError(409, "ticket_type_has_sales", HTTP_TITLES[409],
                       "Тип билета «%s» нельзя удалить: на него есть заказы (%d). Отключите его (is_active = false) — "
                       "продажа прекратится, история заказов сохранится" % (row["name"], orders),
                       extra={"references": {"orders": int(orders)}})
    q.execute(conn, "DELETE FROM ticket_type WHERE id = :id", {"id": type_id})
