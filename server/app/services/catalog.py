"""Каталог мероприятий и площадок: общий запрос карточек, фильтры, поиск (КАТ-01…КАТ-12).

Поиск `q` объединяет полнотекстовый поиск (tsvector, конфигурация russian), триграммы pg_trgm (опечатки) и ILIKE.
Все запросы строятся по белому списку полей и привязанным параметрам.
"""
import threading
from datetime import date, datetime, time as day_time
from typing import Any, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy.engine import Connection

from ..core.errors import unprocessable
from ..core.pagination import PageParams, order_by, page_of
from ..db import sql as q

# ---------------------------------------------------------------- карточка в списках

EVENT_COLS = """
    e.id, e.title, e.start_at, e.end_at, e.age_limit, e.image_url, e.status, e.rating_avg, e.rating_count, e.views_count,
    e.category_id, cat.name AS category_name, cat.slug AS category_slug,
    e.venue_id, v.name AS venue_name, v.address AS venue_address, v.city_id, ci.name AS city_name,
    pr.price_min, pr.price_max, COALESCE(pr.tickets_available, 0) AS tickets_available,
    e.source_url, src.code AS source_code, src.name AS source_name
"""

EVENT_FROM = """
    event e
    JOIN venue v ON v.id = e.venue_id
    JOIN city ci ON ci.id = v.city_id
    JOIN category cat ON cat.id = e.category_id
    LEFT JOIN api_source src ON src.id = e.api_source_id
    LEFT JOIN LATERAL (
        SELECT min(tt.price) AS price_min, max(tt.price) AS price_max, sum(tt.quantity_available) AS tickets_available
          FROM ticket_type tt WHERE tt.event_id = e.id AND tt.is_active
    ) pr ON true
"""

EVENT_SORTS = {
    "start_at": "e.start_at", "title": "e.title", "rating_avg": "e.rating_avg", "views_count": "e.views_count",
    "popularity": "e.views_count", "price_min": "pr.price_min", "created_at": "e.created_at", "id": "e.id",
}

ON_SALE = ("EXISTS (SELECT 1 FROM ticket_type t WHERE t.event_id = e.id AND t.is_active AND t.quantity_available > 0 "
            "AND (t.sales_end_at IS NULL OR t.sales_end_at > CURRENT_TIMESTAMP))")


DEFAULT_TZ = "Europe/Moscow"


def zone(name: Optional[str]) -> ZoneInfo:
    """Часовой пояс города; при пустом или неизвестном названии — московский."""
    try:
        return ZoneInfo(name or DEFAULT_TZ)
    except (KeyError, ValueError, OSError):
        return ZoneInfo(DEFAULT_TZ)


def parse_moment(value: Optional[str], name: str, tz: ZoneInfo, end_of_day: bool = False) -> Optional[datetime]:
    """Момент времени параметра запроса: «2026-11-20» (вся дата по поясу города) или ISO 8601 с часовым поясом."""
    if value is None or not value.strip():
        return None
    text_value = value.strip()
    try:
        if len(text_value) == 10:
            return datetime.combine(date.fromisoformat(text_value), day_time(23, 59, 59) if end_of_day else day_time.min, tzinfo=tz)
        moment = datetime.fromisoformat(text_value.replace("Z", "+00:00"))
    except ValueError:
        raise unprocessable("Ожидается дата ГГГГ-ММ-ДД или момент в формате ISO 8601", name)
    return moment if moment.tzinfo else moment.replace(tzinfo=tz)


def author_label(full_name: Optional[str]) -> str:
    """Подпись автора отзыва без раскрытия полного имени: «Иван П.»."""
    parts = (full_name or "").split()
    if not parts:
        return "Пользователь"
    return parts[0] if len(parts) == 1 else "%s %s." % (parts[0], parts[1][:1].upper())


def int_list(value: Optional[str], name: str) -> List[int]:
    """«1,2,3» → [1, 2, 3]; недопустимое значение — 422."""
    if value is None or value == "":
        return []
    result = []
    for part in str(value).split(","):
        part = part.strip()
        if not part:
            continue
        if not part.lstrip("-").isdigit():
            raise unprocessable("Параметр «%s»: ожидается список целых чисел через запятую" % name, name)
        result.append(int(part))
    return result


def event_filters(*, q_text: Optional[str] = None, category_id: Optional[str] = None, interest_id: Optional[str] = None,
                  city_id: Optional[str] = None, venue_id: Optional[str] = None, organizer_id: Optional[str] = None,
                  date_from: Optional[datetime] = None, date_to: Optional[datetime] = None, price_min: Optional[float] = None,
                  price_max: Optional[float] = None, age_max: Optional[int] = None, has_tickets: Optional[bool] = None,
                  include_past: bool = False, me: Optional[int] = None) -> q.Where:
    """Условия каталога опубликованных мероприятий (для организатора и администратора используются свои)."""
    w = q.Where("e.deleted_at IS NULL")
    w.add("e.status = 'published'" if not include_past else "e.status IN ('published', 'finished')")
    if not include_past:
        w.add("e.end_at > CURRENT_TIMESTAMP")
    for column, raw, name in (("e.category_id", category_id, "category_id"), ("v.city_id", city_id, "city_id"),
                              ("e.venue_id", venue_id, "venue_id"), ("e.organizer_id", organizer_id, "organizer_id")):
        ids = int_list(raw, name)
        if ids:
            w.add("%s = ANY(%s)" % (column, w.param(ids)))
    interests = int_list(interest_id, "interest_id")
    if interests:
        w.add("EXISTS (SELECT 1 FROM event_interest ei WHERE ei.event_id = e.id AND ei.interest_id = ANY(%s))" % w.param(interests))
    if date_from is not None:
        w.add("e.start_at >= %s" % w.param(date_from))
    if date_to is not None:
        w.add("e.start_at <= %s" % w.param(date_to))
    if price_min is not None or price_max is not None:
        cond = "EXISTS (SELECT 1 FROM ticket_type t WHERE t.event_id = e.id AND t.is_active"
        if price_min is not None:
            cond += " AND t.price >= %s" % w.param(price_min)
        if price_max is not None:
            cond += " AND t.price <= %s" % w.param(price_max)
        w.add(cond + ")")
    if age_max is not None:
        w.add("e.age_limit <= %s" % w.param(age_max))
    if has_tickets:
        w.add(ON_SALE)
    if q_text and q_text.strip():
        w.relevance = add_search(w, q_text.strip(), "e.search_vector", "e.title", ("v.name", "cat.name"))
    return w


def add_search(w: q.Where, text_value: str, vector: Optional[str], name_col: str, also_like: Sequence[str] = ()) -> str:
    """Добавляет условие поиска и возвращает выражение релевантности для сортировки.

    Совпадением считается: полнотекстовое (название и описание), вхождение строки в название, близость по триграммам
    (опечатки) и вхождение в дополнительные поля also_like (название площадки и категории — КАТ-02)."""
    p = w.param(text_value, "q")
    like = w.param(q.ilike_pattern(text_value), "ql")
    parts = ["%s ILIKE %s" % (name_col, like), "similarity(%s, %s) > 0.25" % (name_col, p)]
    parts.extend("%s ILIKE %s" % (col, like) for col in also_like)
    if vector:
        parts.insert(0, "%s @@ plainto_tsquery('russian', %s)" % (vector, p))
    w.add(" OR ".join(parts))
    rank = "similarity(%s, %s)" % (name_col, p)
    if vector:
        rank = "(ts_rank(%s, plainto_tsquery('russian', %s)) * 2 + %s)" % (vector, p, rank)
    return rank


def favorite_column(me: Optional[int], w: q.Where) -> str:
    if me is None:
        return "false AS is_favorite"
    return "EXISTS (SELECT 1 FROM favorite fv WHERE fv.user_id = %s AND fv.event_id = e.id) AS is_favorite" % w.param(me, "me")


def list_events(conn: Connection, w: q.Where, params: PageParams, me: Optional[int] = None, default_order: str = "e.start_at, e.id",
                relevance: Optional[str] = None, extra_cols: str = "", count: bool = True, joins: str = "",
                sorts: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Страница мероприятий по условиям w с учётом sort/page/fields.

    relevance — выражение для сортировки по умолчанию при текстовом поиске; joins — дополнительные соединения
    (например, с избранным), extra_cols — дополнительные столбцы (с запятой в начале), sorts — дополнительные поля sort."""
    relevance = relevance or w.relevance
    allowed = dict(EVENT_SORTS, **(sorts or {}))
    order = order_by(params, allowed, relevance + " DESC, e.start_at, e.id" if relevance else default_order, "e.id")
    where_sql = w.sql()
    fav = favorite_column(me, w)
    source = EVENT_FROM + joins
    total = q.scalar(conn, "SELECT count(*) FROM %s%s" % (source, where_sql), w.params) if count else 0
    sql = "SELECT %s, %s%s FROM %s%s ORDER BY %s LIMIT %d OFFSET %d" % (
        EVENT_COLS, fav, extra_cols, source, where_sql, order, params.page_size, params.offset)
    items = q.rows(conn, sql, w.params)
    return page_of(items, total, params)


def event_cards(conn: Connection, where: str, params: Dict[str, Any], order: str, limit: int, me: Optional[int] = None) -> List[Dict[str, Any]]:
    """Короткий список карточек без страниц (главная страница, подборки)."""
    w = q.Where()
    w.params.update(params)
    fav = favorite_column(me, w)
    sql = "SELECT %s, %s FROM %s WHERE %s ORDER BY %s LIMIT %d" % (EVENT_COLS, fav, EVENT_FROM, where, order, limit)
    return q.rows(conn, sql, w.params)


# ---------------------------------------------------------------- счётчик просмотров

class ViewsCounter:
    """Просмотры накапливаются в памяти и сбрасываются в БД планировщиком (не пишем в БД на каждый запрос)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: Dict[int, int] = {}

    def hit(self, event_id: int) -> None:
        with self._lock:
            self._counts[event_id] = self._counts.get(event_id, 0) + 1

    def drain(self) -> Dict[int, int]:
        with self._lock:
            counts, self._counts = self._counts, {}
        return counts

    def restore(self, counts: Dict[int, int]) -> None:
        with self._lock:
            for k, v in counts.items():
                self._counts[k] = self._counts.get(k, 0) + v


views = ViewsCounter()


def flush_views(conn: Connection) -> int:
    counts = views.drain()
    if not counts:
        return 0
    try:
        for event_id in sorted(counts):
            q.execute(conn, "UPDATE event SET views_count = views_count + :n WHERE id = :id", {"n": counts[event_id], "id": event_id})
    except Exception:
        views.restore(counts)
        raise
    return len(counts)


# ---------------------------------------------------------------- площадки

VENUE_SORTS = {"name": "v.name", "rating_avg": "rt.rating_avg", "events_count": "ev.events_count", "city": "ci.name", "id": "v.id"}

VENUE_COLS = """
    v.id, v.name, v.address, v.city_id, ci.name AS city_name, v.latitude, v.longitude, v.capacity, v.phone, v.website_url,
    v.description, v.is_ready, rt.rating_avg, COALESCE(rt.rating_count, 0) AS rating_count, COALESCE(ev.events_count, 0) AS events_count
"""

VENUE_FROM = """
    venue v
    JOIN city ci ON ci.id = v.city_id
    LEFT JOIN LATERAL (
        SELECT round(sum(e.rating_avg * e.rating_count) / NULLIF(sum(e.rating_count), 0), 2) AS rating_avg,
               COALESCE(sum(e.rating_count), 0) AS rating_count
          FROM event e WHERE e.venue_id = v.id AND e.deleted_at IS NULL AND e.status IN ('published', 'finished') AND e.rating_count > 0
    ) rt ON true
    LEFT JOIN LATERAL (
        SELECT count(*) AS events_count FROM event e
         WHERE e.venue_id = v.id AND e.deleted_at IS NULL AND e.status = 'published' AND e.end_at > CURRENT_TIMESTAMP
    ) ev ON true
"""


def list_venues(conn: Connection, params: PageParams, q_text: Optional[str], city_id: Optional[str], min_rating: Optional[float],
                only_ready: bool = False) -> Dict[str, Any]:
    w = q.Where("v.deleted_at IS NULL")
    relevance = None
    cities = int_list(city_id, "city_id")
    if cities:
        w.add("v.city_id = ANY(%s)" % w.param(cities))
    if min_rating is not None:
        w.add("rt.rating_avg >= %s" % w.param(min_rating))
    if only_ready:
        w.add("v.is_ready")
    if q_text and q_text.strip():
        relevance = add_search(w, q_text.strip(), None, "v.name")
    order = order_by(params, VENUE_SORTS, (relevance + " DESC, v.name") if relevance else "v.name, v.id", "v.id")
    total = q.scalar(conn, "SELECT count(*) FROM %s%s" % (VENUE_FROM, w.sql()), w.params)
    items = q.rows(conn, "SELECT %s FROM %s%s ORDER BY %s LIMIT %d OFFSET %d" % (
        VENUE_COLS, VENUE_FROM, w.sql(), order, params.page_size, params.offset), w.params)
    return page_of(items, total, params)


def get_venue(conn: Connection, venue_id: int) -> Optional[Dict[str, Any]]:
    return q.one(conn, "SELECT %s FROM %s WHERE v.id = :id AND v.deleted_at IS NULL" % (VENUE_COLS, VENUE_FROM), {"id": venue_id})


def interest_names(conn: Connection, event_id: int) -> List[Dict[str, Any]]:
    return q.rows(conn, """
        SELECT i.id, i.name, i.slug FROM event_interest ei JOIN interest i ON i.id = ei.interest_id
         WHERE ei.event_id = :e ORDER BY i.name
    """, {"e": event_id})


def event_etag(row: Dict[str, Any], interests: Sequence[int]) -> str:
    """ETag редактируемого содержимого мероприятия — для If-Match при изменении (метод 64 и далее)."""
    from ..core.etag import make_etag

    return make_etag(*event_content_etag_parts(row, interests))


def event_content_etag_parts(row: Dict[str, Any], interests: Sequence[int]) -> List[Any]:
    """Части ETag мероприятия: по содержимому редактируемых полей, а не по updated_at — счётчик просмотров,
    рейтинг и остатки билетов не должны давать ложных конфликтов 412 при редактировании."""
    return [row["id"], row["title"], row.get("description"), row["start_at"], row["end_at"], row["venue_id"], row["category_id"],
            row["age_limit"], row.get("image_url"), row["status"], row.get("source_url"), row.get("deleted_at"),
            ",".join(str(i) for i in sorted(interests))]
