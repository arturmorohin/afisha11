"""Каталог (приложение Г.3, методы 23–32): главная, мероприятия, типы билетов, отзывы, погода, площадки, геокодирование."""
from decimal import Decimal
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query, Request, Response

from ..core.deps import CurrentUser, guard, optional_user
from ..core.errors import not_found, unprocessable
from ..core.etag import apply_etag, etag_of_json
from ..core.pagination import PageParams, order_by, page_of, page_params, respond
from ..db import sql as q
from ..db.session import run_tx
from ..integrations import nominatim, open_meteo
from ..integrations.http import ExternalApiError
from ..schemas.catalog import (EventCard, EventDetail, GeoOut, HomeOut, ReviewPublic, TicketTypesOut, VenueOut, WeatherOut)
from ..schemas.common import Page, errs
from ..services import catalog, recommendations
from ..services import settings as sysset

router = APIRouter(tags=["Каталог"])

# Мероприятия в этих статусах видны всем; черновики — только организатору и администратору
PUBLIC_STATUSES = ("published", "finished", "cancelled")

_NOT_MODIFIED = {304: {"description": "Данные не изменились: If-None-Match совпал с текущим ETag"}}


def _owner_or_admin(user: Optional[CurrentUser], organizer_id: Optional[int]) -> bool:
    return user is not None and (user.is_admin or (organizer_id is not None and user.id == organizer_id))


def _visible_event(conn, event_id: int, user: Optional[CurrentUser]) -> Dict[str, Any]:
    """Мероприятие, доступное этому читателю, иначе 404 (для чужих черновиков 404, а не 403 — их существование не раскрывается)."""
    row = q.one(conn, """
        SELECT e.id, e.status, e.organizer_id, e.start_at, e.end_at, e.venue_id FROM event e
         WHERE e.id = :id AND e.deleted_at IS NULL""", {"id": event_id})
    if row is None or (row["status"] not in PUBLIC_STATUSES and not _owner_or_admin(user, row["organizer_id"])):
        raise not_found("Мероприятие")
    return row


def _city_timezone(conn, city_id: Optional[str]) -> Optional[str]:
    ids = catalog.int_list(city_id, "city_id")
    return q.scalar(conn, "SELECT timezone FROM city WHERE id = :c", {"c": ids[0]}) if len(ids) == 1 else None


# ---------------------------------------------------------------- 23. Главная страница

@router.get("/home", response_model=HomeOut, summary="Главная страница: ближайшие, популярные, рекомендации, категории, подборки",
            responses=errs(422))
def home(city_id: Optional[int] = Query(None, ge=1, description="Показать афишу одного города"),
         user: Optional[CurrentUser] = Depends(optional_user)):
    """Всё для главной страницы одним ответом. Для гостя `recommendations` пуст, а `recommendations_available` = false —
    клиент показывает приглашение войти."""
    me = user.id if user else None

    def tx(conn):
        base = "e.deleted_at IS NULL AND e.status = 'published' AND e.end_at > CURRENT_TIMESTAMP"
        params: Dict[str, Any] = {}
        if city_id:
            base += " AND v.city_id = :city"
            params["city"] = city_id
        upcoming = catalog.event_cards(conn, base, params, "e.start_at, e.id", 8, me)
        popular = catalog.event_cards(conn, base, params, "e.views_count DESC, e.start_at, e.id", 8, me)
        categories = q.rows(conn, """
            SELECT cat.id, cat.name, cat.slug, count(e.id) AS events_count
              FROM category cat
              LEFT JOIN event e ON e.category_id = cat.id AND e.deleted_at IS NULL AND e.status = 'published'
                               AND e.end_at > CURRENT_TIMESTAMP
                               AND (CAST(:city AS bigint) IS NULL OR e.venue_id IN (SELECT id FROM venue WHERE city_id = :city))
             GROUP BY cat.id, cat.name, cat.slug, cat.sort_order
             ORDER BY cat.sort_order, cat.name""", {"city": city_id})
        collections = []
        for cat in sorted((c for c in categories if c["events_count"] > 0), key=lambda c: -c["events_count"])[:3]:
            items = catalog.event_cards(conn, base + " AND e.category_id = :cat", dict(params, cat=cat["id"]),
                                        "e.rating_avg DESC NULLS LAST, e.views_count DESC, e.start_at, e.id", 6, me)
            collections.append({"category": cat, "items": items})
        where = q.Where("v.deleted_at IS NULL", "v.is_ready")
        if city_id:
            where.add("v.city_id = :city", city=city_id)
        venues = q.rows(conn, "SELECT %s FROM %s%s ORDER BY ev.events_count DESC NULLS LAST, rt.rating_avg DESC NULLS LAST, v.name LIMIT 6"
                        % (catalog.VENUE_COLS, catalog.VENUE_FROM, where.sql()), where.params)
        recs = recommendations.list_for_user(conn, me, 8)["items"] if me else []
        return {
            "city_id": city_id, "upcoming": upcoming, "popular": popular, "recommendations": recs,
            "recommendations_available": me is not None,
            "recommendations_hint": None if me else "Войдите, чтобы видеть персональные рекомендации",
            "categories": categories, "collections": collections, "popular_venues": venues,
        }

    # рекомендации при устаревшем кеше пересчитываются — это запись, поэтому для вошедшего транзакция не «только чтение»
    return run_tx(tx, user_id=me, readonly=me is None, ip=user.ip if user else None)


# ---------------------------------------------------------------- 24. Каталог мероприятий

@router.get("/events", response_model=Page[EventCard], summary="Каталог мероприятий: поиск, фильтры, сортировка, страницы",
            responses=errs(422))
def list_events(
    q_text: Optional[str] = Query(None, alias="q", max_length=200, description="Поиск по названию, описанию, площадке и категории (в том числе с опечатками)"),
    category_id: Optional[str] = Query(None, description="Идентификатор категории или список через запятую", examples=["1,2"]),
    interest_id: Optional[str] = Query(None, description="Идентификатор интереса или список через запятую"),
    city_id: Optional[str] = Query(None, description="Идентификатор города или список через запятую"),
    venue_id: Optional[str] = Query(None, description="Идентификатор площадки или список через запятую"),
    organizer_id: Optional[str] = Query(None, description="Идентификатор организатора или список через запятую"),
    date_from: Optional[str] = Query(None, description="Начало периода: ГГГГ-ММ-ДД или момент ISO 8601; включительно", examples=["2026-11-20"]),
    date_to: Optional[str] = Query(None, description="Конец периода: ГГГГ-ММ-ДД (до конца суток) или момент ISO 8601; включительно"),
    price_min: Optional[Decimal] = Query(None, ge=0, description="Есть билет не дешевле"),
    price_max: Optional[Decimal] = Query(None, ge=0, description="Есть билет не дороже"),
    age_max: Optional[int] = Query(None, ge=0, le=21, description="Возрастное ограничение не выше"),
    has_tickets: Optional[bool] = Query(None, description="Только с билетами в продаже"),
    params: PageParams = Depends(page_params),
    user: Optional[CurrentUser] = Depends(optional_user),
):
    """Опубликованные и ещё не закончившиеся мероприятия. Сортировка: `sort=start_at,-rating_avg`; допустимые поля —
    start_at, title, rating_avg, views_count, popularity, price_min, created_at, id. При текстовом поиске без `sort`
    выше стоят более подходящие результаты."""
    if price_min is not None and price_max is not None and price_min > price_max:
        raise unprocessable("Цена «от» больше цены «до»", "price_min")

    def tx(conn):
        tz = catalog.zone(_city_timezone(conn, city_id))
        start = catalog.parse_moment(date_from, "date_from", tz)
        end = catalog.parse_moment(date_to, "date_to", tz, end_of_day=True)
        if start and end and start > end:
            raise unprocessable("Начало периода позже его конца", "date_from")
        w = catalog.event_filters(q_text=q_text, category_id=category_id, interest_id=interest_id, city_id=city_id,
                                  venue_id=venue_id, organizer_id=organizer_id, date_from=start, date_to=end,
                                  price_min=price_min, price_max=price_max, age_max=age_max, has_tickets=has_tickets)
        return catalog.list_events(conn, w, params, user.id if user else None)

    return respond(run_tx(tx, readonly=True), params)


# ---------------------------------------------------------------- 25. Карточка мероприятия

_DETAIL_SQL = """
    SELECT {cols}, {fav}, e.description, e.organizer_id, e.published_at,
           org.full_name AS organizer_name,
           v.latitude AS venue_latitude, v.longitude AS venue_longitude, v.capacity AS venue_capacity,
           v.phone AS venue_phone, v.website_url AS venue_website_url, v.is_ready AS venue_is_ready,
           src.last_sync_at AS source_synced_at, e.source_fetched_at, e.source_stale,
           ({on_sale} AND v.is_ready AND e.status = 'published' AND e.end_at > CURRENT_TIMESTAMP) AS can_buy
      FROM {frm}
      LEFT JOIN user_account org ON org.id = e.organizer_id
     WHERE e.id = :id AND e.deleted_at IS NULL
"""


def load_event_detail(conn, event_id: int, user: Optional[CurrentUser]) -> Dict[str, Any]:
    w = q.Where()
    fav = catalog.favorite_column(user.id if user else None, w)
    sql = _DETAIL_SQL.format(cols=catalog.EVENT_COLS, fav=fav, on_sale=catalog.ON_SALE, frm=catalog.EVENT_FROM)
    row = q.one(conn, sql, dict(w.params, id=event_id))
    if row is None or (row["status"] not in PUBLIC_STATUSES and not _owner_or_admin(user, row["organizer_id"])):
        raise not_found("Мероприятие")
    row["venue"] = {
        "id": row["venue_id"], "name": row["venue_name"], "address": row["venue_address"], "city_id": row["city_id"],
        "city_name": row["city_name"], "latitude": row.pop("venue_latitude"), "longitude": row.pop("venue_longitude"),
        "capacity": row.pop("venue_capacity"), "phone": row.pop("venue_phone"), "website_url": row.pop("venue_website_url"),
        "is_ready": row.pop("venue_is_ready"),
    }
    organizer_name = row.pop("organizer_name")
    row["organizer"] = {"id": row["organizer_id"], "name": organizer_name} if row["organizer_id"] and organizer_name else None
    row["interests"] = catalog.interest_names(conn, event_id)
    distribution = {str(i): 0 for i in range(1, 6)}
    for item in q.rows(conn, "SELECT rating, count(*) AS n FROM review WHERE event_id = :e AND status = 'approved' "
                             "AND deleted_at IS NULL GROUP BY rating", {"e": event_id}):
        distribution[str(item["rating"])] = item["n"]
    row["reviews"] = {"rating_avg": row["rating_avg"], "rating_count": row["rating_count"], "distribution": distribution}
    synced = row.pop("source_synced_at")
    fetched, stale = row.pop("source_fetched_at"), row.pop("source_stale")
    row["source"] = ({"code": row["source_code"], "name": row["source_name"], "url": row["source_url"], "synced_at": synced,
                      "fetched_at": fetched, "stale": stale} if row["source_code"] else None)
    return row


@router.get("/events/{event_id}", response_model=EventDetail, summary="Карточка мероприятия", responses={**errs(404), **_NOT_MODIFIED})
def get_event(event_id: int, request: Request, response: Response, user: Optional[CurrentUser] = Depends(optional_user)):
    """Описание, площадка с координатами для карты, организатор, интересы, сводка по отзывам и источник (для данных
    внешних API). Ответ содержит ETag; повторный запрос с `If-None-Match` получает 304. Просмотр засчитывается
    в `views_count` (просмотры самого организатора и администратора не считаются)."""
    row = run_tx(lambda c: load_event_detail(c, event_id, user), readonly=True)
    if not _owner_or_admin(user, row["organizer_id"]):
        catalog.views.hit(event_id)
    apply_etag(request, response, etag_of_json({k: v for k, v in row.items() if k != "views_count"}))
    return row


# ---------------------------------------------------------------- 26. Типы билетов мероприятия

_TICKET_TYPES_SQL = """
    SELECT t.id, t.event_id, t.name, t.description, t.price, t.quantity_total, t.quantity_available, t.max_per_order,
           t.sales_start_at, t.sales_end_at,
           CASE WHEN e.status <> 'published' OR e.end_at <= CURRENT_TIMESTAMP
                     OR (t.sales_end_at IS NOT NULL AND t.sales_end_at <= CURRENT_TIMESTAMP) THEN 'ended'
                WHEN t.sales_start_at IS NOT NULL AND t.sales_start_at > CURRENT_TIMESTAMP THEN 'not_started'
                WHEN t.quantity_available <= 0 THEN 'sold_out'
                ELSE 'on_sale' END AS sale_status
      FROM ticket_type t JOIN event e ON e.id = t.event_id
     WHERE t.event_id = :e AND t.is_active
     ORDER BY t.price, t.id
"""


@router.get("/events/{event_id}/ticket-types", response_model=TicketTypesOut, summary="Типы билетов с остатками и ограничениями",
            responses=errs(404))
def event_ticket_types(event_id: int, user: Optional[CurrentUser] = Depends(optional_user)):
    """Активные типы билетов: цена, свободный остаток, предел на заказ и состояние продажи (`on_sale`, `not_started`,
    `ended`, `sold_out`). У мероприятий внешних источников билетов может не быть — тогда список пуст."""
    def tx(conn):
        _visible_event(conn, event_id, user)
        return {
            "event_id": event_id,
            "max_tickets_per_order": sysset.get("max_tickets_per_order", conn),
            "order_reservation_minutes": sysset.get("order_reservation_minutes", conn),
            "items": q.rows(conn, _TICKET_TYPES_SQL, {"e": event_id}),
        }

    return run_tx(tx, readonly=True)


# ---------------------------------------------------------------- 27. Отзывы мероприятия

REVIEW_SORTS = {"created_at": "r.created_at", "rating": "r.rating", "id": "r.id"}


@router.get("/events/{event_id}/reviews", response_model=Page[ReviewPublic], summary="Одобренные отзывы о мероприятии", responses=errs(404))
def event_reviews(event_id: int, params: PageParams = Depends(page_params), user: Optional[CurrentUser] = Depends(optional_user)):
    """Только одобренные модератором отзывы, новые первыми. Имя автора сокращается («Иван П.»); `is_mine` отмечает отзыв
    текущего пользователя. Сортировка: `sort=-created_at` или `sort=-rating`."""
    def tx(conn):
        _visible_event(conn, event_id, user)
        order = order_by(params, REVIEW_SORTS, "r.created_at DESC, r.id DESC", "r.id")
        where = "r.event_id = :e AND r.status = 'approved' AND r.deleted_at IS NULL"
        total = q.scalar(conn, "SELECT count(*) FROM review r WHERE " + where, {"e": event_id})
        items = q.rows(conn, """
            SELECT r.id, r.rating, r.content, r.created_at, r.updated_at, r.user_id, u.full_name
              FROM review r JOIN user_account u ON u.id = r.user_id WHERE %s ORDER BY %s LIMIT :lim OFFSET :off
        """ % (where, order), {"e": event_id, "lim": params.page_size, "off": params.offset})
        for item in items:
            item["author"] = catalog.author_label(item.pop("full_name"))
            item["is_mine"] = user is not None and item.pop("user_id") == user.id
        return page_of(items, total, params)

    return respond(run_tx(tx, readonly=True), params)


# ---------------------------------------------------------------- 28. Погода на дату мероприятия

@router.get("/events/{event_id}/weather", response_model=WeatherOut, summary="Прогноз погоды на дату мероприятия (Open-Meteo)",
            responses=errs(404))
def event_weather(event_id: int, user: Optional[CurrentUser] = Depends(optional_user)):
    """Прогноз по координатам площадки (при их отсутствии — по координатам города) на дату начала по времени города.
    Источник даёт прогноз на 16 суток: для более далёких и прошедших дат и при недоступности источника без кеша ответ
    приходит с `available = false` и пояснением — карточка мероприятия при этом не ломается."""
    def tx(conn):
        _visible_event(conn, event_id, user)
        return q.one(conn, """
            SELECT e.start_at, COALESCE(v.latitude, ci.latitude) AS lat, COALESCE(v.longitude, ci.longitude) AS lon, ci.timezone
              FROM event e JOIN venue v ON v.id = e.venue_id JOIN city ci ON ci.id = v.city_id WHERE e.id = :id
        """, {"id": event_id})

    row = run_tx(tx, readonly=True)
    if row["lat"] is None or row["lon"] is None:
        data = open_meteo.unavailable("no_coordinates", "У площадки нет координат: прогноз недоступен")
    else:
        tz = catalog.zone(row["timezone"])
        try:
            data = open_meteo.forecast(row["lat"], row["lon"], row["start_at"].astimezone(tz).date(), tz.key,
                                       user_id=user.id if user else None)
        except ExternalApiError:
            data = open_meteo.unavailable("source_unavailable", "Данные временно недоступны")
    data["event_id"] = event_id
    return data


# ---------------------------------------------------------------- 29–31. Площадки

@router.get("/venues", response_model=Page[VenueOut], summary="Площадки: поиск, город, рейтинг", responses=errs(422))
def list_venues(
    q_text: Optional[str] = Query(None, alias="q", max_length=200, description="Поиск по названию площадки"),
    city_id: Optional[str] = Query(None, description="Идентификатор города или список через запятую"),
    min_rating: Optional[float] = Query(None, ge=0, le=5, description="Рейтинг не ниже"),
    params: PageParams = Depends(page_params),
):
    """Рейтинг площадки — среднее оценок одобренных отзывов её мероприятий. Сортировка: name, rating_avg, events_count,
    city, id."""
    return respond(run_tx(lambda c: catalog.list_venues(c, params, q_text, city_id, min_rating), readonly=True), params)


@router.get("/venues/{venue_id}", response_model=VenueOut, summary="Карточка площадки", responses=errs(404))
def get_venue(venue_id: int):
    venue = run_tx(lambda c: catalog.get_venue(c, venue_id), readonly=True)
    if venue is None:
        raise not_found("Площадка")
    return venue


@router.get("/venues/{venue_id}/events", response_model=Page[EventCard], summary="Ближайшие мероприятия площадки", responses=errs(404))
def venue_events(venue_id: int, params: PageParams = Depends(page_params), user: Optional[CurrentUser] = Depends(optional_user)):
    def tx(conn):
        if catalog.get_venue(conn, venue_id) is None:
            raise not_found("Площадка")
        return catalog.list_events(conn, catalog.event_filters(venue_id=str(venue_id)), params, user.id if user else None)

    return respond(run_tx(tx, readonly=True), params)


# ---------------------------------------------------------------- 32. Геокодирование адреса

@router.get("/geo/search", response_model=GeoOut, summary="Координаты по адресу (OpenStreetMap Nominatim)",
            responses={**errs(401, 403, 422), 503: {"description": "Источник недоступен, а в кеше ответа нет"}})
def geo_search(
    q_text: str = Query(..., alias="q", min_length=3, max_length=300, description="Адрес", examples=["ул. Тверская, 7"]),
    city_id: Optional[int] = Query(None, ge=1, description="Город: его название добавляется к запросу"),
    limit: int = Query(1, ge=1, le=5, description="Сколько вариантов вернуть"),
    user: CurrentUser = Depends(guard("O", "geocode", "run")),
):
    """Для формы площадки: «Определить координаты». Условия Nominatim: не чаще одного запроса в секунду (запросы
    выстраиваются в очередь), ответы кешируются на 30 суток, рядом с результатом показывается подпись `attribution`."""
    def tx(conn):
        return q.scalar(conn, "SELECT name FROM city WHERE id = :c", {"c": city_id}) if city_id else None

    city = run_tx(tx, readonly=True)
    query = q_text.strip()
    if city and city.lower() not in query.lower():
        query = "%s, %s" % (query, city)
    found = nominatim.search_meta(query, limit=limit, user_id=user.id)
    return {"query": query, "attribution": nominatim.ATTRIBUTION, **found}
