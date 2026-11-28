"""Продажи мероприятия и его оплаченные заказы (МЕР-09, приложение Г.7, методы 78–79).

Продано — билеты в заказах «paid» и «completed»; в резерве — в заказах «new»; возвраты в выручку не входят.
Данные покупателей организатору показываются в маске: он может узнать покупателя при обращении, но получить его
контакты для рассылки — нет.
"""
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy.engine import Connection

from ..core.pagination import PageParams, order_by, page_of, parse_choices
from ..db import sql as q
from ..schemas.organizer import ORDER_LIST_STATUSES
from . import organizer
from .catalog import author_label, parse_moment, zone

ORDER_SORTS = {"paid_at": "o.paid_at", "created_at": "o.created_at", "total_amount": "o.total_amount", "order_number": "o.order_number", "id": "o.id"}


def mask_email(email: Optional[str]) -> str:
    """ivan@example.com → i***@example.com"""
    local, _, domain = (email or "").partition("@")
    return "%s***@%s" % (local[:1], domain) if domain else "***"


def mask_phone(phone: Optional[str]) -> Optional[str]:
    """+79991234567 → +7********67 (видны первые два и последние два знака)"""
    if not phone:
        return None
    return phone[:2] + "*" * (len(phone) - 4) + phone[-2:] if len(phone) >= 7 else "***"


def _money(value: Decimal) -> str:
    return "%.2f" % value


def sales(conn: Connection, user: Any, event_id: int) -> Dict[str, Any]:
    """Выручка, проданные билеты и остатки по типам. Выполняется в одной транзакции с единым снимком данных (REPEATABLE READ),
    чтобы суммы по типам и итоги не разошлись, если во время расчёта кто-то оплатит заказ."""
    event = organizer.load_event(conn, user, event_id)
    types = q.rows(conn, """
        SELECT tt.id AS ticket_type_id, tt.name, tt.price, tt.is_active, tt.quantity_total, tt.quantity_available AS available,
               COALESCE(s.sold, 0)::int AS sold, COALESCE(s.reserved, 0)::int AS reserved, COALESCE(s.revenue, 0) AS revenue
          FROM ticket_type tt
          LEFT JOIN LATERAL (
                SELECT sum(oi.quantity) FILTER (WHERE o.status IN ('paid', 'completed')) AS sold,
                       sum(oi.quantity) FILTER (WHERE o.status = 'new') AS reserved,
                       sum(oi.quantity * oi.unit_price) FILTER (WHERE o.status IN ('paid', 'completed')) AS revenue
                  FROM order_item oi JOIN order_header o ON o.id = oi.order_id
                 WHERE oi.ticket_type_id = tt.id) s ON TRUE
         WHERE tt.event_id = :e ORDER BY tt.id""", {"e": event_id})
    orders = q.one(conn, """
        SELECT (count(*) FILTER (WHERE o.status IN ('paid', 'completed')))::int AS orders_paid,
               (count(*) FILTER (WHERE o.status = 'new'))::int AS orders_reserved,
               (count(*) FILTER (WHERE o.status = 'refunded'))::int AS orders_refunded,
               COALESCE(sum(o.total_amount) FILTER (WHERE o.status = 'refunded'), 0) AS refund_amount
          FROM order_header o
         WHERE o.id IN (SELECT oi.order_id FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id WHERE tt.event_id = :e)""",
                   {"e": event_id})
    revenue = sum((Decimal(t["revenue"]) for t in types), Decimal("0"))
    sold = sum(t["sold"] for t in types)
    for t in types:
        t["sold_percent"] = round(t["sold"] * 100.0 / t["quantity_total"], 1) if t["quantity_total"] else 0.0
    active = [t for t in types if t["is_active"]]
    totals = {
        "revenue": _money(revenue),
        "tickets_sold": sold,
        "tickets_reserved": sum(t["reserved"] for t in types),
        "tickets_available": sum(t["available"] for t in active),
        "tickets_total": sum(t["quantity_total"] for t in active),
        "orders_paid": orders["orders_paid"],
        "orders_reserved": orders["orders_reserved"],
        "orders_refunded": orders["orders_refunded"],
        "refund_amount": orders["refund_amount"],
        "avg_check": _money(revenue / orders["orders_paid"]) if orders["orders_paid"] else "0.00",
    }
    return {"event": {"id": event["id"], "title": event["title"], "status": event["status"], "start_at": event["start_at"], "end_at": event["end_at"]},
            "totals": totals, "by_type": types}


def event_orders(conn: Connection, user: Any, event_id: int, params: PageParams, status: Optional[str], ticket_type_id: Optional[int],
                 date_from: Optional[str], date_to: Optional[str], number: Optional[str]) -> Dict[str, Any]:
    """Оплаченные заказы мероприятия (по умолчанию «paid» и «completed»; можно запросить и «refunded»)."""
    organizer.load_event(conn, user, event_id)
    statuses = parse_choices(status, ORDER_LIST_STATUSES, "status") or ["paid", "completed"]
    w = q.Where()
    w.add("EXISTS (SELECT 1 FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id WHERE oi.order_id = o.id AND tt.event_id = %s)"
          % w.param(event_id))
    w.add("o.status::text = ANY(CAST(%s AS text[]))" % w.param(statuses))
    if ticket_type_id is not None:
        w.add("EXISTS (SELECT 1 FROM order_item oi WHERE oi.order_id = o.id AND oi.ticket_type_id = %s)" % w.param(ticket_type_id))
    if number and number.strip():
        w.add("o.order_number ILIKE %s" % w.param(q.ilike_pattern(number.strip())))
    tz = zone(None)
    start = parse_moment(date_from, "date_from", tz)
    end = parse_moment(date_to, "date_to", tz, end_of_day=True)
    if start is not None:
        w.add("COALESCE(o.paid_at, o.created_at) >= %s" % w.param(start))
    if end is not None:
        w.add("COALESCE(o.paid_at, o.created_at) <= %s" % w.param(end))
    order = order_by(params, ORDER_SORTS, "o.paid_at DESC NULLS LAST, o.id DESC", "o.id DESC")
    total = q.scalar(conn, "SELECT count(*) FROM order_header o" + w.sql(), w.params)
    rows = q.rows(conn, """
        SELECT o.id, o.order_number, o.status::text AS status, o.total_amount, o.created_at, o.paid_at, o.cancelled_at,
               b.full_name AS buyer_name, b.email AS buyer_email, b.phone AS buyer_phone
          FROM order_header o JOIN user_account b ON b.id = o.user_id
        %s ORDER BY %s LIMIT %d OFFSET %d""" % (w.sql(), order, params.page_size, params.offset), w.params)
    lines: Dict[int, List[Dict[str, Any]]] = {}
    if rows:
        for item in q.rows(conn, """
            SELECT oi.order_id, tt.id AS ticket_type_id, tt.name AS ticket_type_name, oi.quantity, oi.unit_price,
                   oi.quantity * oi.unit_price AS line_total
              FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id
             WHERE oi.order_id = ANY(CAST(:ids AS bigint[])) ORDER BY oi.order_id, oi.id""", {"ids": [r["id"] for r in rows]}):
            lines.setdefault(item.pop("order_id"), []).append(item)
    for row in rows:
        row["items"] = lines.get(row["id"], [])
        row["tickets_count"] = sum(i["quantity"] for i in row["items"])
        row["buyer"] = {"name": author_label(row.pop("buyer_name")), "email": mask_email(row.pop("buyer_email")),
                        "phone": mask_phone(row.pop("buyer_phone"))}
    return page_of(rows, total, params)
