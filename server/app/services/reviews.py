"""Отзывы и модерация (БП-19…БП-23).

Что делают триггеры БД и чего здесь нет намеренно: fn_review_check_purchase при создании отзыва проверяет покупку
(UA020) и начало мероприятия (UA021); fn_review_before_update возвращает правку одобренного или отклонённого отзыва
в «pending»; fn_review_after_write пересчитывает рейтинг мероприятия и уведомляет автора о решении модератора
(«Ваш отзыв опубликован / отклонён»); fn_check_status_transition проверяет переходы статусов.
"""
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.engine import Connection

from ..core.errors import forbidden, not_found, ua_error, unprocessable
from ..core.etag import make_etag
from ..core.pagination import PageParams, order_by, page_of, parse_choices
from ..db import sql as q
from ..schemas.reviews import REASON_MAX, REASON_MIN, REVIEW_STATUSES
from .catalog import parse_moment, zone
from .orders import EVENT_BRIEF_COLS, nest_event

MY_SORTS = {"created_at": "r.created_at", "updated_at": "r.updated_at", "rating": "r.rating", "id": "r.id"}
QUEUE_SORTS = {"created_at": "r.created_at", "updated_at": "r.updated_at", "rating": "r.rating", "id": "r.id"}

_MY_SELECT = """
    SELECT r.id, r.event_id, r.rating, r.content, r.status::text AS status, r.reject_reason, r.moderated_at, r.created_at, r.updated_at,
           %s
      FROM review r
      JOIN event e ON e.id = r.event_id JOIN venue v ON v.id = e.venue_id JOIN city c ON c.id = v.city_id
""" % EVENT_BRIEF_COLS

_QUEUE_SELECT = """
    SELECT r.id, r.rating, r.content, r.status::text AS status, r.reject_reason, r.created_at, r.updated_at, r.moderated_at,
           m.full_name AS moderator_name,
           u.id AS a_id, u.login AS a_login, u.full_name AS a_full_name,
           e.id AS ev_id, e.title AS ev_title, e.start_at AS ev_start_at, e.status::text AS ev_status
      FROM review r
      JOIN user_account u ON u.id = r.user_id
      JOIN event e ON e.id = r.event_id
      LEFT JOIN user_account m ON m.id = r.moderated_by
"""


def _nest(row: Dict[str, Any], prefix: str, name: str) -> Dict[str, Any]:
    row[name] = {key[len(prefix):]: row.pop(key) for key in [k for k in row if k.startswith(prefix)]}
    return row


def _queue_item(row: Dict[str, Any]) -> Dict[str, Any]:
    _nest(row, "a_", "author")
    return _nest(row, "ev_", "event")


# ---------------------------------------------------------------- свои отзывы

def get_my_review(conn: Connection, user_id: int, review_id: int) -> Dict[str, Any]:
    row = q.one(conn, _MY_SELECT + " WHERE r.id = :id AND r.user_id = :u AND r.deleted_at IS NULL", {"id": review_id, "u": user_id})
    if row is None:
        raise not_found("Отзыв")
    return nest_event(row)


def my_reviews(conn: Connection, user_id: int, params: PageParams, status: Optional[str]) -> Dict[str, Any]:
    w = q.Where("r.user_id = :u", "r.deleted_at IS NULL")
    w.params["u"] = user_id
    statuses = parse_choices(status, REVIEW_STATUSES, "status")
    if statuses:
        w.add("r.status::text = ANY(CAST(%s AS text[]))" % w.param(statuses))
    order = order_by(params, MY_SORTS, "r.created_at DESC, r.id DESC", "r.id DESC")
    total = q.scalar(conn, "SELECT count(*) FROM review r" + w.sql(), w.params)
    rows = q.rows(conn, "%s%s ORDER BY %s LIMIT %d OFFSET %d" % (_MY_SELECT, w.sql(), order, params.page_size, params.offset), w.params)
    return page_of([nest_event(r) for r in rows], total, params)


def upsert_my_review(conn: Connection, user_id: int, event_id: int, rating: int, content: str) -> Tuple[Dict[str, Any], bool]:
    """Создаёт отзыв или меняет действующий. Возвращает (отзыв, создан ли новый).

    Параллельные запросы одного пользователя по одному мероприятию (двойной щелчок «Отправить») выстраиваются в очередь
    консультативной блокировкой: второй видит уже созданный отзыв и обновляет его, а не получает ошибку уникальности."""
    if q.scalar(conn, "SELECT 1 FROM event WHERE id = :e AND deleted_at IS NULL AND status <> 'draft'", {"e": event_id}) is None:
        raise not_found("Мероприятие")
    q.scalar(conn, "SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))", {"k": "review:%d:%d" % (user_id, event_id)})
    current = q.one(conn, "SELECT id, rating, content FROM review WHERE user_id = :u AND event_id = :e AND deleted_at IS NULL FOR UPDATE",
                    {"u": user_id, "e": event_id})
    if current is not None:
        # Без изменений отзыв не трогаем: иначе одобренный отзыв зря ушёл бы на повторную модерацию
        if current["rating"] != rating or current["content"] != content:
            q.execute(conn, "UPDATE review SET rating = :r, content = :c WHERE id = :id", {"r": rating, "c": content, "id": current["id"]})
        return get_my_review(conn, user_id, current["id"]), False
    row = q.insert(conn, "review", {"user_id": user_id, "event_id": event_id, "rating": rating, "content": content},
                   ["user_id", "event_id", "rating", "content"])
    return get_my_review(conn, user_id, row["id"]), True


def delete_my_review(conn: Connection, user_id: int, event_id: int) -> bool:
    """Мягкое удаление; рейтинг мероприятия пересчитывает триггер. Потом можно написать новый отзыв."""
    return q.execute(conn, "UPDATE review SET deleted_at = CURRENT_TIMESTAMP WHERE user_id = :u AND event_id = :e AND deleted_at IS NULL",
                     {"u": user_id, "e": event_id}) > 0


# ---------------------------------------------------------------- модерация

def queue_page(conn: Connection, params: PageParams, status: Optional[str], event_id: Optional[int],
               date_from: Optional[str], date_to: Optional[str]) -> Dict[str, Any]:
    w = q.Where("r.deleted_at IS NULL")
    statuses = ["pending"] if status is None else (list(REVIEW_STATUSES) if status.strip() == "all" else parse_choices(status, REVIEW_STATUSES + ("all",), "status"))
    if statuses and len(statuses) < len(REVIEW_STATUSES):
        w.add("r.status::text = ANY(CAST(%s AS text[]))" % w.param(statuses))
    if event_id is not None:
        w.add("r.event_id = %s" % w.param(event_id))
    tz = zone(None)
    start = parse_moment(date_from, "date_from", tz)
    end = parse_moment(date_to, "date_to", tz, end_of_day=True)
    if start is not None:
        w.add("r.created_at >= %s" % w.param(start))
    if end is not None:
        w.add("r.created_at <= %s" % w.param(end))
    # Очередь разбирается по порядку поступления; история решений — недавние первыми
    default = "r.created_at, r.id" if statuses == ["pending"] else "r.updated_at DESC, r.id DESC"
    order = order_by(params, QUEUE_SORTS, default, "r.id")
    total = q.scalar(conn, "SELECT count(*) FROM review r" + w.sql(), w.params)
    rows = q.rows(conn, "%s%s ORDER BY %s LIMIT %d OFFSET %d" % (_QUEUE_SELECT, w.sql(), order, params.page_size, params.offset), w.params)
    return page_of([_queue_item(r) for r in rows], total, params)


def review_etag(row: Dict[str, Any]) -> str:
    """Версия отзыва: меняется при правке автором и при решении модератора."""
    return make_etag("review", row["id"], row["updated_at"], row["status"])


def allowed_decisions(status: str, is_author: bool) -> list:
    if is_author:
        return []
    return {"pending": ["approved", "rejected"], "approved": ["rejected"]}.get(status, [])


def detail(conn: Connection, review_id: int, moderator_id: int) -> Dict[str, Any]:
    row = q.one(conn, _QUEUE_SELECT + " WHERE r.id = :id AND r.deleted_at IS NULL", {"id": review_id})
    if row is None:
        raise not_found("Отзыв")
    row = _queue_item(row)
    author_id, event_id = row["author"]["id"], row["event"]["id"]
    stats = q.one(conn, """
        SELECT u.created_at AS registered_at,
               count(r.id)::int AS reviews_total,
               (count(r.id) FILTER (WHERE r.status = 'approved'))::int AS reviews_approved,
               (count(r.id) FILTER (WHERE r.status = 'rejected'))::int AS reviews_rejected,
               (count(r.id) FILTER (WHERE r.status = 'pending'))::int AS reviews_pending
          FROM user_account u LEFT JOIN review r ON r.user_id = u.id AND r.deleted_at IS NULL
         WHERE u.id = :u GROUP BY u.created_at""", {"u": author_id})
    purchase = q.one(conn, """
        SELECT count(DISTINCT o.id)::int AS orders, COALESCE(sum(oi.quantity), 0)::int AS tickets
          FROM order_header o JOIN order_item oi ON oi.order_id = o.id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
         WHERE o.user_id = :u AND tt.event_id = :e AND o.status IN ('paid', 'completed')""", {"u": author_id, "e": event_id})
    purchase["verified"] = purchase["orders"] > 0
    event = nest_event(q.one(conn, """
        SELECT %s, e.rating_avg, e.rating_count
          FROM event e JOIN venue v ON v.id = e.venue_id JOIN city c ON c.id = v.city_id WHERE e.id = :e""" % EVENT_BRIEF_COLS, {"e": event_id}))
    row.update({"author_stats": stats, "purchase": purchase,
                "event": {**event.pop("event"), "rating_avg": event["rating_avg"], "rating_count": event["rating_count"]},
                "allowed_decisions": allowed_decisions(row["status"], author_id == moderator_id)})
    return row


def decide(conn: Connection, moderator: Any, review_id: int, decision: str, reason: Optional[str], check_version: Any) -> Dict[str, Any]:
    """Решение модератора. Строка блокируется, версия сверяется с If-Match: отзыв, который автор успел изменить, нельзя
    одобрить «вслепую». Повторное решение того же вида ничего не меняет и не создаёт второго уведомления."""
    row = q.one(conn, "SELECT id, user_id, status::text AS status, reject_reason, updated_at FROM review WHERE id = :id AND deleted_at IS NULL FOR UPDATE",
                {"id": review_id})
    if row is None:
        raise not_found("Отзыв")
    check_version(review_etag(row))
    if row["user_id"] == moderator.id:
        raise forbidden("Нельзя модерировать собственный отзыв", code="own_review")
    if decision == "rejected" and (reason is None or len(reason) < REASON_MIN):
        raise unprocessable("Укажите причину отклонения (не короче %d знаков) — без неё автор не поймёт, что исправить" % REASON_MIN, "reason")
    if decision == "rejected" and len(reason) > REASON_MAX:
        raise unprocessable("Причина отклонения — не более %d знаков" % REASON_MAX, "reason")
    if row["status"] == decision:
        return _queue_item(q.one(conn, _QUEUE_SELECT + " WHERE r.id = :id", {"id": review_id}))
    if row["status"] == "rejected":
        raise ua_error("UA010", "Отклонённый отзыв нельзя одобрить: автор должен исправить текст и отправить его повторно")
    q.execute(conn, """UPDATE review SET status = CAST(:s AS review_status), moderated_by = :m, moderated_at = CURRENT_TIMESTAMP,
                              reject_reason = :r WHERE id = :id""",
              {"s": decision, "m": moderator.id, "r": reason if decision == "rejected" else None, "id": review_id})
    return _queue_item(q.one(conn, _QUEUE_SELECT + " WHERE r.id = :id", {"id": review_id}))
