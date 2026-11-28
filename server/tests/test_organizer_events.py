"""Организатор — мероприятия (методы 64–67): создание черновика, проверки полей, список, карточка для правки, версия If-Match,
доступ только к своим мероприятиям."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from tests.conftest import API, add_review, buy_ticket, call, db, notifications_of, scalar
from tests.helpers import at, buy, errors_of, event_body, event_row, place, ticket_body


@pytest.fixture()
def org(make_user):
    return make_user("organizer")


@pytest.fixture()
def other(make_user):
    return make_user("organizer")


@pytest.fixture()
def admin(make_user):
    return make_user("admin")


@pytest.fixture()
def venue(make_venue):
    return make_venue(capacity=100)


def create(client, user, venue, **over):
    r = call(client, "POST", "/organizer/events", user, json=event_body(venue["id"], **over))
    assert r.status_code == 201, r.text
    return r.json()


def make_published(client, user, venue, make_ticket_type, **types):
    """Опубликованное мероприятие с типами билетов (name=(цена, количество)); возвращает (мероприятие, {имя: id типа})."""
    event = create(client, user, venue)
    ids = {}
    for name, (price, total) in (types or {"Стандарт": (1000, 10)}).items():
        ids[name] = make_ticket_type(event["id"], name, price=price, quantity_total=total)
    r = call(client, "POST", "/organizer/events/%d/publish" % event["id"], user)
    assert r.status_code == 200, r.text
    return r.json(), ids


# ---------------------------------------------------------------- доступ

ORGANIZER_METHODS = [
    ("GET", "/organizer/events"), ("POST", "/organizer/events"), ("GET", "/organizer/events/trash"), ("GET", "/organizer/events/1"),
    ("PATCH", "/organizer/events/1"), ("DELETE", "/organizer/events/1"), ("POST", "/organizer/events/1/publish"),
    ("POST", "/organizer/events/1/unpublish"), ("POST", "/organizer/events/1/cancel"), ("POST", "/organizer/events/1/restore"),
    ("DELETE", "/organizer/events/1/purge"), ("POST", "/organizer/events/1/ticket-types"), ("PATCH", "/organizer/ticket-types/1"),
    ("DELETE", "/organizer/ticket-types/1"), ("GET", "/organizer/events/1/sales"), ("GET", "/organizer/events/1/orders"),
]


@pytest.mark.parametrize("method,path", ORGANIZER_METHODS)
def test_organizer_methods_require_login(client, method, path):
    r = client.request(method, API + path)
    assert r.status_code == 401, r.text


@pytest.mark.parametrize("method,path", ORGANIZER_METHODS)
def test_organizer_methods_forbidden_for_buyer_and_moderator(client, make_user, method, path):
    for role in ("user", "moderator"):
        r = call(client, method, path, make_user(role), json={})
        assert r.status_code == 403, (role, r.text)


# ---------------------------------------------------------------- создание (65)

def test_create_draft_with_ticket_types_and_interests(client, org, venue):
    body = event_body(venue["id"], interest_ids=[1, 2, 2], ticket_types=[
        ticket_body(name="Стандарт", quantity_total=60), ticket_body(name="VIP", price="3000", quantity_total=20, max_per_order=2)])
    r = call(client, "POST", "/organizer/events", org, json=body)
    assert r.status_code == 201, r.text
    event = r.json()
    assert r.headers["location"] == "/api/v1/organizer/events/%d" % event["id"]
    assert r.headers["etag"] == event["etag"] and event["etag"]
    assert event["status"] == "draft" and event["organizer_id"] == org["id"] and event["published_at"] is None
    assert event["title"] == body["title"] and event["age_limit"] == 12 and event["category_id"] == 1
    assert event["interest_ids"] == [1, 2] and sorted(i["id"] for i in event["interests"]) == [1, 2]
    assert [(t["name"], t["price"], t["quantity_total"], t["quantity_available"], t["sold"], t["reserved"]) for t in event["ticket_types"]] == [
        ("Стандарт", "1500.00", 60, 60, 0, 0), ("VIP", "3000.00", 20, 20, 0, 0)]
    assert event["ticket_types"][1]["max_per_order"] == 2 and event["ticket_types"][0]["can_delete"] is True
    assert event["tickets_total"] == 80 and event["tickets_available"] == 80 and event["tickets_sold"] == 0 and event["revenue"] == "0.00"
    assert event["venue"] == {"id": venue["id"], "name": venue["name"], "address": venue["address"], "city_id": 1, "city_name": "Москва",
                              "capacity": 100, "is_ready": True}
    assert event["actions"] == {"can_edit": True, "can_publish": True, "can_unpublish": False, "can_cancel": True, "can_delete": True,
                                "can_restore": False, "can_purge": False}
    assert event["publish_blockers"] == [] and event["is_external"] is False and event["deleted_at"] is None


def test_create_without_optional_parts_and_with_free_ticket(client, org, venue):
    event = create(client, org, venue, age_limit=0, image_url="  https://example.com/poster.jpg ",
                   ticket_types=[ticket_body(name="Бесплатный", price=0)])
    assert event["image_url"] == "https://example.com/poster.jpg" and event["interest_ids"] == []
    assert event["ticket_types"][0]["price"] == "0.00"
    bare = call(client, "POST", "/organizer/events", org, json={k: v for k, v in event_body(venue["id"]).items() if k != "age_limit"}).json()
    assert bare["age_limit"] == 0 and bare["ticket_types"] == [] and bare["image_url"] is None


def test_field_rules_report_all_errors_at_once(client, org, venue):
    bad = event_body(venue["id"], title="Да", description="коротко", age_limit=7, image_url="ftp://example.com/x.png",
                     ticket_types=[{"name": "а", "price": "-5", "quantity_total": 0, "max_per_order": 21}, {"name": "Нормальный", "price": "10.555", "quantity_total": 5}])
    errors = errors_of(call(client, "POST", "/organizer/events", org, json=bad))
    assert errors["title"] == "Название — от 5 до 120 символов"
    assert errors["description"] == "Опишите мероприятие подробнее (от 20 символов)"
    assert errors["age_limit"] == "Возрастное ограничение: 0, 6, 12, 16 или 18"
    assert errors["image_url"].startswith("Ссылка на изображение")
    assert errors["ticket_types.0.name"] == "Название типа билета — от 2 до 100 символов"
    assert {"ticket_types.0.price", "ticket_types.0.quantity_total", "ticket_types.0.max_per_order", "ticket_types.1.price"} <= set(errors)
    assert "знаков после запятой" in errors["ticket_types.1.price"]


@pytest.mark.parametrize("field,value", [("title", None), ("title", 5), ("description", None), ("category_id", 0), ("venue_id", "abc"),
                                         ("start_at", "вчера"), ("end_at", None), ("age_limit", None), ("age_limit", True), ("interest_ids", "1")])
def test_each_field_is_checked(client, org, venue, field, value):
    r = call(client, "POST", "/organizer/events", org, json=event_body(venue["id"], **{field: value}))
    assert r.status_code == 422 and field in errors_of(r)


def test_title_and_description_are_trimmed_and_limits_are_exact(client, org, venue):
    ok = create(client, org, venue, title="  " + "я" * 120 + "  ", description="д" * 20)
    assert ok["title"] == "я" * 120
    assert "title" in errors_of(call(client, "POST", "/organizer/events", org, json=event_body(venue["id"], title="я" * 121)))
    assert "title" in errors_of(call(client, "POST", "/organizer/events", org, json=event_body(venue["id"], title="  абв  ")))
    assert "description" in errors_of(call(client, "POST", "/organizer/events", org, json=event_body(venue["id"], description="д" * 19)))
    assert "description" in errors_of(call(client, "POST", "/organizer/events", org, json=event_body(venue["id"], description="д" * 5001)))
    five = create(client, org, venue, title="абвгд")
    assert five["title"] == "абвгд"


def test_dates_duration_and_capacity_rules_are_checked_together(client, org, venue):
    start = datetime.now(timezone.utc) + timedelta(days=10)
    # три нарушения в одном запросе: начало в прошлом, окончание раньше начала, билетов больше вместимости
    bad = event_body(venue["id"], start_at=at(-1), end_at=at(-2), ticket_types=[ticket_body(quantity_total=60), ticket_body(quantity_total=50)])
    errors = errors_of(call(client, "POST", "/organizer/events", org, json=bad))
    assert errors["start_at"] == "Начало должно быть в будущем"
    assert errors["end_at"] == "Окончание должно быть позже начала"
    assert errors["ticket_types"] == "Билетов в продаже (110) больше вместимости площадки (100)"

    equal = event_body(venue["id"], start_at=at(base=start), end_at=at(base=start))
    assert errors_of(call(client, "POST", "/organizer/events", org, json=equal))["end_at"] == "Окончание должно быть позже начала"

    too_long = event_body(venue["id"], start_at=at(base=start), end_at=at(days=14, hours=1, base=start))
    assert errors_of(call(client, "POST", "/organizer/events", org, json=too_long))["end_at"] == "Мероприятие не может длиться дольше 14 дней"
    exactly = event_body(venue["id"], start_at=at(base=start), end_at=at(days=14, base=start))
    assert call(client, "POST", "/organizer/events", org, json=exactly).status_code == 201

    # отключённый тип в продаже не участвует: 60 активных + 50 отключённых помещаются в 100
    fits = event_body(venue["id"], ticket_types=[ticket_body(quantity_total=60), ticket_body(quantity_total=50, is_active=False)])
    assert call(client, "POST", "/organizer/events", org, json=fits).status_code == 201
    # вместимость ровно 100 допустима
    assert call(client, "POST", "/organizer/events", org, json=event_body(venue["id"], ticket_types=[ticket_body(quantity_total=100)])).status_code == 201


def test_unknown_references_and_duplicate_type_names(client, org, venue):
    bad = event_body(venue["id"], category_id=99999, interest_ids=[1, 987654], ticket_types=[
        ticket_body(name="Партер"), ticket_body(name="партер"), ticket_body(name="Ложа", sales_start_at=at(1), sales_end_at=at(0))])
    errors = errors_of(call(client, "POST", "/organizer/events", org, json=bad))
    assert errors["category_id"] == "Категория не найдена"
    assert errors["interest_ids"] == "Интерес с номером 987654 не найден"
    assert errors["ticket_types.1.name"] == "Тип билета с таким названием уже есть"
    assert errors["ticket_types.2.sales_end_at"] == "Окончание продаж должно быть позже начала"
    ghost = call(client, "POST", "/organizer/events", org, json=event_body(987654321))
    assert errors_of(ghost)["venue_id"] == "Площадка не найдена"


def test_deleted_venue_cannot_be_chosen(client, org, venue, make_venue):
    gone = make_venue()
    db(lambda c: c.exec_driver_sql("UPDATE venue SET deleted_at = now() WHERE id = %s", (gone["id"],)))
    assert errors_of(call(client, "POST", "/organizer/events", org, json=event_body(gone["id"])))["venue_id"] == "Площадка не найдена"


def test_naive_time_means_local_time_of_the_venue_city(client, org, make_venue):
    ekb = make_venue(city_id=4, capacity=50)   # Екатеринбург, UTC+5
    year = datetime.now().year + 2
    event = create(client, org, ekb, start_at="%d-06-01T19:00:00" % year, end_at="%d-06-01T22:00:00" % year)
    start = datetime.fromisoformat(event["start_at"])
    assert start == datetime(year, 6, 1, 19, 0, tzinfo=ZoneInfo("Asia/Yekaterinburg"))
    assert datetime.fromisoformat(event["end_at"]) - start == timedelta(hours=3)
    explicit = create(client, org, ekb, start_at="%d-06-01T19:00:00+03:00" % year, end_at="%d-06-01T22:00:00+03:00" % year)
    assert datetime.fromisoformat(explicit["start_at"]) == datetime(year, 6, 1, 19, 0, tzinfo=timezone(timedelta(hours=3)))


def test_organizer_and_admin_can_create_but_roles_are_respected(client, org, admin, venue):
    assert create(client, admin, venue)["organizer_id"] == admin["id"]
    assert create(client, org, venue)["organizer_id"] == org["id"]


def test_create_is_idempotent_with_key(client, org, venue):
    key = "evt-" + uuid.uuid4().hex
    body = event_body(venue["id"])
    first = call(client, "POST", "/organizer/events", org, json=body, headers={**org["h"], "Idempotency-Key": key})
    again = call(client, "POST", "/organizer/events", org, json=body, headers={**org["h"], "Idempotency-Key": key})
    assert first.status_code == again.status_code == 201
    assert again.headers["idempotent-replayed"] == "true" and again.json()["id"] == first.json()["id"]
    assert scalar("SELECT count(*) FROM event WHERE organizer_id = %s", org["id"]) == 1
    changed = call(client, "POST", "/organizer/events", org, json=event_body(venue["id"]), headers={**org["h"], "Idempotency-Key": key})
    assert changed.status_code == 422 and changed.json()["code"] == "idempotency_key_reused"
    assert call(client, "POST", "/organizer/events", org, json=body, headers={**org["h"], "Idempotency-Key": "x"}).status_code == 400


def test_parallel_double_click_creates_one_draft(client, org, venue):
    key = "evt-" + uuid.uuid4().hex
    body = event_body(venue["id"])
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: call(client, "POST", "/organizer/events", org, json=body, headers={**org["h"], "Idempotency-Key": key}), range(4)))
    assert {r.status_code for r in results} <= {201, 409}
    assert sum(r.status_code == 201 for r in results) >= 1
    assert scalar("SELECT count(*) FROM event WHERE organizer_id = %s", org["id"]) == 1


# ---------------------------------------------------------------- список (64)

def test_list_shows_only_own_events_newest_first(client, org, other, venue, make_event):
    mine = [make_event(org["id"], venue["id"], status=s) for s in ("draft", "published", "cancelled")]
    foreign = make_event(other["id"], venue["id"])
    page = call(client, "GET", "/organizer/events", org).json()
    assert [e["id"] for e in page["items"]] == sorted(mine, reverse=True) and page["total"] == 3
    assert foreign not in [e["id"] for e in page["items"]]
    row = next(e for e in page["items"] if e["id"] == mine[0])
    assert row["status"] == "draft" and row["category_name"] == "Концерты" and row["venue_name"] == venue["name"] and row["city_name"] == "Москва"
    assert row["tickets_total"] == 0 and row["revenue"] == "0.00" and row["is_external"] is False and "deleted_at" not in row


def test_list_filters_search_period_and_sorting(client, org, venue, make_event):
    tag = uuid.uuid4().hex[:8]
    a = make_event(org["id"], venue["id"], title="Альфа " + tag, status="draft", start_in_hours=24 * 5)
    b = make_event(org["id"], venue["id"], title="Бета " + tag, status="published", start_in_hours=24 * 20)
    c = make_event(org["id"], venue["id"], title="Гамма " + tag, status="cancelled", start_in_hours=24 * 40)
    ids = lambda r: [e["id"] for e in r.json()["items"]]
    assert ids(call(client, "GET", "/organizer/events", org, params={"status": "draft"})) == [a]
    assert sorted(ids(call(client, "GET", "/organizer/events", org, params={"status": "draft,published"}))) == sorted([a, b])
    assert call(client, "GET", "/organizer/events", org, params={"status": "deleted"}).status_code == 422
    assert sorted(ids(call(client, "GET", "/organizer/events", org, params={"q": tag.upper()}))) == sorted([a, b, c])   # без учёта регистра
    assert ids(call(client, "GET", "/organizer/events", org, params={"q": "бета " + tag})) == [b]
    assert ids(call(client, "GET", "/organizer/events", org, params={"q": venue["name"], "status": "cancelled"})) == [c]
    assert ids(call(client, "GET", "/organizer/events", org, params={"q": str(c)})) == [c]                                  # поиск по номеру
    assert call(client, "GET", "/organizer/events", org, params={"q": "100%" + tag}).json()["total"] == 0                  # % не подстановка
    in_days = lambda d: (datetime.now(timezone.utc) + timedelta(days=d)).date().isoformat()
    assert ids(call(client, "GET", "/organizer/events", org, params={"date_from": in_days(10), "date_to": in_days(30)})) == [b]
    assert sorted(ids(call(client, "GET", "/organizer/events", org, params={"date_to": in_days(41)}))) == sorted([a, b, c])
    assert call(client, "GET", "/organizer/events", org, params={"date_from": "не дата"}).status_code == 422
    assert ids(call(client, "GET", "/organizer/events", org, params={"sort": "start_at"})) == [a, b, c]
    assert ids(call(client, "GET", "/organizer/events", org, params={"sort": "-start_at"})) == [c, b, a]
    assert ids(call(client, "GET", "/organizer/events", org, params={"sort": "-title"})) == [c, b, a]
    assert ids(call(client, "GET", "/organizer/events", org, params={"sort": "status"}))[0] in (a, b, c)
    assert call(client, "GET", "/organizer/events", org, params={"sort": "password"}).status_code == 422
    first = call(client, "GET", "/organizer/events", org, params={"page_size": 2}).json()
    assert len(first["items"]) == 2 and first["total"] == 3 and first["pages"] == 2


def test_list_hides_trashed_and_counts_sales(client, org, venue, make_user, make_event, make_ticket_type):
    event, types = make_published(client, org, venue, make_ticket_type, Стандарт=(1000, 10), VIP=(2000, 5))
    buyer, waiting = make_user(), make_user()
    buy(client, buyer, (types["Стандарт"], 2), (types["VIP"], 1))
    assert place(client, waiting, (types["Стандарт"], 3)).status_code == 201
    row = call(client, "GET", "/organizer/events", org).json()["items"][0]
    assert (row["tickets_sold"], row["tickets_reserved"], row["tickets_total"], row["tickets_available"]) == (3, 3, 15, 9)
    assert (row["orders_paid"], row["active_orders"], row["revenue"], row["ticket_types_count"]) == (1, 2, "4000.00", 2)
    assert row["actions"] == {"can_edit": True, "can_publish": False, "can_unpublish": False, "can_cancel": True, "can_delete": False,
                              "can_restore": False, "can_purge": False}
    trashed = make_event(org["id"], venue["id"], status="draft")
    assert call(client, "DELETE", "/organizer/events/%d" % trashed, org).status_code == 200
    assert trashed not in [e["id"] for e in call(client, "GET", "/organizer/events", org).json()["items"]]


def test_list_for_admin_and_organizer_filter(client, org, other, admin, venue, make_event):
    tag = uuid.uuid4().hex[:8]
    a = make_event(org["id"], venue["id"], title="Первое " + tag)
    b = make_event(other["id"], venue["id"], title="Второе " + tag)
    both = call(client, "GET", "/organizer/events", admin, params={"q": tag}).json()
    assert sorted(e["id"] for e in both["items"]) == sorted([a, b])
    assert {e["id"]: e["organizer_id"] for e in both["items"]} == {a: org["id"], b: other["id"]}
    only = call(client, "GET", "/organizer/events", admin, params={"q": tag, "organizer_id": other["id"]}).json()
    assert [e["id"] for e in only["items"]] == [b] and only["items"][0]["organizer_name"]
    mine = call(client, "GET", "/organizer/events", org, params={"organizer_id": org["id"]})
    assert mine.status_code == 200 and [e["id"] for e in mine.json()["items"]] == [a]
    foreign = call(client, "GET", "/organizer/events", org, params={"organizer_id": other["id"]})
    assert foreign.status_code == 403


# ---------------------------------------------------------------- карточка для правки (66)

def test_editor_view_has_etag_and_supports_if_none_match(client, org, venue):
    event = create(client, org, venue, interest_ids=[3])
    r = call(client, "GET", "/organizer/events/%d" % event["id"], org)
    assert r.status_code == 200 and r.headers["etag"] == event["etag"] == r.json()["etag"]
    assert r.json()["interests"][0]["id"] == 3 and r.json()["interests"][0]["name"]
    cached = call(client, "GET", "/organizer/events/%d" % event["id"], org, headers={**org["h"], "If-None-Match": r.headers["etag"]})
    assert cached.status_code == 304 and cached.content == b""
    call(client, "PATCH", "/organizer/events/%d" % event["id"], org, json={"title": "Другое название"})
    fresh = call(client, "GET", "/organizer/events/%d" % event["id"], org, headers={**org["h"], "If-None-Match": r.headers["etag"]})
    assert fresh.status_code == 200 and fresh.json()["title"] == "Другое название" and fresh.headers["etag"] != r.headers["etag"]


def test_editor_view_lists_publish_blockers(client, org, make_venue, make_event, make_ticket_type):
    closed = make_venue(capacity=20, is_ready=False)
    stale = make_event(org["id"], closed["id"], status="draft", start_in_hours=-5)
    make_ticket_type(stale, quantity_total=30)
    blockers = {b["field"]: b["message"] for b in call(client, "GET", "/organizer/events/%d" % stale, org).json()["publish_blockers"]}
    assert blockers == {"start_at": "Начало должно быть в будущем", "ticket_types": "Билетов в продаже (30) больше вместимости площадки (20)",
                        "venue_id": "Площадка не готова к проведению мероприятий"}
    clean = call(client, "GET", "/organizer/events/%d" % create(client, org, closed, ticket_types=[ticket_body(quantity_total=5)])["id"], org).json()
    assert [b["field"] for b in clean["publish_blockers"]] == ["venue_id"]


def test_foreign_event_is_not_found_for_every_method(client, org, other, venue, make_ticket_type):
    event = create(client, org, venue, ticket_types=[ticket_body(name="Партер")])
    eid, tid = event["id"], event["ticket_types"][0]["id"]
    requests = [("GET", "/organizer/events/%d" % eid, None), ("PATCH", "/organizer/events/%d" % eid, {"title": "Чужое название"}),
                ("DELETE", "/organizer/events/%d" % eid, None), ("POST", "/organizer/events/%d/publish" % eid, None),
                ("POST", "/organizer/events/%d/unpublish" % eid, None), ("POST", "/organizer/events/%d/cancel" % eid, None),
                ("POST", "/organizer/events/%d/restore" % eid, None), ("POST", "/organizer/events/%d/ticket-types" % eid, ticket_body()),
                ("GET", "/organizer/events/%d/sales" % eid, None), ("GET", "/organizer/events/%d/orders" % eid, None),
                ("PATCH", "/organizer/ticket-types/%d" % tid, {"price": "1.00"}), ("DELETE", "/organizer/ticket-types/%d" % tid, None)]
    for method, path, body in requests:
        r = call(client, method, path, other, json=body)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
        assert r.json()["code"] == "not_found"
    # ответ о чужом и несуществующем мероприятии не различается
    ghost = call(client, "GET", "/organizer/events/987654321", other)
    mine = call(client, "GET", "/organizer/events/%d" % eid, other)
    assert ghost.status_code == mine.status_code == 404 and ghost.json()["detail"] == mine.json()["detail"]
    # ничего не изменилось
    after = call(client, "GET", "/organizer/events/%d" % eid, org).json()
    assert after["title"] == event["title"] and after["status"] == "draft" and len(after["ticket_types"]) == 1


def test_admin_works_with_any_event(client, org, admin, venue):
    event = create(client, org, venue)
    assert call(client, "GET", "/organizer/events/%d" % event["id"], admin).status_code == 200
    changed = call(client, "PATCH", "/organizer/events/%d" % event["id"], admin, json={"title": "Правка администратора"})
    assert changed.status_code == 200 and changed.json()["title"] == "Правка администратора" and changed.json()["organizer_id"] == org["id"]


# ---------------------------------------------------------------- изменение (67)

def test_patch_changes_only_given_fields_and_replaces_interests(client, org, venue, make_venue):
    event = create(client, org, venue, interest_ids=[1, 2], age_limit=6, image_url="https://example.com/a.png")
    new_venue = make_venue(capacity=80)
    r = call(client, "PATCH", "/organizer/events/%d" % event["id"], org, json={"title": "  Новое название  ", "venue_id": new_venue["id"],
                                                                                 "category_id": 2, "age_limit": 16, "interest_ids": [2, 3], "image_url": None})
    assert r.status_code == 200, r.text
    changed = r.json()
    assert (changed["title"], changed["venue_id"], changed["category_id"], changed["age_limit"], changed["image_url"]) == ("Новое название", new_venue["id"], 2, 16, None)
    assert changed["interest_ids"] == [2, 3] and changed["description"] == event["description"] and changed["start_at"] == event["start_at"]
    assert changed["etag"] != event["etag"] and r.headers["etag"] == changed["etag"]
    cleared = call(client, "PATCH", "/organizer/events/%d" % event["id"], org, json={"interest_ids": []}).json()
    assert cleared["interest_ids"] == [] and cleared["title"] == "Новое название"
    new_time = call(client, "PATCH", "/organizer/events/%d" % event["id"], org, json={"start_at": at(12), "end_at": at(12, 2)}).json()
    assert new_time["start_at"] != event["start_at"]


def test_patch_without_changes_keeps_version(client, org, venue):
    event = create(client, org, venue)
    before = scalar("SELECT updated_at FROM event WHERE id = %s", event["id"])
    same = call(client, "PATCH", "/organizer/events/%d" % event["id"], org, json={"title": event["title"], "age_limit": event["age_limit"], "interest_ids": []})
    assert same.status_code == 200 and same.json()["etag"] == event["etag"]
    assert scalar("SELECT updated_at FROM event WHERE id = %s", event["id"]) == before


def test_patch_validation(client, org, venue, make_venue, make_ticket_type):
    event = create(client, org, venue, ticket_types=[ticket_body(quantity_total=60)])
    path = "/organizer/events/%d" % event["id"]
    assert call(client, "PATCH", path, org, json={}).status_code == 422
    for field in ("title", "description", "category_id", "venue_id", "start_at", "end_at", "age_limit"):
        r = call(client, "PATCH", path, org, json={field: None})
        assert r.status_code == 422 and field in errors_of(r), field
    assert "title" in errors_of(call(client, "PATCH", path, org, json={"title": "ab"}))
    assert errors_of(call(client, "PATCH", path, org, json={"age_limit": 10}))["age_limit"].startswith("Возрастное ограничение")
    assert errors_of(call(client, "PATCH", path, org, json={"start_at": at(-1)}))["start_at"] == "Начало должно быть в будущем"
    assert errors_of(call(client, "PATCH", path, org, json={"end_at": at(1)}))["end_at"] == "Окончание должно быть позже начала"
    assert errors_of(call(client, "PATCH", path, org, json={"end_at": at(30)}))["end_at"] == "Мероприятие не может длиться дольше 14 дней"
    small = make_venue(capacity=50)
    assert errors_of(call(client, "PATCH", path, org, json={"venue_id": small["id"]}))["venue_id"] == "Билетов в продаже (60) больше вместимости площадки (50)"
    assert errors_of(call(client, "PATCH", path, org, json={"venue_id": 987654321}))["venue_id"] == "Площадка не найдена"
    assert errors_of(call(client, "PATCH", path, org, json={"category_id": 987654}))["category_id"] == "Категория не найдена"
    assert errors_of(call(client, "PATCH", path, org, json={"interest_ids": [987654]}))["interest_ids"] == "Интерес с номером 987654 не найден"
    # проверка идёт в два прохода: сначала поля по отдельности (все сразу), затем связи между полями и справочники (тоже все сразу)
    assert set(errors_of(call(client, "PATCH", path, org, json={"title": "ab", "age_limit": 10, "category_id": 987654}))) == {"title", "age_limit"}
    both = errors_of(call(client, "PATCH", path, org, json={"start_at": at(-1), "end_at": at(-2), "category_id": 987654, "venue_id": 987654321}))
    assert set(both) == {"start_at", "end_at", "category_id", "venue_id"}
    assert call(client, "GET", path, org).json()["etag"] == event["etag"]      # ничего не применилось


def test_patch_does_not_force_future_start_when_start_is_untouched(client, org, venue, make_event):
    stale = make_event(org["id"], venue["id"], status="draft", start_in_hours=-5)
    r = call(client, "PATCH", "/organizer/events/%d" % stale, org, json={"title": "Исправлено описание мероприятия"})
    assert r.status_code == 200
    assert call(client, "PATCH", "/organizer/events/%d" % stale, org, json={"start_at": at(-2), "end_at": at(-1)}).status_code == 422


def test_patch_if_match_protects_from_lost_updates(client, org, venue):
    event = create(client, org, venue)
    path = "/organizer/events/%d" % event["id"]
    stale = {**org["h"], "If-Match": event["etag"]}
    first = call(client, "PATCH", path, org, json={"title": "Первая правка"}, headers=stale)
    assert first.status_code == 200
    second = call(client, "PATCH", path, org, json={"title": "Вторая правка"}, headers=stale)
    assert second.status_code == 412 and second.json()["code"] == "precondition_failed"
    assert call(client, "GET", path, org).json()["title"] == "Первая правка"
    current = {**org["h"], "If-Match": first.headers["etag"]}
    assert call(client, "PATCH", path, org, json={"title": "Вторая правка"}, headers=current).status_code == 200
    assert call(client, "PATCH", path, org, json={"title": "Третья правка"}, headers={**org["h"], "If-Match": "*"}).status_code == 200
    assert call(client, "PATCH", path, org, json={"title": "Без версии"}).status_code == 200


def test_patch_interest_change_changes_version(client, org, venue):
    event = create(client, org, venue, interest_ids=[1])
    changed = call(client, "PATCH", "/organizer/events/%d" % event["id"], org, json={"interest_ids": [1, 2]}).json()
    assert changed["etag"] != event["etag"]
    assert call(client, "PATCH", "/organizer/events/%d" % event["id"], org, json={"title": "Другое название"},
                headers={**org["h"], "If-Match": event["etag"]}).status_code == 412


@pytest.mark.parametrize("status,code", [("cancelled", "event_locked"), ("finished", "event_locked")])
def test_patch_is_forbidden_for_cancelled_and_finished(client, org, venue, make_event, status, code):
    event = make_event(org["id"], venue["id"], status=status, start_in_hours=-10 if status == "finished" else 100)
    r = call(client, "PATCH", "/organizer/events/%d" % event, org, json={"title": "Новое название"})
    assert r.status_code == 409 and r.json()["code"] == code
    assert event_row(event)["title"] != "Новое название"
    assert call(client, "POST", "/organizer/events/%d/ticket-types" % event, org, json=ticket_body()).status_code == 409


def test_patch_is_forbidden_in_trash(client, org, venue):
    event = create(client, org, venue)
    assert call(client, "DELETE", "/organizer/events/%d" % event["id"], org).status_code == 200
    r = call(client, "PATCH", "/organizer/events/%d" % event["id"], org, json={"title": "Новое название"})
    assert r.status_code == 409 and r.json()["code"] == "event_in_trash"
    view = call(client, "GET", "/organizer/events/%d" % event["id"], org).json()     # карточка открывается и из корзины
    assert view["deleted_at"] and view["actions"]["can_restore"] is True and view["actions"]["can_edit"] is False


def test_external_event_is_read_only_for_organizers(client, org, admin, venue, make_event):
    event = make_event(org["id"], venue["id"], status="draft")
    db(lambda c: c.exec_driver_sql("UPDATE event SET api_source_id = 1, external_id = %s WHERE id = %s", ("ext-" + uuid.uuid4().hex[:8], event)))
    view = call(client, "GET", "/organizer/events/%d" % event, org).json()
    assert view["is_external"] is True and view["actions"]["can_edit"] is False and view["actions"]["can_delete"] is False
    for method, path, body in [("PATCH", "", {"title": "Новое название"}), ("DELETE", "", None), ("POST", "/publish", None), ("POST", "/cancel", None)]:
        r = call(client, method, "/organizer/events/%d%s" % (event, path), org, json=body)
        assert r.status_code == 403 and r.json()["code"] == "external_event", (method, path)
    assert call(client, "POST", "/organizer/events/%d/ticket-types" % event, org, json=ticket_body()).status_code == 403
    ok = call(client, "PATCH", "/organizer/events/%d" % event, admin, json={"title": "Правка администратора"})
    assert ok.status_code == 200 and ok.json()["actions"]["can_edit"] is True


def test_patch_of_published_event_notifies_buyers_about_time_or_venue(client, org, venue, make_user, make_venue, make_ticket_type):
    event, types = make_published(client, org, venue, make_ticket_type)
    paid_buyer, waiting_buyer, silent_buyer, bystander = make_user(), make_user(), make_user(), make_user()
    silent_buyer_prefs = call(client, "PATCH", "/me", silent_buyer, json={"notification_prefs": {"order": False}})
    assert silent_buyer_prefs.status_code == 200, silent_buyer_prefs.text
    buy(client, paid_buyer, (types["Стандарт"], 1))
    assert place(client, waiting_buyer, (types["Стандарт"], 1)).status_code == 201
    buy(client, silent_buyer, (types["Стандарт"], 1))
    path = "/organizer/events/%d" % event["id"]

    assert call(client, "PATCH", path, org, json={"title": "Только новое название"}).status_code == 200
    assert call(client, "PATCH", path, org, json={"age_limit": 16, "interest_ids": [4]}).status_code == 200
    assert notifications_of(paid_buyer["id"], "event_changed") == []            # название и возраст — не повод для рассылки

    new_venue = make_venue(capacity=100)
    r = call(client, "PATCH", path, org, json={"start_at": at(11), "end_at": at(11, 2), "venue_id": new_venue["id"]})
    assert r.status_code == 200, r.text
    for buyer in (paid_buyer, waiting_buyer):
        (title, body, event_id, order_id), = notifications_of(buyer["id"], "event_changed")
        assert event_id == event["id"] and "Только новое название" in title
        assert new_venue["name"] in body and new_venue["address"] in body and "Теперь мероприятие пройдёт" in body and "возврат" in body
    assert notifications_of(silent_buyer["id"], "event_changed") == []         # отключил уведомления о заказах
    assert notifications_of(bystander["id"], "event_changed") == []
    assert notifications_of(org["id"], "event_changed") == []
    # изменение только окончания тоже сообщается
    call(client, "PATCH", path, org, json={"end_at": at(11, 4)})
    assert len(notifications_of(paid_buyer["id"], "event_changed")) == 2
    # у черновика покупателей нет — уведомлять некого и ошибок нет
    draft = create(client, org, venue)
    assert call(client, "PATCH", "/organizer/events/%d" % draft["id"], org, json={"start_at": at(12), "end_at": at(12, 2)}).status_code == 200
