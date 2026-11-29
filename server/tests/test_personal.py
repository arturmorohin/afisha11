"""Личные данные: избранное, подписки, рекомендации, уведомления, сохранённые фильтры (методы 33–49)."""
import uuid

import pytest

from app.services import notifications
from tests.conftest import API, db


def ids(page):
    return [item["id"] for item in page["items"]]


@pytest.fixture()
def world(client, make_user, make_venue, make_event, make_ticket_type):
    """Организатор с площадкой и тремя опубликованными мероприятиями разных категорий, плюс черновик."""
    org = make_user("organizer")
    venue = make_venue()
    events = {
        "a": make_event(org["id"], venue["id"], title="Первое " + uuid.uuid4().hex[:6], category_id=1, start_in_hours=30),
        "b": make_event(org["id"], venue["id"], title="Второе " + uuid.uuid4().hex[:6], category_id=2, start_in_hours=50),
        "c": make_event(org["id"], venue["id"], title="Третье " + uuid.uuid4().hex[:6], category_id=3, start_in_hours=70),
        "draft": make_event(org["id"], venue["id"], status="draft"),
    }
    make_ticket_type(events["a"], price=700)
    return {"org": org, "venue": venue, **events}


def call(client, method, path, user=None, **kw):
    headers = kw.pop("headers", None) or (user["h"] if user else {})
    return client.request(method, API + path, headers=headers, **kw)


# ---------------------------------------------------------------- доступ

@pytest.mark.parametrize("method,path", [
    ("GET", "/me/favorites"), ("PUT", "/me/favorites/1"), ("DELETE", "/me/favorites/1"),
    ("GET", "/me/subscriptions"), ("POST", "/me/subscriptions"), ("PATCH", "/me/subscriptions/1"), ("DELETE", "/me/subscriptions/1"),
    ("GET", "/me/recommendations"), ("POST", "/me/recommendations/refresh"), ("POST", "/me/recommendations/1/dismiss"),
    ("GET", "/me/notifications"), ("GET", "/me/notifications/unread-count"), ("POST", "/me/notifications/1/read"),
    ("POST", "/me/notifications/read-all"), ("GET", "/me/filters"), ("POST", "/me/filters"), ("DELETE", "/me/filters/1"),
])
def test_personal_methods_require_login(client, method, path):
    r = client.request(method, API + path)
    assert r.status_code == 401
    assert r.json()["code"] in ("unauthorized", "invalid_token") and r.headers["content-type"].startswith("application/problem+json")


# ---------------------------------------------------------------- избранное

def test_favorites_are_idempotent_and_ordered(client, make_user, world):
    user = make_user()
    first = call(client, "PUT", "/me/favorites/%d" % world["a"], user)
    assert first.status_code == 200 and first.json()["is_favorite"] is True
    again = call(client, "PUT", "/me/favorites/%d" % world["a"], user)
    assert again.status_code == 200 and again.json()["added_at"] == first.json()["added_at"]  # дубликата нет
    call(client, "PUT", "/me/favorites/%d" % world["b"], user)
    page = call(client, "GET", "/me/favorites", user).json()
    assert ids(page) == [world["b"], world["a"]] and page["total"] == 2  # новые первыми
    assert page["items"][0]["added_at"] and page["items"][0]["is_favorite"] is True
    assert ids(call(client, "GET", "/me/favorites", user, params={"sort": "added_at"}).json()) == [world["a"], world["b"]]
    assert ids(call(client, "GET", "/me/favorites", user, params={"sort": "-start_at"}).json()) == [world["b"], world["a"]]
    assert set(call(client, "GET", "/me/favorites", user, params={"fields": "id"}).json()["items"][0]) == {"id"}
    assert call(client, "GET", "/me/favorites", user, params={"sort": "nope"}).status_code == 422

    # в каталоге мероприятие отмечено как избранное
    listing = client.get(API + "/events", params={"organizer_id": world["org"]["id"]}, headers=user["h"]).json()
    flags = {i["id"]: i["is_favorite"] for i in listing["items"]}
    assert flags[world["a"]] is True and flags[world["c"]] is False

    assert call(client, "DELETE", "/me/favorites/%d" % world["a"], user).status_code == 204
    assert call(client, "DELETE", "/me/favorites/%d" % world["a"], user).status_code == 204  # повтор не ошибка
    assert ids(call(client, "GET", "/me/favorites", user).json()) == [world["b"]]


def test_favorites_validation_and_isolation(client, make_user, world):
    user, other = make_user(), make_user()
    assert call(client, "PUT", "/me/favorites/%d" % world["draft"], user).status_code == 404
    assert call(client, "PUT", "/me/favorites/999999999", user).status_code == 404
    assert call(client, "PUT", "/me/favorites/abc", user).status_code == 422
    call(client, "PUT", "/me/favorites/%d" % world["c"], user)
    assert call(client, "GET", "/me/favorites", other).json()["total"] == 0  # чужое избранное не видно
    db(lambda c: c.exec_driver_sql("UPDATE event SET deleted_at = now() WHERE id = %s", (world["c"],)))
    assert call(client, "GET", "/me/favorites", user).json()["total"] == 0  # удалённые мероприятия скрыты


def test_cancelled_event_stays_in_favorites(client, make_user, world):
    user = make_user()
    call(client, "PUT", "/me/favorites/%d" % world["b"], user)
    db(lambda c: c.exec_driver_sql("UPDATE event SET status = 'cancelled' WHERE id = %s", (world["b"],)))
    item = call(client, "GET", "/me/favorites", user).json()["items"][0]
    assert item["id"] == world["b"] and item["status"] == "cancelled"


# ---------------------------------------------------------------- подписки

def test_subscription_lifecycle(client, make_user, world):
    user = make_user()
    created = call(client, "POST", "/me/subscriptions", user, json={"category_id": 1})
    assert created.status_code == 201
    body = created.json()
    assert body["target_type"] == "category" and body["target_id"] == 1 and body["target_name"] == "Концерты"
    assert body["is_active"] is True and body["notify_in_app"] is True
    assert created.headers["location"].endswith("/me/subscriptions/%d" % body["id"])

    dup = call(client, "POST", "/me/subscriptions", user, json={"category_id": 1})
    assert dup.status_code == 409 and "уже подписаны" in dup.json()["detail"]

    venue_sub = call(client, "POST", "/me/subscriptions", user, json={"venue_id": world["venue"]["id"], "notify_in_app": False}).json()
    org_sub = call(client, "POST", "/me/subscriptions", user, json={"organizer_id": world["org"]["id"]}).json()
    assert venue_sub["target_type"] == "venue" and venue_sub["notify_in_app"] is False
    assert org_sub["target_type"] == "organizer" and org_sub["target_name"]

    page = call(client, "GET", "/me/subscriptions", user).json()
    assert page["total"] == 3 and ids(page)[0] == org_sub["id"]  # новые первыми
    assert ids(call(client, "GET", "/me/subscriptions", user, params={"target_type": "venue"}).json()) == [venue_sub["id"]]
    assert call(client, "GET", "/me/subscriptions", user, params={"target_type": "city"}).status_code == 422

    off = call(client, "PATCH", "/me/subscriptions/%d" % body["id"], user, json={"is_active": False})
    assert off.status_code == 200 and off.json()["is_active"] is False
    assert ids(call(client, "GET", "/me/subscriptions", user, params={"is_active": "false"}).json()) == [body["id"]]
    assert call(client, "PATCH", "/me/subscriptions/%d" % body["id"], user, json={}).status_code == 422

    assert call(client, "DELETE", "/me/subscriptions/%d" % body["id"], user).status_code == 204
    assert call(client, "DELETE", "/me/subscriptions/%d" % body["id"], user).status_code == 404


def test_subscription_needs_exactly_one_existing_target(client, make_user, world):
    user, other = make_user(), make_user()
    none = call(client, "POST", "/me/subscriptions", user, json={})
    assert none.status_code == 422 and "ровно одну цель" in none.text
    two = call(client, "POST", "/me/subscriptions", user, json={"category_id": 1, "interest_id": 1})
    assert two.status_code == 422
    missing = call(client, "POST", "/me/subscriptions", user, json={"category_id": 99999})
    assert missing.status_code == 422 and missing.json()["errors"][0]["field"] == "category_id"
    assert call(client, "POST", "/me/subscriptions", user, json={"venue_id": 99999}).status_code == 422
    assert call(client, "POST", "/me/subscriptions", user, json={"interest_id": 99999}).status_code == 422
    # подписаться на организатора можно только на организатора, а не на обычного пользователя
    assert call(client, "POST", "/me/subscriptions", user, json={"organizer_id": other["id"]}).status_code == 422
    assert call(client, "POST", "/me/subscriptions", user, json={"category_id": "abc"}).status_code == 422

    mine = call(client, "POST", "/me/subscriptions", user, json={"interest_id": 1}).json()
    assert call(client, "PATCH", "/me/subscriptions/%d" % mine["id"], other, json={"is_active": False}).status_code == 404
    assert call(client, "DELETE", "/me/subscriptions/%d" % mine["id"], other).status_code == 404
    assert call(client, "GET", "/me/subscriptions", other).json()["total"] == 0


# ---------------------------------------------------------------- рекомендации

def test_recommendations_reason_dismiss_and_refresh(client, make_user, world):
    user = make_user()
    call(client, "POST", "/me/subscriptions", user, json={"organizer_id": world["org"]["id"]})
    page = call(client, "GET", "/me/recommendations", user, params={"page_size": 50}).json()
    mine = {i["id"]: i for i in page["items"] if i["id"] in (world["a"], world["b"], world["c"])}
    assert set(mine) == {world["a"], world["b"], world["c"]}
    card = mine[world["a"]]
    assert card["reason"].get("subscription_organizer") is True and "организатор" in card["reason_text"]
    assert card["score"] > 0 and card["recommendation_id"] and card["title"]

    hidden = call(client, "POST", "/me/recommendations/%d/dismiss" % world["a"], user)
    assert hidden.status_code == 204
    after = call(client, "GET", "/me/recommendations", user, params={"page_size": 50}).json()
    assert world["a"] not in ids(after)
    refreshed = call(client, "POST", "/me/recommendations/refresh", user)
    assert refreshed.status_code == 200 and refreshed.json()["count"] >= 2
    assert world["a"] not in ids(call(client, "GET", "/me/recommendations", user, params={"page_size": 50}).json())  # не возвращается

    assert call(client, "POST", "/me/recommendations/%d/dismiss" % world["draft"], user).status_code == 404
    assert call(client, "POST", "/me/recommendations/999999999/dismiss", user).status_code == 404


def test_recommendations_refresh_is_throttled(client, make_user):
    user = make_user()
    codes = [call(client, "POST", "/me/recommendations/refresh", user).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    blocked = call(client, "POST", "/me/recommendations/refresh", user)
    assert blocked.json()["code"] == "rate_limited" and int(blocked.headers["retry-after"]) >= 1


def test_dismissed_without_cache_is_remembered(client, make_user, world):
    user = make_user()
    assert call(client, "POST", "/me/recommendations/%d/dismiss" % world["b"], user).status_code == 204  # кеша ещё не было
    assert world["b"] not in ids(call(client, "GET", "/me/recommendations", user, params={"page_size": 50}).json())


# ---------------------------------------------------------------- уведомления

def make_notes(user_id, count=3):
    def work(c):
        for n in range(count):
            notifications.notify(c, user_id, "order_paid" if n % 2 == 0 else "review_moderated", "Уведомление %d" % n, "Текст %d" % n)
    db(work)


def test_notification_center(client, make_user):
    user, other = make_user(), make_user()
    make_notes(user["id"], 3)
    make_notes(other["id"], 2)
    assert call(client, "GET", "/me/notifications/unread-count", user).json() == {"count": 3}
    page = call(client, "GET", "/me/notifications", user).json()
    assert page["total"] == 3 and [i["title"] for i in page["items"]] == ["Уведомление 2", "Уведомление 1", "Уведомление 0"]
    first = page["items"][0]
    assert first["is_read"] is False and first["read_at"] is None and first["notification_type"] == "order_paid"

    read = call(client, "POST", "/me/notifications/%d/read" % first["id"], user)
    assert read.status_code == 200 and read.json()["is_read"] is True and read.json()["read_at"]
    again = call(client, "POST", "/me/notifications/%d/read" % first["id"], user)
    assert again.json()["read_at"] == read.json()["read_at"]  # повтор ничего не меняет
    assert call(client, "GET", "/me/notifications/unread-count", user).json() == {"count": 2}
    assert call(client, "GET", "/me/notifications", user, params={"unread": "true"}).json()["total"] == 2
    assert call(client, "GET", "/me/notifications", user, params={"type": "review_moderated"}).json()["total"] == 1
    assert call(client, "GET", "/me/notifications", user, params={"type": "bogus"}).status_code == 422

    assert call(client, "POST", "/me/notifications/%d/read" % first["id"], other).status_code == 404  # чужое
    assert call(client, "POST", "/me/notifications/999999999/read", user).status_code == 404

    assert call(client, "POST", "/me/notifications/read-all", user).json() == {"updated": 2}
    assert call(client, "POST", "/me/notifications/read-all", user).json() == {"updated": 0}
    assert call(client, "GET", "/me/notifications/unread-count", user).json() == {"count": 0}
    assert call(client, "GET", "/me/notifications/unread-count", other).json() == {"count": 2}  # у другого не тронуты


def test_notification_preferences_are_applied(client, make_user):
    user = make_user()
    r = call(client, "PATCH", "/me", user, json={"notification_prefs": {"order": False}})
    assert r.status_code == 200
    created = db(lambda c: (notifications.notify(c, user["id"], "order_paid", "Заказ оплачен"),
                            notifications.notify(c, user["id"], "order_expired", "Резерв истёк"),
                            notifications.notify(c, user["id"], "review_moderated", "Отзыв проверен")))
    assert created == (False, False, True)  # «заказы и билеты» выключены, «отзывы» включены
    assert call(client, "GET", "/me/notifications", user).json()["total"] == 1
    # системные уведомления у новых пользователей выключены по умолчанию (настройка notification_defaults)
    assert db(lambda c: notifications.notify(c, user["id"], "system", "Служебное")) is False
    call(client, "PATCH", "/me", user, json={"notification_prefs": {"system": True}})
    assert db(lambda c: notifications.notify(c, user["id"], "system", "Служебное")) is True


# ---------------------------------------------------------------- сохранённые фильтры

def test_saved_filters(client, make_user):
    user, other = make_user(), make_user()
    body = {"name": "Концерты до 1500", "screen": "events", "filter_params": {"category_id": "1", "price_max": 1500}}
    created = call(client, "POST", "/me/filters", user, json=body)
    assert created.status_code == 201 and created.json()["filter_params"] == body["filter_params"]
    assert created.json()["is_default"] is False and created.headers["location"].endswith("/me/filters/%d" % created.json()["id"])
    dup = call(client, "POST", "/me/filters", user, json=body)
    assert dup.status_code == 409 and "уже сохранён" in dup.json()["detail"]
    assert call(client, "POST", "/me/filters", other, json=body).status_code == 201  # у другого пользователя можно

    first = call(client, "POST", "/me/filters", user, json=dict(body, name="Первый", is_default=True)).json()
    second = call(client, "POST", "/me/filters", user, json=dict(body, name="Второй", is_default=True)).json()
    listing = call(client, "GET", "/me/filters", user, params={"screen": "events"}).json()
    defaults = [f["id"] for f in listing if f["is_default"]]
    assert defaults == [second["id"]] and first["id"] not in defaults  # по умолчанию остаётся один
    assert listing[0]["id"] == second["id"]  # фильтр по умолчанию — первым
    assert call(client, "GET", "/me/filters", user, params={"screen": "orders"}).json() == []
    assert call(client, "GET", "/me/filters", user, params={"screen": "bogus"}).status_code == 422
    assert len(call(client, "GET", "/me/filters", user).json()) == 3

    assert call(client, "DELETE", "/me/filters/%d" % created.json()["id"], other).status_code == 404  # чужой
    assert call(client, "DELETE", "/me/filters/%d" % created.json()["id"], user).status_code == 204
    assert call(client, "DELETE", "/me/filters/%d" % created.json()["id"], user).status_code == 404


def test_saved_filter_validation(client, make_user):
    user = make_user()
    ok = {"name": "Имя", "screen": "events", "filter_params": {}}
    assert call(client, "POST", "/me/filters", user, json=dict(ok, screen="settings")).status_code == 422
    assert call(client, "POST", "/me/filters", user, json=dict(ok, name="   ")).status_code == 422
    assert call(client, "POST", "/me/filters", user, json=dict(ok, name="я" * 81)).status_code == 422
    assert call(client, "POST", "/me/filters", user, json=dict(ok, filter_params=[1, 2])).status_code == 422
    assert call(client, "POST", "/me/filters", user, json=dict(ok, filter_params={"x": "я" * 4100})).status_code == 422
    assert call(client, "POST", "/me/filters", user, json={"screen": "events"}).status_code == 422
