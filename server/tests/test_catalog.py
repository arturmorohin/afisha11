"""Каталог: главная, мероприятия (фильтры, поиск, сортировка, страницы), карточка, типы билетов, отзывы, погода, площадки, поиск адреса."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.integrations import http
from app.integrations.http import TransportError, TransportResponse
from app.services import catalog
from tests.conftest import API, add_review, auth_header, buy_ticket, db, uniq


def ids(page):
    return [item["id"] for item in page["items"]]


@pytest.fixture()
def shop(client, make_user, make_venue, make_event, make_ticket_type):
    """Организатор, две площадки в разных городах и три мероприятия (два опубликованы, одно черновик)."""
    token = uuid.uuid4().hex[:8]
    org = make_user("organizer")
    v1 = make_venue(city_id=1, latitude=55.7512, longitude=37.6184)
    v2 = make_venue(city_id=2)
    e1 = make_event(org["id"], v1["id"], title="Джазовый вечер " + token, category_id=1, start_in_hours=48, age_limit=12)
    e2 = make_event(org["id"], v2["id"], title="Спектакль " + token, category_id=2, start_in_hours=24 * 10, age_limit=6)
    e3 = make_event(org["id"], v1["id"], title="Черновик " + token, status="draft")
    make_ticket_type(e1, price=500, quantity_total=10)
    make_ticket_type(e1, name="VIP", price=2000, quantity_total=5)
    make_ticket_type(e2, price=100, quantity_total=10, quantity_available=0)
    return {"token": token, "org": org, "v1": v1, "v2": v2, "e1": e1, "e2": e2, "e3": e3}


def get(client, path, headers=None, **params):
    return client.get(API + path, params={k: v for k, v in params.items() if v is not None}, headers=headers or {})


# ---------------------------------------------------------------- список мероприятий

def test_list_shows_only_published(client, shop):
    r = get(client, "/events", organizer_id=shop["org"]["id"])
    assert r.status_code == 200
    page = r.json()
    assert ids(page) == [shop["e1"], shop["e2"]]  # черновик не виден, порядок по дате начала
    assert page["total"] == 2 and page["page"] == 1 and page["pages"] == 1
    card = page["items"][0]
    assert card["price_min"] == "500.00" and card["price_max"] == "2000.00" and card["tickets_available"] == 15
    assert card["category_name"] == "Концерты" and card["city_name"] == "Москва" and card["is_favorite"] is False


def test_list_filters(client, shop):
    org = shop["org"]["id"]
    assert ids(get(client, "/events", organizer_id=org, category_id=2).json()) == [shop["e2"]]
    assert ids(get(client, "/events", organizer_id=org, city_id=1).json()) == [shop["e1"]]
    assert ids(get(client, "/events", organizer_id=org, city_id="1,2").json()) == [shop["e1"], shop["e2"]]
    assert ids(get(client, "/events", organizer_id=org, venue_id=shop["v2"]["id"]).json()) == [shop["e2"]]
    assert ids(get(client, "/events", organizer_id=org, price_min=1000).json()) == [shop["e1"]]
    assert ids(get(client, "/events", organizer_id=org, price_max=150).json()) == [shop["e2"]]
    assert ids(get(client, "/events", organizer_id=org, price_min=600, price_max=1500).json()) == []
    assert ids(get(client, "/events", organizer_id=org, has_tickets="true").json()) == [shop["e1"]]
    assert ids(get(client, "/events", organizer_id=org, age_max=6).json()) == [shop["e2"]]
    assert ids(get(client, "/events", organizer_id=org, age_max=12).json()) == [shop["e1"], shop["e2"]]
    today = datetime.now(timezone.utc).date()
    after = (today + timedelta(days=5)).isoformat()
    before = (today + timedelta(days=3)).isoformat()
    assert ids(get(client, "/events", organizer_id=org, date_from=after).json()) == [shop["e2"]]
    assert ids(get(client, "/events", organizer_id=org, date_to=before).json()) == [shop["e1"]]
    assert ids(get(client, "/events", organizer_id=org, date_from=today.isoformat(), date_to=(today + timedelta(days=30)).isoformat()).json()) \
        == [shop["e1"], shop["e2"]]


def test_list_interest_filter(client, make_user, make_venue, make_event):
    interest = db(lambda c: c.exec_driver_sql("SELECT id FROM interest WHERE category_id = 1 ORDER BY id LIMIT 1").fetchone()[0])
    org, venue = make_user("organizer"), make_venue()
    tagged = make_event(org["id"], venue["id"], category_id=1, interest_ids=[interest])
    make_event(org["id"], venue["id"], category_id=1)
    assert ids(get(client, "/events", organizer_id=org["id"], interest_id=interest).json()) == [tagged]


def test_list_sorting_paging_fields(client, shop):
    org = shop["org"]["id"]
    assert ids(get(client, "/events", organizer_id=org, sort="-start_at").json()) == [shop["e2"], shop["e1"]]
    assert ids(get(client, "/events", organizer_id=org, sort="title").json()) == [shop["e1"], shop["e2"]]
    assert ids(get(client, "/events", organizer_id=org, sort="-price_min").json()) == [shop["e1"], shop["e2"]]
    bad = get(client, "/events", organizer_id=org, sort="password")
    assert bad.status_code == 422 and bad.json()["code"] == "validation_error"
    second = get(client, "/events", organizer_id=org, page_size=1, page=2).json()
    assert ids(second) == [shop["e2"]] and second["pages"] == 2 and second["total"] == 2
    short = get(client, "/events", organizer_id=org, fields="id,title").json()
    assert set(short["items"][0]) == {"id", "title"}
    assert get(client, "/events", page_size=101).status_code == 422
    assert get(client, "/events", page=0).status_code == 422


def test_list_validation(client):
    assert get(client, "/events", price_min=500, price_max=100).status_code == 422
    assert get(client, "/events", date_from="2026-12-01", date_to="2026-11-01").status_code == 422
    assert get(client, "/events", date_from="вчера").status_code == 422
    assert get(client, "/events", category_id="abc").status_code == 422
    assert get(client, "/events", age_max=99).status_code == 422


def test_search_by_title_venue_and_category(client, make_user, make_venue, make_event):
    org = make_user("organizer")
    venue = make_venue(name=uniq("Клуб Зелёный Попугай "))
    e_title = make_event(org["id"], make_venue()["id"], title="Лебединое озеро", category_id=2)
    e_venue = make_event(org["id"], venue["id"], title="Вечер стендапа", category_id=1)
    base = {"organizer_id": org["id"]}
    assert ids(get(client, "/events", q="лебединое", **base).json()) == [e_title]        # по названию
    assert ids(get(client, "/events", q="лебединое озро", **base).json()) == [e_title]  # опечатка: триграммы
    assert ids(get(client, "/events", q=venue["name"], **base).json()) == [e_venue]       # по площадке
    assert ids(get(client, "/events", q="Театр", **base).json()) == [e_title]             # по категории
    assert ids(get(client, "/events", q="Описание мероприятия Вечер", **base).json()) == [e_venue]  # по описанию
    assert get(client, "/events", q="нет-такого-слова-xyz", **base).json()["total"] == 0
    # символы шаблона LIKE не должны расширять поиск
    assert get(client, "/events", q="%", **base).json()["total"] == 0


def test_search_injection_is_harmless(client):
    for text in ("'; DROP TABLE event; --", "\\", "a" * 200):
        assert get(client, "/events", q=text).status_code == 200
    assert get(client, "/events", q="a" * 201).status_code == 422
    assert get(client, "/events").status_code == 200


# ---------------------------------------------------------------- карточка

def test_event_detail_and_etag(client, shop):
    r = get(client, "/events/%d" % shop["e1"])
    assert r.status_code == 200
    body = r.json()
    assert body["title"].startswith("Джазовый вечер") and body["venue"]["latitude"] == 55.7512
    assert body["organizer"]["id"] == shop["org"]["id"] and body["organizer"]["name"]
    assert body["reviews"]["distribution"] == {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0}
    assert body["can_buy"] is True and body["source"] is None and body["interests"] == []
    etag = r.headers["etag"]
    again = get(client, "/events/%d" % shop["e1"], headers={"If-None-Match": etag})
    assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == etag
    other = get(client, "/events/%d" % shop["e1"], headers={"If-None-Match": 'W/"other-version"'})
    assert other.status_code == 200


def test_event_etag_changes_with_data(client, shop):
    first = get(client, "/events/%d" % shop["e1"]).headers["etag"]
    db(lambda c: c.exec_driver_sql("UPDATE event SET description = 'Новое подробное описание мероприятия' WHERE id = %s", (shop["e1"],)))
    assert get(client, "/events/%d" % shop["e1"]).headers["etag"] != first


def test_draft_visibility(client, shop, make_user):
    path = "/events/%d" % shop["e3"]
    assert get(client, path).status_code == 404
    stranger = make_user()
    assert get(client, path, headers=stranger["h"]).status_code == 404
    assert get(client, path, headers=shop["org"]["h"]).status_code == 200
    admin = make_user("admin")
    # администратор без 2FA ограничен её настройкой, но публичные методы доступны и ему как читателю
    assert get(client, path, headers=admin["h"]).status_code in (200, 404)
    assert get(client, "/events/999999999").status_code == 404
    assert get(client, "/events/abc").status_code == 422


def test_deleted_event_is_hidden(client, shop):
    db(lambda c: c.exec_driver_sql("UPDATE event SET deleted_at = now() WHERE id = %s", (shop["e2"],)))
    assert get(client, "/events/%d" % shop["e2"]).status_code == 404
    assert shop["e2"] not in ids(get(client, "/events", organizer_id=shop["org"]["id"]).json())


def test_views_are_counted_in_memory_and_flushed(client, shop):
    catalog.views.drain()
    for _ in range(3):
        get(client, "/events/%d" % shop["e1"])
    get(client, "/events/%d" % shop["e1"], headers=shop["org"]["h"])  # просмотр организатора не считается
    counts = catalog.views.drain()
    assert counts.get(shop["e1"]) == 3
    catalog.views.restore(counts)
    done = db(lambda c: catalog.flush_views(c))
    assert done >= 1
    assert db(lambda c: c.exec_driver_sql("SELECT views_count FROM event WHERE id = %s", (shop["e1"],)).fetchone()[0]) == 3


def test_detail_shows_external_source(client, make_venue, make_ticket_type):
    source = db(lambda c: c.exec_driver_sql("SELECT id FROM api_source WHERE code = 'kudago'").fetchone()[0])
    ext = uniq("ext")
    venue = make_venue()
    event_id = db(lambda c: c.exec_driver_sql("""
        INSERT INTO event (venue_id, category_id, api_source_id, external_id, source_url, title, start_at, end_at, status, published_at)
        VALUES (%s, 1, %s, %s, 'https://kudago.com/msk/event/test/', 'Событие KudaGo', now() + interval '3 days',
                now() + interval '3 days 2 hours', 'published', now()) RETURNING id""", (venue["id"], source, ext)).fetchone()[0])
    body = get(client, "/events/%d" % event_id).json()
    assert body["organizer"] is None and body["can_buy"] is False
    assert body["source"]["code"] == "kudago" and body["source"]["url"].startswith("https://kudago.com")
    assert get(client, "/events/%d/ticket-types" % event_id).json()["items"] == []


# ---------------------------------------------------------------- типы билетов и отзывы

def test_ticket_types_states(client, shop, make_ticket_type, make_event):
    event = make_event(shop["org"]["id"], shop["v1"]["id"], title="Билеты " + shop["token"])
    on_sale = make_ticket_type(event, name="Обычный", price=300)
    make_ticket_type(event, name="Ранний", price=200, sales_start_hours=5)
    make_ticket_type(event, name="Закрытый", price=250, sales_end_hours=-1, sales_start_hours=-48)
    make_ticket_type(event, name="Распродан", price=400, quantity_total=5, quantity_available=0)
    make_ticket_type(event, name="Скрытый", price=100, is_active=False)
    r = get(client, "/events/%d/ticket-types" % event)
    assert r.status_code == 200
    body = r.json()
    states = {t["name"]: t["sale_status"] for t in body["items"]}
    assert states == {"Обычный": "on_sale", "Ранний": "not_started", "Закрытый": "ended", "Распродан": "sold_out"}
    assert [t["price"] for t in body["items"]] == ["200.00", "250.00", "300.00", "400.00"]  # по возрастанию цены, строками
    assert body["max_tickets_per_order"] == 10 and body["order_reservation_minutes"] == 15
    assert next(t for t in body["items"] if t["id"] == on_sale)["max_per_order"] == 6
    assert get(client, "/events/%d/ticket-types" % shop["e3"]).status_code == 404  # черновик
    assert get(client, "/events/999999999/ticket-types").status_code == 404


def test_reviews_list_and_rating(client, shop, make_user, make_event, make_ticket_type):
    a, b, c = make_user(), make_user(), make_user()
    db(lambda cn: cn.exec_driver_sql("UPDATE user_account SET full_name = 'Иван Петров' WHERE id = %s", (a["id"],)))
    # отзыв возможен только покупателю и только после начала мероприятия: берём уже начавшееся
    started = make_event(shop["org"]["id"], shop["v1"]["id"], title="Начатое " + shop["token"], start_in_hours=-1, duration_hours=5)
    ticket_type = make_ticket_type(started)
    for user in (a, b, c):
        buy_ticket(user["id"], ticket_type)
    add_review(a["id"], started, rating=5)
    add_review(b["id"], started, rating=3, content="Нормально, но звук был слишком тихим.")
    add_review(c["id"], started, rating=1, status="pending", content="Ожидает проверки модератором, не видно.")
    shop["e1"] = started
    r = get(client, "/events/%d/reviews" % shop["e1"], headers=a["h"])
    assert r.status_code == 200
    page = r.json()
    assert page["total"] == 2                                   # на проверке — не показывается
    mine = [i for i in page["items"] if i["is_mine"]]
    assert len(mine) == 1 and mine[0]["author"] == "Иван П." and mine[0]["rating"] == 5
    assert all("user_id" not in i and "full_name" not in i for i in page["items"])
    guest = get(client, "/events/%d/reviews" % shop["e1"]).json()
    assert not any(i["is_mine"] for i in guest["items"])
    low_first = get(client, "/events/%d/reviews" % shop["e1"], sort="rating").json()
    assert [i["rating"] for i in low_first["items"]] == [3, 5]
    card = get(client, "/events/%d" % shop["e1"]).json()
    assert card["reviews"]["rating_count"] == 2 and card["reviews"]["rating_avg"] == 4.0
    assert card["reviews"]["distribution"]["5"] == 1 and card["reviews"]["distribution"]["3"] == 1
    assert get(client, "/events/%d/reviews" % shop["e3"]).status_code == 404  # черновик


# ---------------------------------------------------------------- погода

def forecast_body(first_day, days=16):
    times = [(first_day + timedelta(days=i)).isoformat() for i in range(days)]
    return {"daily": {"time": times, "weather_code": [61] * days, "temperature_2m_max": [4.5] * days,
                      "temperature_2m_min": [-0.5] * days, "precipitation_probability_max": [70] * days}}


@pytest.fixture()
def weather_net(client):
    http.reset()
    state = {"calls": []}

    def install(transport):
        def wrapped(url, params, headers, timeout):
            state["calls"].append(dict(params))
            return transport(url, params, headers, timeout)
        http.configure(transport=wrapped, sleep=lambda s: None)
        return state
    yield install
    http.reset()


def test_weather_for_event(client, make_user, make_venue, make_event, weather_net):
    state = weather_net(lambda *a: TransportResponse(200, json.dumps(forecast_body(datetime.now(timezone.utc).date() - timedelta(days=1))).encode()))
    org = make_user("organizer")
    venue = make_venue(latitude=40 + (uuid.uuid4().int % 5000) / 1000.0, longitude=30.5)
    soon = make_event(org["id"], venue["id"], start_in_hours=24 * 3)
    r = get(client, "/events/%d/weather" % soon)
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True and body["temperature_max"] == 4.5 and body["description"] == "Слабый дождь"
    assert body["precipitation_probability"] == 70 and body["source"] == "Open-Meteo" and body["event_id"] == soon
    far = make_event(org["id"], venue["id"], start_in_hours=24 * 40)
    far_body = get(client, "/events/%d/weather" % far).json()
    assert far_body["available"] is False and far_body["reason"] == "beyond_horizon"
    assert len(state["calls"]) == 1  # дальнюю дату не запрашивали


def test_weather_without_venue_coordinates_uses_city(client, make_user, make_venue, make_event, weather_net):
    state = weather_net(lambda *a: TransportResponse(200, json.dumps(forecast_body(datetime.now(timezone.utc).date() - timedelta(days=1))).encode()))
    # координаты города постоянны, поэтому запись кеша прошлых запусков удаляется, иначе запрос не дойдёт до транспорта
    db(lambda c: c.exec_driver_sql("DELETE FROM api_cache WHERE api_source_id = (SELECT id FROM api_source WHERE code = 'open_meteo')"))
    org = make_user("organizer")
    event = make_event(org["id"], make_venue(city_id=4)["id"], start_in_hours=24 * 2)
    body = get(client, "/events/%d/weather" % event).json()
    assert body["available"] is True
    assert state["calls"][0]["timezone"] == "Asia/Yekaterinburg"  # часовой пояс города площадки


def test_weather_source_down_is_not_an_error(client, make_user, make_venue, make_event, weather_net):
    def down(*a):
        raise TransportError("нет соединения")
    weather_net(down)
    org = make_user("organizer")
    venue = make_venue(latitude=41 + (uuid.uuid4().int % 5000) / 1000.0, longitude=31.5)
    event = make_event(org["id"], venue["id"], start_in_hours=24 * 2)
    r = get(client, "/events/%d/weather" % event)
    assert r.status_code == 200
    assert r.json()["available"] is False and r.json()["reason"] == "source_unavailable"
    assert get(client, "/events/999999999/weather").status_code == 404


# ---------------------------------------------------------------- площадки

def test_venues_list_card_and_events(client, shop, make_user, make_event, make_ticket_type):
    marker = "Zq" + uuid.uuid4().hex[:14]  # название без общих триграмм с чужими: нечёткий поиск не находит площадки прошлых запусков
    db(lambda c: c.exec_driver_sql("UPDATE venue SET name = %s WHERE id = %s", (marker, shop["v1"]["id"])))
    page = get(client, "/venues", q=marker).json()
    assert ids(page) == [shop["v1"]["id"]]
    venue = page["items"][0]
    assert venue["city_name"] == "Москва" and venue["events_count"] == 1 and venue["rating_avg"] is None
    started = make_event(shop["org"]["id"], shop["v1"]["id"], title="Начатое " + shop["token"], start_in_hours=-1, duration_hours=5)
    reviewer = make_user()
    buy_ticket(reviewer["id"], make_ticket_type(started))
    add_review(reviewer["id"], started, rating=4)
    rated = get(client, "/venues", q=marker, min_rating=4).json()
    assert ids(rated) == [shop["v1"]["id"]] and rated["items"][0]["rating_avg"] == 4.0
    assert get(client, "/venues", q=marker, min_rating=5).json()["total"] == 0
    assert get(client, "/venues", q=marker, city_id=2).json()["total"] == 0
    assert get(client, "/venues", sort="bogus").status_code == 422
    card = get(client, "/venues/%d" % shop["v1"]["id"])
    assert card.status_code == 200 and card.json()["latitude"] == 55.7512
    events = get(client, "/venues/%d/events" % shop["v1"]["id"]).json()
    assert ids(events) == [started, shop["e1"]]  # по дате начала; черновик не показывается
    assert get(client, "/venues/999999999").status_code == 404
    assert get(client, "/venues/999999999/events").status_code == 404


# ---------------------------------------------------------------- поиск адреса

def test_geo_search_permissions_and_result(client, make_user, weather_net):
    state = weather_net(lambda *a: TransportResponse(200, json.dumps([{
        "lat": "55.7653", "lon": "37.6057", "display_name": "Тверская улица, 7, Москва", "type": "house", "importance": 0.5,
        "osm_type": "way", "osm_id": 42}]).encode()))
    assert get(client, "/geo/search", q="Тверская 7").status_code == 401
    user = make_user()
    assert get(client, "/geo/search", q="Тверская 7", headers=user["h"]).status_code == 403
    org = make_user("organizer")
    address = "ул. Тверская, %d" % (uuid.uuid4().int % 100000)
    r = get(client, "/geo/search", q=address, city_id=1, headers=org["h"])
    assert r.status_code == 200
    body = r.json()
    assert body["items"][0]["latitude"] == 55.7653 and body["attribution"] == "© OpenStreetMap contributors"
    assert body["query"].endswith(", Москва") and body["from_cache"] is False
    assert state["calls"][0]["q"].endswith(", москва")
    again = get(client, "/geo/search", q=address, city_id=1, headers=org["h"]).json()
    assert again["from_cache"] is True and len(state["calls"]) == 1
    assert get(client, "/geo/search", q="ab", headers=org["h"]).status_code == 422
    assert get(client, "/geo/search", q=address, limit=9, headers=org["h"]).status_code == 422


def test_geo_search_source_down_gives_503(client, make_user, weather_net):
    def down(*a):
        raise TransportError("нет соединения")
    weather_net(down)
    org = make_user("organizer")
    r = get(client, "/geo/search", q="Неизвестный проезд %s" % uuid.uuid4().hex[:6], headers=org["h"])
    assert r.status_code == 503 and r.json()["code"] == "external_unavailable"
    assert r.headers["content-type"].startswith("application/problem+json")


# ---------------------------------------------------------------- главная

def test_home_for_guest_and_user(client, shop, make_user):
    # город 5 используют только эти мероприятия: главная собирается по городу; следы прошлых запусков убираются
    db(lambda c: c.exec_driver_sql("""UPDATE event SET deleted_at = now() WHERE deleted_at IS NULL
                                         AND venue_id IN (SELECT id FROM venue WHERE city_id = 5)"""))
    org = shop["org"]
    venue = db(lambda c: c.exec_driver_sql(
        "INSERT INTO venue (city_id, name, address) VALUES (5, %s, 'ул. Главная, 1') RETURNING id", (uniq("Площадка-НСК "),)).fetchone()[0])
    local = db(lambda c: c.exec_driver_sql("""
        INSERT INTO event (organizer_id, venue_id, category_id, title, description, start_at, end_at, status, published_at, views_count)
        VALUES (%s, %s, 1, %s, 'Подробное описание главного мероприятия', now() + interval '2 days', now() + interval '2 days 3 hours', 'published', now(), 50) RETURNING id
    """, (org["id"], venue, "Главное событие " + shop["token"])).fetchone()[0])
    r = get(client, "/home", city_id=5)
    assert r.status_code == 200
    body = r.json()
    assert body["city_id"] == 5 and local in ids({"items": body["upcoming"]}) and local in ids({"items": body["popular"]})
    assert body["recommendations"] == [] and body["recommendations_available"] is False and body["recommendations_hint"]
    tiles = {c["id"]: c["events_count"] for c in body["categories"]}
    assert tiles[1] >= 1 and len(body["categories"]) == db(lambda c: c.exec_driver_sql("SELECT count(*) FROM category").fetchone()[0])   # показаны все категории справочника
    assert body["collections"] and body["collections"][0]["items"]
    assert any(v["id"] == venue and v["events_count"] == 1 for v in body["popular_venues"])
    assert get(client, "/home", city_id=0).status_code == 422

    user = make_user()
    # подписка на организатора даёт мероприятию заметный балл, поэтому оно попадает в первые рекомендации
    # независимо от того, сколько других мероприятий накопилось в тестовой БД
    db(lambda c: c.exec_driver_sql("INSERT INTO subscription (user_id, organizer_id) VALUES (%s, %s)", (user["id"], org["id"])))
    mine = get(client, "/home", city_id=5, headers=user["h"]).json()
    assert mine["recommendations_available"] is True and mine["recommendations_hint"] is None
    assert local in [e["id"] for e in mine["recommendations"]]
    first = mine["recommendations"][0]
    assert first["reason_text"] and first["recommendation_id"] and first["score"] is not None

    unfiltered = get(client, "/home").json()
    assert unfiltered["city_id"] is None and unfiltered["upcoming"]


def test_home_requires_no_token_but_rejects_bad_token_as_guest(client):
    # неверный токен на публичном методе трактуется как гость, а не как ошибка
    r = client.get(API + "/home", headers=auth_header("not-a-token"))
    assert r.status_code == 200 and r.json()["recommendations_available"] is False
