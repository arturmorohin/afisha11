"""Мероприятия организатора (МЕР-01…МЕР-08, БП-11…БП-18, приложение Г.7): черновики, правка, публикация, снятие, отмена,
корзина.

Что делают триггеры БД и чего здесь намеренно нет. fn_event_before_write не даёт снять мероприятие с публикации или
удалить его, пока есть новые и оплаченные заказы (UA050), и проставляет published_at. fn_check_status_transition
пропускает только переходы из таблицы status_transition (UA010). fn_event_cancel_cascade при отмене отменяет новые заказы,
возвращает оплаченные, аннулирует билеты и возвращает остатки. fn_event_notify_subscribers при публикации рассылает
уведомления подписчикам. fn_audit_row записывает изменения в журнал аудита. Поэтому статус здесь меняется обычным UPDATE,
а правила не повторяются: у них одно место и один источник истины — база данных. Служба только проверяет то, чего база
знать не может (поля формы, права на чужие объекты), и превращает ошибки БД в понятные пользователю ответы.
"""
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from ..core.errors import ApiError, HTTP_TITLES, conflict, forbidden, not_found, sqlstate_of, ua_error
from ..core.pagination import PageParams, order_by, page_of, parse_choices
from ..db import sql as q
from ..schemas.organizer import EVENT_STATUSES, MAX_DURATION_DAYS, event_strip
from . import notifications
from . import settings as sysset
from .catalog import event_etag, parse_moment, zone

SORTS = {"created_at": "e.created_at", "updated_at": "e.updated_at", "start_at": "e.start_at", "title": "lower(e.title)",
         "status": "e.status::text", "revenue": "sl.revenue", "tickets_sold": "sl.tickets_sold", "id": "e.id"}
TRASH_SORTS = {"deleted_at": "e.deleted_at", "title": "lower(e.title)", "start_at": "e.start_at", "id": "e.id"}

EVENT_WRITABLE = ("title", "description", "category_id", "venue_id", "start_at", "end_at", "age_limit", "image_url")
_LOCKED_RU = {"cancelled": "отменено", "finished": "завершено"}


# ---------------------------------------------------------------- ошибки полей

class Problems:
    """Накопитель ошибок полей: проверка выполняется целиком, чтобы форма получила все замечания сразу, а не по одному."""

    def __init__(self) -> None:
        self.items: List[Dict[str, Any]] = []

    def add(self, field: str, message: str) -> None:
        self.items.append({"field": field, "message": message})

    def __bool__(self) -> bool:
        return bool(self.items)

    def only(self, field: str) -> bool:
        return bool(self.items) and all(i["field"] == field for i in self.items)

    def raise_if_any(self) -> None:
        if self.items:
            detail = "; ".join("%s: %s" % (i["field"], i["message"]) for i in self.items[:3])
            raise ApiError(422, "validation_error", HTTP_TITLES[422], detail, errors=list(self.items))


def aware(value: Optional[datetime], tz: ZoneInfo) -> Optional[datetime]:
    """Время без часового пояса понимается как местное время города площадки."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=tz)


def check_dates(errors: Problems, start: datetime, end: datetime, check_future: bool, now: datetime) -> None:
    """МЕР-03, БП-17: начало черновика в будущем, окончание позже начала, длительность не более 14 суток."""
    if check_future and start <= now:
        errors.add("start_at", "Начало должно быть в будущем")
    if end <= start:
        errors.add("end_at", "Окончание должно быть позже начала")
    elif end - start > timedelta(days=MAX_DURATION_DAYS):
        errors.add("end_at", "Мероприятие не может длиться дольше %d дней" % MAX_DURATION_DAYS)


def check_capacity(errors: Problems, field: str, total: int, capacity: Optional[int]) -> None:
    """МЕР-03: сумма билетов в продаже не больше вместимости площадки (если она задана)."""
    if capacity is not None and total > capacity:
        errors.add(field, "Билетов в продаже (%d) больше вместимости площадки (%d)" % (total, capacity))


def _now(conn: Connection) -> datetime:
    return q.scalar(conn, "SELECT CURRENT_TIMESTAMP")


# ---------------------------------------------------------------- доступ к мероприятию

_EVENT_ROW = """
    SELECT e.id, e.organizer_id, e.venue_id, e.category_id, e.api_source_id, e.source_url, e.title, e.description,
           e.start_at, e.end_at, e.age_limit, e.image_url, e.status::text AS status, e.published_at, e.created_at,
           e.updated_at, e.deleted_at, e.deleted_by
      FROM event e WHERE e.id = :id
"""


def load_event(conn: Connection, user: Any, event_id: int, lock: bool = False, what: str = "Мероприятие") -> Dict[str, Any]:
    """Строка мероприятия с проверкой доступа: чужое мероприятие организатору неотличимо от несуществующего (404),
    чтобы по ответам нельзя было узнать, какие номера заняты. Администратору доступны все.
    lock=True берёт блокировку строки: все изменения мероприятия, его типов билетов и статуса идут по очереди,
    а заказы (они берут ту же строку FOR SHARE) не проскакивают между проверкой и записью."""
    row = q.one(conn, _EVENT_ROW + (" FOR UPDATE" if lock else ""), {"id": event_id})
    if row is None or (not user.is_admin and row["organizer_id"] != user.id):
        raise not_found(what)
    return row


def ensure_manageable(row: Dict[str, Any], user: Any) -> None:
    """БП-18: мероприятия внешних источников организаторам недоступны для правки; администратору — доступны."""
    if row["api_source_id"] is not None and not user.is_admin:
        raise forbidden("Мероприятие загружено из внешнего источника: организаторам оно недоступно для правки", "external_event")


def ensure_editable(row: Dict[str, Any], user: Any) -> None:
    """Правка допустима для черновика и опубликованного мероприятия; не для корзины, отменённого и завершённого."""
    ensure_manageable(row, user)
    if row["deleted_at"] is not None:
        raise conflict("Мероприятие находится в корзине: сначала восстановите его", "event_in_trash")
    if row["status"] not in ("draft", "published"):
        raise conflict("Мероприятие %s: изменять его нельзя" % _LOCKED_RU.get(row["status"], row["status"]), "event_locked")


def interest_ids_of(conn: Connection, event_id: int) -> List[int]:
    return [r["interest_id"] for r in q.rows(conn, "SELECT interest_id FROM event_interest WHERE event_id = :e ORDER BY interest_id", {"e": event_id})]


def venue_of(conn: Connection, venue_id: int, only_active: bool = True, share: bool = False) -> Optional[Dict[str, Any]]:
    """Площадка с городом. share=True берёт на строку площадки блокировку FOR SHARE до конца транзакции: пока мероприятие
    или тип билета проверяются по вместимости площадки, её нельзя ни удалить, ни изменить (методы 80–83 берут FOR UPDATE),
    поэтому мероприятие не окажется на только что удалённой площадке, а вместимость не уменьшится под уже принятые билеты."""
    return q.one(conn, """
        SELECT v.id, v.name, v.address, v.city_id, v.capacity, v.is_ready, v.deleted_at IS NOT NULL AS is_deleted,
               c.name AS city_name, c.timezone
          FROM venue v JOIN city c ON c.id = v.city_id
         WHERE v.id = :id""" + (" AND v.deleted_at IS NULL" if only_active else "") + (" FOR SHARE OF v" if share else ""),
                 {"id": venue_id})


def active_tickets_total(conn: Connection, event_id: int, exclude_type: Optional[int] = None) -> int:
    """Билетов в продаже: сумма общего количества по активным типам (отключённые в продаже не участвуют)."""
    return int(q.scalar(conn, """SELECT COALESCE(sum(quantity_total), 0) FROM ticket_type
                                  WHERE event_id = :e AND is_active AND id IS DISTINCT FROM :x""",
                        {"e": event_id, "x": exclude_type}) or 0)


# ---------------------------------------------------------------- выборка мероприятий

_AGGREGATES = """
      LEFT JOIN LATERAL (
            SELECT count(*)::int AS ticket_types_count,
                   COALESCE(sum(t.quantity_total) FILTER (WHERE t.is_active), 0)::int AS tickets_total,
                   COALESCE(sum(t.quantity_available) FILTER (WHERE t.is_active), 0)::int AS tickets_available
              FROM ticket_type t WHERE t.event_id = e.id) tk ON TRUE
      LEFT JOIN LATERAL (
            SELECT COALESCE(sum(oi.quantity) FILTER (WHERE o.status IN ('paid', 'completed')), 0)::int AS tickets_sold,
                   COALESCE(sum(oi.quantity) FILTER (WHERE o.status = 'new'), 0)::int AS tickets_reserved,
                   COALESCE(sum(oi.quantity * oi.unit_price) FILTER (WHERE o.status IN ('paid', 'completed')), 0) AS revenue,
                   (count(DISTINCT o.id) FILTER (WHERE o.status IN ('paid', 'completed')))::int AS orders_paid,
                   (count(DISTINCT o.id) FILTER (WHERE o.status IN ('new', 'paid')))::int AS active_orders,
                   count(DISTINCT o.id)::int AS orders_total
              FROM order_item oi
              JOIN order_header o ON o.id = oi.order_id
              JOIN ticket_type t2 ON t2.id = oi.ticket_type_id
             WHERE t2.event_id = e.id) sl ON TRUE
"""

_ITEM_COLS = """
    SELECT e.id, e.title, e.status::text AS status, e.start_at, e.end_at, e.age_limit, e.image_url,
           e.category_id, cat.name AS category_name, e.venue_id, v.name AS venue_name, ci.name AS city_name,
           e.organizer_id, uo.full_name AS organizer_name, e.published_at, e.created_at, e.updated_at,
           e.rating_avg, e.rating_count, e.views_count, (e.api_source_id IS NOT NULL) AS is_external, e.deleted_at,
           tk.ticket_types_count, tk.tickets_total, tk.tickets_available,
           sl.tickets_sold, sl.tickets_reserved, sl.orders_paid, sl.active_orders, sl.orders_total, sl.revenue
"""

_VIEW_COLS = """,
           e.description, e.source_url, e.deleted_by, e.api_source_id,
           v.address AS venue_address, v.city_id AS venue_city_id, v.capacity AS venue_capacity, v.is_ready AS venue_is_ready,
           (v.deleted_at IS NOT NULL) AS venue_deleted, ci.timezone AS city_timezone,
           (SELECT count(*) FROM review r WHERE r.event_id = e.id)::int AS reviews_count
"""

_ITEM_FROM = """
      FROM event e
      JOIN category cat ON cat.id = e.category_id
      JOIN venue v ON v.id = e.venue_id
      JOIN city ci ON ci.id = v.city_id
      LEFT JOIN user_account uo ON uo.id = e.organizer_id
""" + _AGGREGATES


def actions_of(row: Dict[str, Any], user: Any, has_refs: Optional[bool] = None) -> Dict[str, bool]:
    """Что можно сделать с мероприятием сейчас. Клиент показывает только допустимое; сервер всё равно проверяет каждое действие."""
    deleted = row.get("deleted_at") is not None
    manageable = user.is_admin or not row["is_external"]
    live = manageable and not deleted
    status = row["status"]
    active = row.get("active_orders") or 0
    return {
        "can_edit": live and status in ("draft", "published"),
        "can_publish": live and status == "draft",
        "can_unpublish": live and status == "published" and active == 0,
        "can_cancel": live and status in ("draft", "published"),
        "can_delete": live and active == 0,
        "can_restore": manageable and deleted,
        "can_purge": bool(user.is_admin and deleted and has_refs is False),
    }


def events_page(conn: Connection, user: Any, params: PageParams, status: Optional[str], q_text: Optional[str],
                date_from: Optional[str], date_to: Optional[str], category_id: Optional[int], venue_id: Optional[int],
                organizer_id: Optional[int]) -> Dict[str, Any]:
    """Мои мероприятия (администратору — все). Мероприятия из корзины здесь не показываются: они в отдельном списке."""
    w = q.Where("e.deleted_at IS NULL")
    if user.is_admin:
        if organizer_id is not None:
            w.add("e.organizer_id = %s" % w.param(organizer_id))
    else:
        if organizer_id is not None and organizer_id != user.id:
            raise forbidden("Фильтр по организатору доступен администратору")
        w.add("e.organizer_id = %s" % w.param(user.id))
    statuses = parse_choices(status, EVENT_STATUSES, "status")
    if statuses:
        w.add("e.status::text = ANY(CAST(%s AS text[]))" % w.param(statuses))
    if q_text and q_text.strip():
        text_value = q_text.strip()
        pattern = w.param(q.ilike_pattern(text_value))
        cond = "e.title ILIKE %s OR v.name ILIKE %s" % (pattern, pattern)
        if text_value.isdigit() and len(text_value) <= 9:
            cond += " OR e.id = %s" % w.param(int(text_value))
        w.add(cond)
    tz = zone(None)
    start = parse_moment(date_from, "date_from", tz)
    end = parse_moment(date_to, "date_to", tz, end_of_day=True)
    if start is not None:
        w.add("e.start_at >= %s" % w.param(start))
    if end is not None:
        w.add("e.start_at <= %s" % w.param(end))
    if category_id is not None:
        w.add("e.category_id = %s" % w.param(category_id))
    if venue_id is not None:
        w.add("e.venue_id = %s" % w.param(venue_id))
    order = order_by(params, SORTS, "e.created_at DESC, e.id DESC", "e.id DESC")
    total = q.scalar(conn, "SELECT count(*) FROM event e JOIN venue v ON v.id = e.venue_id" + w.sql(), w.params)
    rows = q.rows(conn, "%s%s%s ORDER BY %s LIMIT %d OFFSET %d" % (_ITEM_COLS, _ITEM_FROM, w.sql(), order, params.page_size, params.offset), w.params)
    items = []
    for row in rows:
        row["actions"] = actions_of(row, user)
        row.pop("deleted_at", None)
        row.pop("orders_total", None)
        items.append(row)
    return page_of(items, total, params)


def event_view(conn: Connection, user: Any, event_id: int) -> Dict[str, Any]:
    """Мероприятие для редактирования: поля, площадка, интересы, типы билетов, действия и версия (ETag)."""
    from . import ticket_types  # отложенный импорт: службы ссылаются друг на друга

    row = q.one(conn, _ITEM_COLS + _VIEW_COLS + _ITEM_FROM + " WHERE e.id = :id", {"id": event_id})
    if row is None or (not user.is_admin and row["organizer_id"] != user.id):
        raise not_found("Мероприятие")
    interests = q.rows(conn, """SELECT i.id, i.name FROM event_interest ei JOIN interest i ON i.id = ei.interest_id
                                 WHERE ei.event_id = :e ORDER BY i.name, i.id""", {"e": event_id})
    ids = sorted(i["id"] for i in interests)
    row["interests"] = interests
    row["interest_ids"] = ids
    row["ticket_types"] = ticket_types.list_for_event(conn, event_id)
    row["venue"] = {"id": row["venue_id"], "name": row["venue_name"], "address": row["venue_address"], "city_id": row["venue_city_id"],
                    "city_name": row["city_name"], "capacity": row["venue_capacity"], "is_ready": row["venue_is_ready"]}
    has_refs = (row["orders_total"] + row["reviews_count"]) > 0
    row["actions"] = actions_of(row, user, has_refs)
    row["publish_blockers"] = publish_problems(_now(conn), row).items if row["status"] == "draft" and row["deleted_at"] is None else []
    row["etag"] = event_etag(row, ids)
    return row


# ---------------------------------------------------------------- проверки перед записью

def publish_problems(now: datetime, row: Dict[str, Any]) -> Problems:
    """Всё, что мешает публикации: поля формы (МЕР-03) и готовность площадки (МЕР-04)."""
    errors = Problems()
    # Импортированный локальный черновик может не иметь описания, но не готов к публикации.
    # Внешняя синхронизация публикует события по правилам источника (ВНЕ-07).
    if row["api_source_id"] is None:
        description = row["description"]
        if description is None or not 20 <= len(event_strip(description)) <= 5000:
            errors.add("description", "Опишите мероприятие подробнее (от 20 символов)")
    check_dates(errors, row["start_at"], row["end_at"], True, now)
    check_capacity(errors, "ticket_types", row["tickets_total"], row["venue_capacity"])
    if row["venue_deleted"]:
        errors.add("venue_id", "Площадка удалена из справочника: выберите другую")
    elif not row["venue_is_ready"]:
        errors.add("venue_id", "Площадка не готова к проведению мероприятий")
    return errors


def _check_references(conn: Connection, errors: Problems, category_id: Optional[int], interest_ids: Optional[Sequence[int]]) -> None:
    if category_id is not None and q.scalar(conn, "SELECT 1 FROM category WHERE id = :id", {"id": category_id}) is None:
        errors.add("category_id", "Категория не найдена")
    if interest_ids:
        found = {r["id"] for r in q.rows(conn, "SELECT id FROM interest WHERE id = ANY(CAST(:ids AS bigint[]))", {"ids": list(interest_ids)})}
        for interest_id in interest_ids:
            if interest_id not in found:
                errors.add("interest_ids", "Интерес с номером %d не найден" % interest_id)


def check_sales_period(errors: Problems, prefix: str, start: Optional[datetime], end: Optional[datetime]) -> None:
    if start is not None and end is not None and end <= start:
        errors.add(prefix + "sales_end_at", "Окончание продаж должно быть позже начала")


def _check_new_types(errors: Problems, items: Sequence[Any], tz: ZoneInfo, capacity: Optional[int]) -> None:
    """Типы билетов нового мероприятия: уникальные названия, период продаж, сумма в пределах вместимости."""
    seen = set()
    total = 0
    for i, item in enumerate(items):
        key = item.name.strip().lower()
        if key in seen:
            errors.add("ticket_types.%d.name" % i, "Тип билета с таким названием уже есть")
        seen.add(key)
        check_sales_period(errors, "ticket_types.%d." % i, aware(item.sales_start_at, tz), aware(item.sales_end_at, tz))
        if item.is_active:
            total += item.quantity_total
    check_capacity(errors, "ticket_types", total, capacity)


# ---------------------------------------------------------------- создание и правка

def create_event(conn: Connection, user: Any, body: Any) -> int:
    """МЕР-01, МЕР-02: черновик мероприятия вместе с типами билетов и интересами одной транзакцией."""
    errors = Problems()
    venue = venue_of(conn, body.venue_id, share=True)
    if venue is None:
        errors.add("venue_id", "Площадка не найдена")
    _check_references(conn, errors, body.category_id, body.interest_ids)
    tz = zone(venue["timezone"] if venue else None)
    start, end = aware(body.start_at, tz), aware(body.end_at, tz)
    check_dates(errors, start, end, True, _now(conn))
    _check_new_types(errors, body.ticket_types, tz, venue["capacity"] if venue else None)
    errors.raise_if_any()
    row = q.insert(conn, "event", {"organizer_id": user.id, "venue_id": body.venue_id, "category_id": body.category_id, "title": body.title,
                                   "description": body.description, "start_at": start, "end_at": end, "age_limit": body.age_limit,
                                   "image_url": body.image_url}, ("organizer_id",) + EVENT_WRITABLE)
    event_id = row["id"]
    _set_interests(conn, event_id, body.interest_ids, [])
    for item in body.ticket_types:
        q.insert(conn, "ticket_type", {"event_id": event_id, "name": item.name, "description": item.description, "price": item.price,
                                       "quantity_total": item.quantity_total, "quantity_available": item.quantity_total,
                                       "max_per_order": item.max_per_order, "sales_start_at": aware(item.sales_start_at, tz),
                                       "sales_end_at": aware(item.sales_end_at, tz), "is_active": item.is_active},
                 ("event_id", "name", "description", "price", "quantity_total", "quantity_available", "max_per_order",
                  "sales_start_at", "sales_end_at", "is_active"))
    return event_id


def _set_interests(conn: Connection, event_id: int, wanted: Sequence[int], current: Sequence[int]) -> None:
    removed = [i for i in current if i not in wanted]
    added = [i for i in wanted if i not in current]
    if removed:
        q.execute(conn, "DELETE FROM event_interest WHERE event_id = :e AND interest_id = ANY(CAST(:ids AS bigint[]))", {"e": event_id, "ids": removed})
    if added:
        q.execute(conn, "INSERT INTO event_interest (event_id, interest_id) SELECT :e, unnest(CAST(:ids AS bigint[]))", {"e": event_id, "ids": added})


def update_event(conn: Connection, user: Any, event_id: int, body: Any, check_version: Any) -> None:
    """МЕР-01, МЕР-03: частичное изменение. Версия сверяется после блокировки строки: два организатора не затрут правки друг друга."""
    row = load_event(conn, user, event_id, lock=True)
    ensure_editable(row, user)
    current_interests = interest_ids_of(conn, event_id)
    check_version(event_etag(row, current_interests))
    given = body.model_fields_set
    errors = Problems()
    venue_id = body.venue_id if "venue_id" in given else row["venue_id"]
    venue = venue_of(conn, venue_id, only_active=("venue_id" in given and venue_id != row["venue_id"]), share=True)
    if venue is None:
        errors.add("venue_id", "Площадка не найдена")
    venue_changed = "venue_id" in given and venue_id != row["venue_id"]
    tz = zone(venue["timezone"] if venue else None)
    start = aware(body.start_at, tz) if "start_at" in given else row["start_at"]
    end = aware(body.end_at, tz) if "end_at" in given else row["end_at"]
    start_changed = "start_at" in given and start != row["start_at"]
    if "start_at" in given or "end_at" in given:
        check_dates(errors, start, end, start_changed, _now(conn))
    if venue_changed and venue is not None:
        check_capacity(errors, "venue_id", active_tickets_total(conn, event_id), venue["capacity"])
        if row["status"] == "published" and not venue["is_ready"]:
            errors.add("venue_id", "Площадка не готова к проведению мероприятий: опубликованное мероприятие нельзя на неё перенести")
    _check_references(conn, errors, body.category_id if "category_id" in given else None, body.interest_ids if "interest_ids" in given else None)
    errors.raise_if_any()

    changes: Dict[str, Any] = {}
    for name in ("title", "description", "category_id", "venue_id", "age_limit", "image_url"):
        if name in given and getattr(body, name) != row[name]:
            changes[name] = getattr(body, name)
    if start_changed:
        changes["start_at"] = start
    if "end_at" in given and end != row["end_at"]:
        changes["end_at"] = end
    if changes:
        q.update(conn, "event", "id", event_id, changes, EVENT_WRITABLE, returning="id")
    if "interest_ids" in given and sorted(body.interest_ids) != current_interests:
        _set_interests(conn, event_id, body.interest_ids, current_interests)
    if row["status"] == "published" and any(k in changes for k in ("start_at", "end_at", "venue_id")):
        _notify_changed(conn, user, event_id, changes.get("title", row["title"]), start, end, venue, tz)


def _notify_changed(conn: Connection, user: Any, event_id: int, title: str, start: datetime, end: datetime,
                    venue: Optional[Dict[str, Any]], tz: ZoneInfo) -> int:
    """БП-26: покупатели с новыми и оплаченными заказами узнают об изменении времени или места (триггера БД на это нет)."""
    buyers = [r["user_id"] for r in q.rows(conn, """
        SELECT DISTINCT o.user_id FROM order_header o
          JOIN order_item oi ON oi.order_id = o.id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
         WHERE tt.event_id = :e AND o.status IN ('new', 'paid') AND o.user_id <> :u""", {"e": event_id, "u": user.id})]
    fmt = "%d.%m.%Y %H:%M"
    body = "Теперь мероприятие пройдёт %s — %s." % (start.astimezone(tz).strftime(fmt), end.astimezone(tz).strftime(fmt))
    if venue is not None:
        body += " Площадка: %s, %s." % (venue["name"], venue["address"])
    body += " Если новое время или место вам не подходит, оформите возврат в разделе «Мои заказы»."
    sent = 0
    for buyer in buyers:
        if notifications.notify(conn, buyer, "event_changed", "Изменение: «%s»" % title, body, event_id=event_id):
            sent += 1
    return sent


# ---------------------------------------------------------------- статусы

def _update_guarded(conn: Connection, event_id: int, assignments: str, params: Dict[str, Any], verb: str) -> None:
    """UPDATE мероприятия под защитой триггеров БД. Ошибка UA050 (есть активные заказы) приходит из БД; здесь она лишь
    дополняется числом заказов и подсказкой. Для этого UPDATE выполняется во вложенной транзакции: после ошибки основная
    остаётся рабочей и можно сделать ещё один запрос."""
    try:
        with conn.begin_nested():
            q.execute(conn, "UPDATE event SET %s WHERE id = :id" % assignments, {**params, "id": event_id})
    except DBAPIError as exc:
        if sqlstate_of(exc) != "UA050":
            raise
        counts = q.one(conn, """
            SELECT (count(DISTINCT o.id) FILTER (WHERE o.status = 'new'))::int AS new_orders,
                   (count(DISTINCT o.id) FILTER (WHERE o.status = 'paid'))::int AS paid_orders
              FROM order_item oi JOIN order_header o ON o.id = oi.order_id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
             WHERE tt.event_id = :e""", {"e": event_id})
        raise ua_error("UA050", "Нельзя %s: по мероприятию есть активные заказы (новых: %d, оплаченных: %d). "
                                "Сначала отмените мероприятие — заказы будут отменены или возвращены автоматически"
                       % (verb, counts["new_orders"], counts["paid_orders"])) from None


def publish_event(conn: Connection, user: Any, event_id: int) -> None:
    """МЕР-04: draft → published. Рассылку подписчикам и published_at выполняют триггеры БД."""
    row = load_event(conn, user, event_id, lock=True)
    ensure_manageable(row, user)
    if row["deleted_at"] is not None:
        raise conflict("Мероприятие находится в корзине: сначала восстановите его", "event_in_trash")
    if row["status"] == "published":
        return  # повторный запрос (двойной щелчок): ничего не меняем и подписчикам второй раз не пишем
    if row["status"] == "draft":
        view = q.one(conn, _ITEM_COLS + _VIEW_COLS + _ITEM_FROM + " WHERE e.id = :id", {"id": event_id})
        problems = publish_problems(_now(conn), view)
        if problems.only("venue_id") and not view["venue_deleted"]:
            raise ua_error("UA005", "Площадка «%s» не готова к проведению мероприятий: опубликовать нельзя" % view["venue_name"])
        problems.raise_if_any()
    # для отменённого и завершённого мероприятия переход запретит БД (UA010)
    q.execute(conn, "UPDATE event SET status = 'published' WHERE id = :id", {"id": event_id})


def unpublish_event(conn: Connection, user: Any, event_id: int) -> None:
    """МЕР-05: published → draft; при новых и оплаченных заказах — UA050."""
    row = load_event(conn, user, event_id, lock=True)
    ensure_manageable(row, user)
    if row["deleted_at"] is not None:
        raise conflict("Мероприятие находится в корзине: сначала восстановите его", "event_in_trash")
    if row["status"] == "draft":
        return
    _update_guarded(conn, event_id, "status = 'draft'", {}, "снять мероприятие с публикации")


def cancel_event(conn: Connection, user: Any, event_id: int) -> Dict[str, Any]:
    """МЕР-06, БП-11: отмена. Каскад (заказы, возвраты, билеты, остатки, уведомления) выполняет триггер БД в той же
    транзакции; здесь считаются только итоги для ответа. Строка мероприятия заблокирована, поэтому новые заказы и
    оплаты на это время ждут и числа до и после отмены точны."""
    row = load_event(conn, user, event_id, lock=True)
    ensure_manageable(row, user)
    if row["deleted_at"] is not None:
        raise conflict("Мероприятие находится в корзине: сначала восстановите его", "event_in_trash")
    result = {"orders_cancelled": 0, "orders_refunded": 0, "refund_amount": "0.00", "tickets_voided": 0}
    if row["status"] == "cancelled":
        return result
    before = _cancel_numbers(conn, event_id)
    q.execute(conn, "UPDATE event SET status = 'cancelled' WHERE id = :id", {"id": event_id})  # завершённое отменить нельзя: UA010
    after = _cancel_numbers(conn, event_id)
    return {"orders_cancelled": before["new_orders"], "orders_refunded": before["paid_orders"], "refund_amount": before["refund_amount"],
            "tickets_voided": after["voided"] - before["voided"]}


def _cancel_numbers(conn: Connection, event_id: int) -> Dict[str, Any]:
    return q.one(conn, """
        SELECT (SELECT count(DISTINCT o.id) FROM order_header o JOIN order_item oi ON oi.order_id = o.id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
                 WHERE tt.event_id = :e AND o.status = 'new')::int AS new_orders,
               (SELECT count(DISTINCT o.id) FROM order_header o JOIN order_item oi ON oi.order_id = o.id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
                 WHERE tt.event_id = :e AND o.status = 'paid')::int AS paid_orders,
               (SELECT COALESCE(sum(o.total_amount), 0) FROM order_header o
                 WHERE o.status = 'paid' AND o.id IN (SELECT oi.order_id FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id
                                                       WHERE tt.event_id = :e)) AS refund_amount,
               (SELECT count(*) FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
                 WHERE tt.event_id = :e AND t.status = 'cancelled')::int AS voided
    """, {"e": event_id})


# ---------------------------------------------------------------- корзина

def _keep_days(conn: Connection) -> int:
    return int(sysset.get("trash_keep_days", conn))


def _trash_numbers(conn: Connection, event_id: int) -> Dict[str, int]:
    return q.one(conn, """
        SELECT (SELECT count(DISTINCT oi.order_id) FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id WHERE tt.event_id = :e)::int AS orders_count,
               (SELECT count(*) FROM review r WHERE r.event_id = :e)::int AS reviews_count""", {"e": event_id})


def delete_event(conn: Connection, user: Any, event_id: int) -> Dict[str, Any]:
    """МЕР-08: мягкое удаление — мероприятие уходит в корзину. Повтор для уже удалённого ничего не меняет (идемпотентно)."""
    row = load_event(conn, user, event_id, lock=True)
    ensure_manageable(row, user)
    if row["deleted_at"] is None:
        _update_guarded(conn, event_id, "deleted_at = CURRENT_TIMESTAMP, deleted_by = :u", {"u": user.id}, "удалить мероприятие")
    keep = _keep_days(conn)
    deleted_at = q.scalar(conn, "SELECT deleted_at FROM event WHERE id = :id", {"id": event_id})
    numbers = _trash_numbers(conn, event_id)
    purge_at = None if numbers["orders_count"] or numbers["reviews_count"] else deleted_at + timedelta(days=keep)
    return {"id": event_id, "deleted_at": deleted_at, "purge_at": purge_at, "keep_days": keep}


def restore_event(conn: Connection, user: Any, event_id: int) -> None:
    """МЕР-08: возврат из корзины с прежним статусом. Для мероприятия не в корзине — ничего не меняет."""
    row = load_event(conn, user, event_id, lock=True)
    ensure_manageable(row, user)
    if row["deleted_at"] is not None:
        q.execute(conn, "UPDATE event SET deleted_at = NULL, deleted_by = NULL WHERE id = :id", {"id": event_id})


def purge_event(conn: Connection, user: Any, event_id: int) -> None:
    """МЕР-08, БП-16: окончательное удаление — администратор, только из корзины и только без заказов и отзывов. Типы билетов,
    интересы, избранное и рекомендации удаляются каскадом БД; уведомления остаются без ссылки на мероприятие."""
    row = load_event(conn, user, event_id, lock=True)
    if row["deleted_at"] is None:
        raise conflict("Окончательно удалить можно только мероприятие из корзины: сначала переместите его туда", "event_not_in_trash")
    numbers = _trash_numbers(conn, event_id)
    if numbers["orders_count"] or numbers["reviews_count"]:
        raise ApiError(409, "has_references", HTTP_TITLES[409],
                       "Удалить навсегда нельзя: по мероприятию есть заказы (%d) и отзывы (%d). Мероприятие остаётся в корзине"
                       % (numbers["orders_count"], numbers["reviews_count"]),
                       extra={"references": {"orders": numbers["orders_count"], "reviews": numbers["reviews_count"]}})
    q.execute(conn, "DELETE FROM event WHERE id = :id", {"id": event_id})


def trash_page(conn: Connection, user: Any, params: PageParams, q_text: Optional[str], organizer_id: Optional[int]) -> Dict[str, Any]:
    """Корзина: свои удалённые мероприятия (администратору — все) со сроком до автоочистки."""
    keep = _keep_days(conn)
    w = q.Where("e.deleted_at IS NOT NULL")
    if user.is_admin:
        if organizer_id is not None:
            w.add("e.organizer_id = %s" % w.param(organizer_id))
    else:
        if organizer_id is not None and organizer_id != user.id:
            raise forbidden("Фильтр по организатору доступен администратору")
        w.add("e.organizer_id = %s" % w.param(user.id))
    if q_text and q_text.strip():
        w.add("e.title ILIKE %s" % w.param(q.ilike_pattern(q_text.strip())))
    order = order_by(params, TRASH_SORTS, "e.deleted_at DESC, e.id DESC", "e.id DESC")
    total = q.scalar(conn, "SELECT count(*) FROM event e" + w.sql(), w.params)
    keep_param = w.param(keep)
    rows = q.rows(conn, """
        SELECT e.id, e.title, e.status::text AS status, e.start_at, e.end_at, v.name AS venue_name, ci.name AS city_name,
               e.organizer_id, uo.full_name AS organizer_name, e.deleted_at, e.deleted_by, ud.full_name AS deleted_by_name,
               (e.api_source_id IS NOT NULL) AS is_external,
               (SELECT count(DISTINCT oi.order_id) FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id WHERE tt.event_id = e.id)::int AS orders_count,
               (SELECT count(*) FROM review r WHERE r.event_id = e.id)::int AS reviews_count,
               (e.deleted_at + make_interval(days => CAST(%s AS int))) AS purge_at_raw
          FROM event e
          JOIN venue v ON v.id = e.venue_id
          JOIN city ci ON ci.id = v.city_id
          LEFT JOIN user_account uo ON uo.id = e.organizer_id
          LEFT JOIN user_account ud ON ud.id = e.deleted_by
        %s ORDER BY %s LIMIT %d OFFSET %d""" % (keep_param, w.sql(), order, params.page_size, params.offset), w.params)
    now = _now(conn)
    items = []
    for row in rows:
        has_refs = bool(row["orders_count"] or row["reviews_count"])
        raw = row.pop("purge_at_raw")
        row["purge_at"] = None if has_refs else raw
        row["days_left"] = None if has_refs else max(0, -(-int((raw - now).total_seconds()) // 86400))
        manageable = user.is_admin or not row.pop("is_external")
        row["can_restore"] = manageable
        row["can_purge"] = bool(user.is_admin and not has_refs)
        items.append(row)
    return page_of(items, total, params)
