"""Заказы и билеты (ЗАК-01…ЗАК-10, БП-01…БП-13).

Логика заказа выполняется здесь в одной транзакции на операцию. Покупка, оплата и пользовательская отмена берут
блокировки в порядке мероприятие (FOR SHARE) → заказ (FOR UPDATE) → типы билетов (по возрастанию id). Отмена
мероприятия сначала блокирует мероприятие, затем заказы и типы. Это исключает конкретный цикл при вставке
уведомления с внешним ключом на мероприятие; не является доказательством отсутствия всех других deadlock.


Что делают триггеры БД и чего здесь нет намеренно: отмена мероприятия сама отменяет заказы, возвращает остатки,
аннулирует билеты и рассылает уведомления (fn_event_cancel_cascade); переходы статусов проверяет
fn_check_status_transition (UA010); аудит пишут триггеры.
"""
import secrets
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..core.errors import ApiError, HTTP_TITLES, UA_ERRORS, forbidden, not_found, ua_error, unprocessable
from ..core.pagination import PageParams, order_by, page_of, parse_choices
from ..db import sql as q
from ..schemas.orders import ORDER_STATUSES, TICKET_STATUSES
from . import audit, notifications, payment
from . import settings as sysset
from .catalog import parse_moment, zone

STATUS_RU = {"new": "новый", "paid": "оплачен", "completed": "завершён", "cancelled": "отменён", "refunded": "возвращён"}
MAX_PER_TYPE = 20
RESERVE_NOTICE = "Заказ остаётся новым до конца резерва — повторите оплату."

ORDER_SORTS = {"created_at": "o.created_at", "total_amount": "o.total_amount", "event_start_at": "e.start_at", "status": "o.status"}
TICKET_SORTS = {"event_start_at": "e.start_at", "issued_at": "t.issued_at", "status": "t.status", "id": "t.id"}

EVENT_BRIEF_COLS = """e.id AS e_id, e.title AS e_title, e.start_at AS e_start_at, e.end_at AS e_end_at, e.status AS e_status,
           e.image_url AS e_image_url, e.age_limit AS e_age_limit, v.id AS e_venue_id, v.name AS e_venue_name,
           v.address AS e_venue_address, c.name AS e_city_name"""

_ORDER_FROM = """
      FROM order_header o
      JOIN LATERAL (SELECT tt.event_id FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id
                     WHERE oi.order_id = o.id ORDER BY oi.id LIMIT 1) first_item ON TRUE
      JOIN event e ON e.id = first_item.event_id
      JOIN venue v ON v.id = e.venue_id
      JOIN city c ON c.id = v.city_id
"""

_ORDER_COLS = """
    SELECT o.id, o.order_number, o.status, o.total_amount, o.payment_method, o.expires_at, o.created_at, o.paid_at,
           o.cancelled_at, o.completed_at, o.cancel_reason,
           CASE WHEN o.status = 'new' THEN GREATEST(0, EXTRACT(EPOCH FROM (o.expires_at - CURRENT_TIMESTAMP))::int) END AS seconds_left,
           (SELECT COALESCE(SUM(oi.quantity), 0) FROM order_item oi WHERE oi.order_id = o.id)::int AS tickets_count,
           (o.expires_at IS NOT NULL AND o.expires_at > CURRENT_TIMESTAMP) AS reserve_active,
           (e.start_at - make_interval(hours => CAST(:rh AS int))) AS refund_deadline,
           (CURRENT_TIMESTAMP <= e.start_at - make_interval(hours => CAST(:rh AS int))) AS refund_open,
           %s
""" % EVENT_BRIEF_COLS

_TICKET_FROM = """
      FROM ticket t
      JOIN order_item oi ON oi.id = t.order_item_id
      JOIN order_header o ON o.id = oi.order_id
      JOIN ticket_type tt ON tt.id = oi.ticket_type_id
      JOIN event e ON e.id = tt.event_id
      JOIN venue v ON v.id = e.venue_id
      JOIN city c ON c.id = v.city_id
"""

_TICKET_COLS = """
    SELECT t.id, t.ticket_code, t.status, t.holder_name, t.seat_label, t.issued_at, t.used_at,
           o.id AS order_id, o.order_number, tt.id AS ticket_type_id, tt.name AS ticket_type_name, oi.unit_price,
           %s
""" % EVENT_BRIEF_COLS


def _money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def nest_event(row: Dict[str, Any]) -> Dict[str, Any]:
    """Столбцы e_* складываются во вложенный объект event."""
    event = {}
    for key in [k for k in row if k.startswith("e_")]:
        event[key[2:]] = row.pop(key)
    row["event"] = event
    return row


def _stamp(moment: datetime, tz_name: Optional[str]) -> str:
    return moment.astimezone(zone(tz_name)).strftime("%d.%m.%Y %H:%M")


def order_not_found() -> ApiError:
    """Заказ не найден или принадлежит другому пользователю — одинаковый ответ, чтобы не раскрывать чужие номера."""
    return ApiError(404, "UA006", UA_ERRORS["UA006"][1], "Заказ не найден")


# ---------------------------------------------------------------- чтение

def _attach(conn: Connection, rows: List[Dict[str, Any]], with_tickets: bool) -> List[Dict[str, Any]]:
    if not rows:
        return rows
    ids = [r["id"] for r in rows]
    items: Dict[int, List[Dict[str, Any]]] = {i: [] for i in ids}
    for it in q.rows(conn, """
        SELECT oi.order_id, oi.id, oi.ticket_type_id, tt.name AS ticket_type_name, oi.quantity, oi.unit_price,
               (oi.quantity * oi.unit_price) AS line_total
          FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id
         WHERE oi.order_id = ANY(CAST(:ids AS bigint[])) ORDER BY oi.order_id, oi.id
    """, {"ids": ids}):
        items[it.pop("order_id")].append(it)
    tickets: Dict[int, List[Dict[str, Any]]] = {i: [] for i in ids}
    if with_tickets:
        for t in q.rows(conn, """
            SELECT oi.order_id, t.id, t.ticket_code, t.status, t.holder_name, t.seat_label, tt.name AS ticket_type_name
              FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
             WHERE oi.order_id = ANY(CAST(:ids AS bigint[])) ORDER BY t.id
        """, {"ids": ids}):
            tickets[t.pop("order_id")].append(t)
    for row in rows:
        reserve_active = row.pop("reserve_active")
        refund_open = row.pop("refund_open")
        deadline = row.pop("refund_deadline")
        status = row["status"]
        actions: List[str] = []
        if status == "new":
            actions = ["pay", "cancel"] if reserve_active else ["cancel"]
        elif status == "paid" and refund_open:
            actions = ["refund"]
        row["actions"] = actions
        row["refund_until"] = deadline if status == "paid" else None
        row["refund_amount"] = row["total_amount"] if status == "refunded" else None
        row["items"] = items[row["id"]]
        row["tickets"] = tickets[row["id"]] if with_tickets else None
        nest_event(row)
    return rows


def get_order(conn: Connection, user_id: int, order_id: int, with_tickets: bool = True) -> Dict[str, Any]:
    rh = int(sysset.get("refund_deadline_hours", conn))
    row = q.one(conn, _ORDER_COLS + _ORDER_FROM + " WHERE o.id = :id AND o.user_id = :u", {"id": order_id, "u": user_id, "rh": rh})
    if row is None:
        raise not_found("Заказ")
    return _attach(conn, [row], with_tickets)[0]


def orders_page(conn: Connection, user_id: int, params: PageParams, status: Optional[str], date_from: Optional[str],
                date_to: Optional[str], event_id: Optional[int], number: Optional[str]) -> Dict[str, Any]:
    rh = int(sysset.get("refund_deadline_hours", conn))
    w = q.Where("o.user_id = :u")
    w.params.update({"u": user_id, "rh": rh})
    statuses = parse_choices(status, ORDER_STATUSES, "status")
    if statuses:
        w.add("o.status::text = ANY(CAST(%s AS text[]))" % w.param(statuses))
    if date_from or date_to:
        tz_name = q.scalar(conn, "SELECT c.timezone FROM user_account u LEFT JOIN city c ON c.id = u.city_id WHERE u.id = :u", {"u": user_id})
        tz = zone(tz_name)
        start = parse_moment(date_from, "date_from", tz)
        end = parse_moment(date_to, "date_to", tz, end_of_day=True)
        if start is not None:
            w.add("o.created_at >= %s" % w.param(start))
        if end is not None:
            w.add("o.created_at <= %s" % w.param(end))
    if event_id is not None:
        w.add("e.id = %s" % w.param(event_id))
    if number and number.strip():
        w.add("upper(o.order_number) LIKE %s ESCAPE '\\'" % w.param(q.ilike_pattern(number.strip().upper())))
    order = order_by(params, ORDER_SORTS, "o.created_at DESC, o.id DESC", "o.id DESC")
    total = q.scalar(conn, "SELECT count(*)" + _ORDER_FROM + w.sql(), w.params)
    rows = q.rows(conn, "%s%s%s ORDER BY %s LIMIT %d OFFSET %d" % (_ORDER_COLS, _ORDER_FROM, w.sql(), order, params.page_size, params.offset),
                  w.params)
    return page_of(_attach(conn, rows, with_tickets=False), total, params)


def _shape_ticket(row: Dict[str, Any]) -> Dict[str, Any]:
    return nest_event(row)


def get_ticket(conn: Connection, user_id: int, ticket_id: int) -> Dict[str, Any]:
    row = q.one(conn, _TICKET_COLS + _TICKET_FROM + " WHERE t.id = :t AND o.user_id = :u", {"t": ticket_id, "u": user_id})
    if row is None:
        raise not_found("Билет")
    return _shape_ticket(row)


def tickets_page(conn: Connection, user_id: int, params: PageParams, status: Optional[str], event_id: Optional[int]) -> Dict[str, Any]:
    w = q.Where("o.user_id = :u")
    w.params["u"] = user_id
    statuses = parse_choices(status, TICKET_STATUSES, "status")
    if statuses:
        w.add("t.status::text = ANY(CAST(%s AS text[]))" % w.param(statuses))
    if event_id is not None:
        w.add("e.id = %s" % w.param(event_id))
    # Действующие билеты — ближайшие первыми; использованные и аннулированные — недавние первыми
    default = "e.start_at ASC, t.id" if statuses == ["valid"] else "e.start_at DESC, t.id"
    order = order_by(params, TICKET_SORTS, default, "t.id")
    total = q.scalar(conn, "SELECT count(*)" + _TICKET_FROM + w.sql(), w.params)
    rows = q.rows(conn, "%s%s%s ORDER BY %s LIMIT %d OFFSET %d" % (_TICKET_COLS, _TICKET_FROM, w.sql(), order, params.page_size, params.offset),
                  w.params)
    return page_of([_shape_ticket(r) for r in rows], total, params)


# ---------------------------------------------------------------- создание заказа

def _age_on(birth: date, on: date) -> int:
    return on.year - birth.year - ((on.month, on.day) < (birth.month, birth.day))


def create_order(conn: Connection, user_id: int, raw_items: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """БП-01…БП-07: проверки UA009, UA004, UA002, UA005, UA003, UA011, UA001; резерв остатков; цена фиксируется."""
    merged: Dict[int, int] = {}
    for item in raw_items:
        qty = int(item["quantity"])
        if qty < 1 or qty > MAX_PER_TYPE:
            raise ua_error("UA004", "Количество билетов одного типа — от 1 до %d (указано %d)" % (MAX_PER_TYPE, qty))
        tid = int(item["ticket_type_id"])
        merged[tid] = merged.get(tid, 0) + qty
    if not merged:
        raise ua_error("UA009", "Заказ не может быть пустым: добавьте хотя бы один тип билета")
    max_total = int(sysset.get("max_tickets_per_order", conn))
    total_qty = sum(merged.values())
    if total_qty > max_total:
        raise ua_error("UA004", "В одном заказе — не более %d билетов (указано %d)" % (max_total, total_qty))
    ids = sorted(merged)

    # 1. Мероприятие определяется без блокировок: все типы обязаны принадлежать одному мероприятию
    found = q.rows(conn, "SELECT id, event_id FROM ticket_type WHERE id = ANY(CAST(:ids AS bigint[]))", {"ids": ids})
    missing = sorted(set(ids) - {r["id"] for r in found})
    if missing:
        raise ua_error("UA002", "Тип билета не найден: %s" % ", ".join(str(i) for i in missing))
    event_ids = {r["event_id"] for r in found}
    if len(event_ids) > 1:
        raise ua_error("UA009", "Билеты одного заказа должны относиться к одному мероприятию")
    event_id = event_ids.pop()

    # 2. Блокировка мероприятия от параллельного снятия с публикации, затем типов билетов в порядке id
    ev = q.one(conn, """
        SELECT e.id, e.title, e.status, e.start_at, e.end_at, e.age_limit, e.deleted_at,
               (v.is_ready AND v.deleted_at IS NULL) AS venue_ready, c.timezone, CURRENT_TIMESTAMP AS db_now
          FROM event e JOIN venue v ON v.id = e.venue_id JOIN city c ON c.id = v.city_id
         WHERE e.id = :e FOR SHARE OF e
    """, {"e": event_id})
    if ev is None:
        raise ua_error("UA002", "Мероприятие недоступно для покупки билетов")
    now = ev["db_now"]
    if ev["deleted_at"] is not None or ev["status"] != "published":
        raise ua_error("UA002", "Мероприятие недоступно для покупки билетов")
    if ev["end_at"] <= now:
        raise ua_error("UA002", "Мероприятие уже закончилось, билеты не продаются")
    if not ev["venue_ready"]:
        raise ua_error("UA005", "Площадка не готова к проведению мероприятия, продажа приостановлена")

    types = q.rows(conn, """
        SELECT id, name, price, quantity_available, sales_start_at, sales_end_at, max_per_order, is_active
          FROM ticket_type WHERE id = ANY(CAST(:ids AS bigint[])) ORDER BY id FOR UPDATE
    """, {"ids": ids})
    for t in types:
        if not t["is_active"]:
            raise ua_error("UA002", "Билеты «%s» сейчас не продаются" % t["name"])
        if t["sales_start_at"] is not None and now < t["sales_start_at"]:
            raise ua_error("UA003", "Продажа билетов «%s» начнётся %s" % (t["name"], _stamp(t["sales_start_at"], ev["timezone"])))
        if t["sales_end_at"] is not None and now > t["sales_end_at"]:
            raise ua_error("UA003", "Продажа билетов «%s» завершена" % t["name"])

    birth = q.scalar(conn, "SELECT birth_date FROM user_account WHERE id = :u", {"u": user_id})
    if birth is not None and ev["age_limit"] > 0:
        age = _age_on(birth, ev["start_at"].astimezone(zone(ev["timezone"])).date())
        if age < ev["age_limit"]:
            raise ua_error("UA011", "Мероприятие %d+: на день начала вам будет %d (по дате рождения в профиле)" % (ev["age_limit"], age))

    for t in types:
        qty = merged[t["id"]]
        if qty > t["max_per_order"]:
            raise ua_error("UA004", "Билетов «%s» в одном заказе — не более %d (указано %d)" % (t["name"], t["max_per_order"], qty))
        if qty > t["quantity_available"]:
            raise ua_error("UA001", "Недостаточно билетов «%s»: осталось %d" % (t["name"], t["quantity_available"]))

    # 3. Заказ, позиции, резерв остатков
    total = sum((_money(t["price"]) * merged[t["id"]] for t in types), Decimal("0.00")).quantize(Decimal("0.01"))
    minutes = int(sysset.get("order_reservation_minutes", conn))
    header = q.one(conn, """
        INSERT INTO order_header (user_id, status, total_amount, expires_at)
        VALUES (:u, 'new', :total, CURRENT_TIMESTAMP + make_interval(mins => CAST(:m AS int))) RETURNING id
    """, {"u": user_id, "total": total, "m": minutes})
    order_id = header["id"]
    for t in types:
        qty = merged[t["id"]]
        q.execute(conn, "INSERT INTO order_item (order_id, ticket_type_id, quantity, unit_price) VALUES (:o, :t, :q, :p)",
                  {"o": order_id, "t": t["id"], "q": qty, "p": _money(t["price"])})
        q.execute(conn, "UPDATE ticket_type SET quantity_available = quantity_available - :q WHERE id = :t", {"q": qty, "t": t["id"]})
    return get_order(conn, user_id, order_id)


# ---------------------------------------------------------------- оплата

def _lock_order_event(conn: Connection, user_id: int, order_id: int, skip_locked: bool = False) -> bool:
    """Сначала мероприятие: FK уведомления не должен ждать его после захвата заказа.

    Поиск ограничен владельцем; отсутствующий заказ по-прежнему обрабатывает _lock_order (404).
    Все позиции штатного заказа принадлежат одному мероприятию.
    """
    row = q.one(conn, """
        SELECT e.id FROM order_header o JOIN order_item oi ON oi.order_id = o.id
          JOIN ticket_type tt ON tt.id = oi.ticket_type_id JOIN event e ON e.id = tt.event_id
         WHERE o.id = :id AND o.user_id = :u ORDER BY oi.id LIMIT 1 FOR SHARE OF e
    """ + (" SKIP LOCKED" if skip_locked else ""), {"id": order_id, "u": user_id})
    return row is not None


def _lock_order(conn: Connection, user_id: int, order_id: int) -> Dict[str, Any]:
    row = q.one(conn, """
        SELECT id, user_id, order_number, status, total_amount, expires_at, (expires_at IS NOT NULL AND expires_at <= CURRENT_TIMESTAMP) AS expired
          FROM order_header WHERE id = :id AND user_id = :u FOR UPDATE
    """, {"id": order_id, "u": user_id})
    if row is None:
        raise order_not_found()
    return row


def _order_event(conn: Connection, order_id: int, refund_hours: int) -> Dict[str, Any]:
    return q.one(conn, """
        SELECT e.id, e.title, e.start_at, e.end_at, e.status, e.deleted_at, c.timezone,
               (CURRENT_TIMESTAMP <= e.start_at - make_interval(hours => CAST(:rh AS int))) AS refund_open,
               (e.end_at <= CURRENT_TIMESTAMP) AS ended
          FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id JOIN event e ON e.id = tt.event_id
          JOIN venue v ON v.id = e.venue_id JOIN city c ON c.id = v.city_id
         WHERE oi.order_id = :o ORDER BY oi.id LIMIT 1
    """, {"o": order_id, "rh": refund_hours}) or {}


def _issue_tickets(conn: Connection, order_id: int, holder_name: Optional[str]) -> int:
    """По билету на каждую единицу позиции; код — 16 шестнадцатеричных знаков (БП-08). Редкое совпадение кода
    разрешается повторной выдачей недостающих билетов."""
    pending: List[int] = []
    for item in q.rows(conn, "SELECT id, quantity FROM order_item WHERE order_id = :o ORDER BY id", {"o": order_id}):
        pending.extend([item["id"]] * item["quantity"])
    issued = 0
    for _ in range(5):
        if not pending:
            break
        params: Dict[str, Any] = {"h": holder_name}
        values = []
        for n, item_id in enumerate(pending):
            params["i%d" % n] = item_id
            params["c%d" % n] = secrets.token_hex(8).upper()
            values.append("(:i%d, :c%d, :h)" % (n, n))
        result = conn.execute(text("INSERT INTO ticket (order_item_id, ticket_code, holder_name) VALUES %s "
                                   "ON CONFLICT (ticket_code) DO NOTHING RETURNING order_item_id" % ", ".join(values)), params)
        for (item_id,) in result.fetchall():
            pending.remove(item_id)
            issued += 1
    if pending:
        raise ApiError(503, "ticket_code_collision", HTTP_TITLES[503], "Не удалось выпустить билеты, повторите оплату", headers={"Retry-After": "1"})
    return issued


def pay_order(conn: Connection, user_id: int, order_id: int, method: str, token: str) -> Dict[str, Any]:
    """БП-08: оплатить можно новый заказ до конца резерва. Отказ шлюза — 402, транзакция откатывается, заказ остаётся «new»."""
    _lock_order_event(conn, user_id, order_id)
    order = _lock_order(conn, user_id, order_id)
    if order["status"] != "new":
        raise ua_error("UA006", "Оплатить можно только новый заказ; сейчас заказ %s" % STATUS_RU.get(order["status"], order["status"]))
    if order["expired"]:
        raise ua_error("UA007", "Время резерва заказа %s истекло; оформите заказ заново" % order["order_number"])
    rh = int(sysset.get("refund_deadline_hours", conn))
    event = _order_event(conn, order_id, rh)
    if event.get("deleted_at") is not None or event.get("status") != "published" or event.get("ended"):
        raise ua_error("UA002", "Мероприятие недоступно для оплаты: оно отменено или уже закончилось", status=409)
    amount = _money(order["total_amount"])
    result = payment.charge(amount, method, token, order["order_number"])
    if not result.ok:
        err = ApiError(402, "payment_declined", HTTP_TITLES[402], "Платёж отклонён. " + RESERVE_NOTICE,
                       extra={"order_id": order_id, "order_status": "new", "expires_at": order["expires_at"].isoformat()})
        raise err
    holder = q.scalar(conn, "SELECT full_name FROM user_account WHERE id = :u", {"u": user_id})
    count = _issue_tickets(conn, order_id, holder)
    q.execute(conn, "UPDATE order_header SET status = 'paid', paid_at = CURRENT_TIMESTAMP, payment_method = :m WHERE id = :id",
              {"m": method, "id": order_id})
    notifications.notify(conn, user_id, "order_paid", "Заказ %s оплачен" % order["order_number"],
                         "Мероприятие «%s», %s. Билетов: %d." % (event["title"], _stamp(event["start_at"], event["timezone"]), count),
                         event_id=event["id"], order_id=order_id)
    return get_order(conn, user_id, order_id)


# ---------------------------------------------------------------- отмена и возврат

def _restore_stock(conn: Connection, order_id: int) -> None:
    """Возвращает в продажу билеты заказа. Типы блокируются по возрастанию id — так же, как при создании заказа."""
    items = q.rows(conn, "SELECT ticket_type_id, quantity FROM order_item WHERE order_id = :o ORDER BY ticket_type_id", {"o": order_id})
    if not items:
        return
    q.rows(conn, "SELECT id FROM ticket_type WHERE id = ANY(CAST(:ids AS bigint[])) ORDER BY id FOR UPDATE",
           {"ids": [i["ticket_type_id"] for i in items]})
    for item in items:
        q.execute(conn, "UPDATE ticket_type SET quantity_available = LEAST(quantity_total, quantity_available + :q) WHERE id = :t",
                  {"q": item["quantity"], "t": item["ticket_type_id"]})


def cancel_order(conn: Connection, user_id: int, order_id: int) -> Dict[str, Any]:
    """БП-09, БП-10: новый заказ отменяется в любой момент, оплаченный возвращается не позднее чем за
    refund_deadline_hours до начала; завершённый и уже закрытый — нет."""
    _lock_order_event(conn, user_id, order_id)
    order = _lock_order(conn, user_id, order_id)
    status = order["status"]
    if status not in ("new", "paid"):
        raise ua_error("UA006", "Заказ %s нельзя отменить или вернуть: он %s" % (order["order_number"], STATUS_RU.get(status, status)))
    rh = int(sysset.get("refund_deadline_hours", conn))
    event = _order_event(conn, order_id, rh)
    if status == "paid":
        if not event.get("refund_open"):
            raise ua_error("UA008", "Возврат возможен не позднее чем за %d ч до начала мероприятия" % rh)
        used = q.scalar(conn, """SELECT count(*) FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id
                                  WHERE oi.order_id = :o AND t.status = 'used'""", {"o": order_id})
        if used:
            raise ua_error("UA008", "Возврат невозможен: по части билетов уже отмечен проход")
        q.execute(conn, """UPDATE ticket SET status = 'cancelled' WHERE status = 'valid'
                              AND order_item_id IN (SELECT id FROM order_item WHERE order_id = :o)""", {"o": order_id})
    _restore_stock(conn, order_id)
    q.execute(conn, """UPDATE order_header SET status = :s, cancelled_at = CURRENT_TIMESTAMP, cancel_reason = 'user' WHERE id = :id""",
              {"s": "refunded" if status == "paid" else "cancelled", "id": order_id})
    if status == "paid":
        notifications.notify(conn, user_id, "order_paid", "Возврат по заказу %s оформлен" % order["order_number"],
                             "Сумма %s ₽ возвращена на способ оплаты. Билеты аннулированы." % order["total_amount"],
                             event_id=event.get("id"), order_id=order_id)
    return get_order(conn, user_id, order_id)


# ---------------------------------------------------------------- служебные операции

def expire_orders(conn: Connection, limit: int = 500) -> int:
    """ЗАК-04, БП-01: просроченные новые заказы отменяются, билеты возвращаются в продажу, покупатель уведомляется.
    SKIP LOCKED — заказ, который в этот момент оплачивается или отменяется, пропускается до следующего прохода."""
    candidates = q.rows(conn, """
        SELECT id, user_id FROM order_header WHERE status = 'new' AND expires_at <= CURRENT_TIMESTAMP
         ORDER BY expires_at, id LIMIT :n
    """, {"n": limit})
    processed = 0
    for candidate in candidates:
        # Не удерживать заказ, ожидая мероприятие: иначе FK уведомления замыкает цикл с отменой.
        if not _lock_order_event(conn, candidate["user_id"], candidate["id"], skip_locked=True):
            continue
        row = q.one(conn, """
            SELECT id, user_id, order_number FROM order_header
             WHERE id = :id AND status = 'new' AND expires_at <= CURRENT_TIMESTAMP FOR UPDATE SKIP LOCKED
        """, {"id": candidate["id"]})
        if row is None:
            continue
        event = _order_event(conn, row["id"], 0)
        _restore_stock(conn, row["id"])
        q.execute(conn, "UPDATE order_header SET status = 'cancelled', cancelled_at = CURRENT_TIMESTAMP, cancel_reason = 'reservation_expired' WHERE id = :id",
                  {"id": row["id"]})
        notifications.notify(conn, row["user_id"], "order_expired", "Резерв по заказу %s истёк" % row["order_number"],
                             "Заказ отменён, билеты возвращены в продажу." + (" Мероприятие «%s»." % event["title"] if event else ""),
                             event_id=event.get("id"), order_id=row["id"])
        processed += 1
    return processed


def finish_events(conn: Connection) -> Dict[str, int]:
    """МЕР-07, БП-12: опубликованные мероприятия, окончание которых прошло, становятся «Завершено»;
    оплаченные заказы по завершённым мероприятиям — «Завершён»."""
    events = q.execute(conn, """UPDATE event SET status = 'finished' WHERE status = 'published' AND deleted_at IS NULL AND end_at <= CURRENT_TIMESTAMP""")
    orders = q.execute(conn, """
        UPDATE order_header o SET status = 'completed', completed_at = CURRENT_TIMESTAMP
         WHERE o.status = 'paid' AND EXISTS (
               SELECT 1 FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id JOIN event e ON e.id = tt.event_id
                WHERE oi.order_id = o.id AND e.status = 'finished')
    """)
    return {"events": events, "orders": orders}


# ---------------------------------------------------------------- проход по билету

def scan_ticket(conn: Connection, user: Any, code: str) -> Dict[str, Any]:
    """ЗАК-09: valid → used с фиксацией времени; организатору доступны билеты только его мероприятий."""
    row = q.one(conn, """
        SELECT t.id, t.status, t.used_at, e.organizer_id, c.timezone
          FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
          JOIN event e ON e.id = tt.event_id JOIN venue v ON v.id = e.venue_id JOIN city c ON c.id = v.city_id
         WHERE t.ticket_code = :c FOR UPDATE OF t
    """, {"c": code})
    if row is None:
        raise ApiError(404, "ticket_not_found", HTTP_TITLES[404], "Билет с таким кодом не найден")
    if not user.is_admin and row["organizer_id"] != user.id:
        audit.write_separate(user.id, "access_denied", "ticket", row["id"], "security", None,
                             {"reason": "ticket_of_foreign_event", "action": "scan"}, user.ip)
        raise forbidden("Билет относится к мероприятию другого организатора", code="foreign_event")
    if row["status"] == "used":
        err = ua_error("UA010", "Билет уже использован %s" % row["used_at"].astimezone(zone(row["timezone"])).strftime("%d.%m.%Y в %H:%M"))
        err.extra = {"ticket_status": "used", "used_at": row["used_at"].isoformat()}
        raise err
    if row["status"] != "valid":
        err = ua_error("UA010", "Билет аннулирован: заказ возвращён или мероприятие отменено")
        err.extra = {"ticket_status": row["status"]}
        raise err
    q.execute(conn, "UPDATE ticket SET status = 'used', used_at = CURRENT_TIMESTAMP WHERE id = :id AND status = 'valid'", {"id": row["id"]})
    audit.write(conn, user.id, "status_change", "ticket", row["id"], "info", {"status": "valid"}, {"status": "used"}, user.ip)
    shaped = _shape_ticket(q.one(conn, _TICKET_COLS + _TICKET_FROM + " WHERE t.id = :t", {"t": row["id"]}))
    shaped["scanned_at"] = shaped["used_at"]
    return shaped


__all__ = ["create_order", "get_order", "orders_page", "pay_order", "cancel_order", "expire_orders", "finish_events",
           "get_ticket", "tickets_page", "scan_ticket", "order_not_found"]
