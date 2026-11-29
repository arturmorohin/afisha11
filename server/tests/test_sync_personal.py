"""Офлайн-очередь: личные данные — избранное, подписки, скрытие рекомендаций, интересы, профиль (ОФЛ-02, ОФЛ-06, АУТ-11).

Для личных данных конфликтов нет: побеждает последнее изменение по времени клиента. Операция, которую опередила более новая уже
применённая, ничего не меняет и получает статус applied с пометкой — pending → discarded триггер БД не допускает, да и ошибкой
это не является."""
import pytest

from app.services.sync_apply import SUPERSEDED
from tests.conftest import call, db, scalar
from tests.sync_support import count, op, push, push_one, stored


@pytest.fixture()
def organizer(make_user):
    return make_user("organizer")


@pytest.fixture()
def event_id(organizer, make_venue, make_event):
    return make_event(organizer["id"], make_venue()["id"])


def favorites_of(user, event):
    return count("SELECT count(*) FROM favorite WHERE user_id = %s AND event_id = %s", user["id"], event)


def interest_weight(user, interest_id):
    return db(lambda c: (c.exec_driver_sql("SELECT weight FROM user_interest WHERE user_id = %s AND interest_id = %s",
                                           (user["id"], interest_id)).fetchone() or [None])[0])


# ---------------------------------------------------------------- избранное

def test_favorite_insert_and_delete_are_idempotent_in_effect(client, make_user, event_id):
    user = make_user()
    added = push_one(client, user, op("favorite", "insert", {"event_id": event_id}, ago=5))
    assert added["status"] == "applied" and added["entity_id"] and added["message"] is None and favorites_of(user, event_id) == 1
    twice = push_one(client, user, op("favorite", "insert", {"event_id": event_id}, ago=4))        # другая операция, тот же результат
    assert twice["status"] == "applied" and "уже было" in twice["message"] and twice["entity_id"] == added["entity_id"]
    removed = push_one(client, user, op("favorite", "delete", {"event_id": event_id}, ago=3))
    assert removed["status"] == "applied" and removed["entity_id"] == added["entity_id"] and favorites_of(user, event_id) == 0
    nothing = push_one(client, user, op("favorite", "delete", {"event_id": event_id}, ago=2))
    assert nothing["status"] == "applied" and "не было" in nothing["message"]


def test_favorite_of_an_unavailable_event_fails(client, make_user, organizer, make_venue, make_event):
    user = make_user()
    venue = make_venue()
    draft = make_event(organizer["id"], venue["id"], status="draft")
    trashed = make_event(organizer["id"], venue["id"])
    db(lambda c: c.exec_driver_sql("UPDATE event SET deleted_at = now() WHERE id = %s", (trashed,)))
    for event, text in ((draft, "не найдено"), (trashed, "не найдено"), (987654321, "не найдено")):
        result = push_one(client, user, op("favorite", "insert", {"event_id": event}))
        assert result["status"] == "failed" and text in result["message"], result
        assert favorites_of(user, event) == 0
    for payload in ({}, {"event_id": "8"}, {"event_id": 0}, {"event_id": True}, {"event_id": 1.5}):
        result = push_one(client, user, op("favorite", "insert", payload))
        assert result["status"] == "failed" and "event_id" in result["message"], payload


def test_older_operation_arriving_later_does_not_override_a_newer_one(client, make_user, event_id):
    user = make_user()
    assert push_one(client, user, op("favorite", "insert", {"event_id": event_id}, ago=10))["status"] == "applied"
    assert push_one(client, user, op("favorite", "delete", {"event_id": event_id}, ago=1))["status"] == "applied"
    late = op("favorite", "insert", {"event_id": event_id}, ago=5)                      # сделана до удаления, пришла после него
    result = push_one(client, user, late)
    assert result["status"] == "applied" and result["message"] == SUPERSEDED and result["entity_id"] is None
    assert favorites_of(user, event_id) == 0                                           # избранное не вернулось
    record = stored(late["client_uuid"])
    assert record["status"] == "applied" and record["error_message"] == SUPERSEDED and record["conflict_resolution"] is None


def test_older_delete_does_not_remove_a_newer_insert(client, make_user, event_id):
    user = make_user()
    assert push_one(client, user, op("favorite", "insert", {"event_id": event_id}, ago=1))["status"] == "applied"
    result = push_one(client, user, op("favorite", "delete", {"event_id": event_id}, ago=8))
    assert result["message"] == SUPERSEDED and favorites_of(user, event_id) == 1


def test_equal_times_the_later_arrival_wins(client, make_user, event_id):
    user = make_user()
    same = "2026-06-01T10:00:00+00:00"
    assert push_one(client, user, op("favorite", "insert", {"event_id": event_id}, when=same))["status"] == "applied"
    result = push_one(client, user, op("favorite", "delete", {"event_id": event_id}, when=same))
    assert result["status"] == "applied" and result["message"] is None and favorites_of(user, event_id) == 0


def test_the_rule_is_per_user_and_per_event(client, make_user, organizer, make_venue, make_event, event_id):
    one, two = make_user(), make_user()
    other_event = make_event(organizer["id"], make_venue()["id"])
    assert push_one(client, one, op("favorite", "insert", {"event_id": event_id}, ago=1))["status"] == "applied"
    assert push_one(client, two, op("favorite", "insert", {"event_id": event_id}, ago=10))["message"] is None      # чужая операция не мешает
    assert push_one(client, one, op("favorite", "insert", {"event_id": other_event}, ago=10))["message"] is None   # другое мероприятие тоже
    assert favorites_of(two, event_id) == 1 and favorites_of(one, other_event) == 1


# ---------------------------------------------------------------- подписки

def sub_row(user, **where):
    column, value = next(iter(where.items()))
    return db(lambda c: c.exec_driver_sql("SELECT id, is_active, notify_in_app FROM subscription WHERE user_id = %%s AND %s = %%s" % column,
                                          (user["id"], value)).fetchone())


def test_subscription_insert_for_every_kind_of_target(client, make_user, make_venue, organizer):
    user = make_user()
    venue = make_venue()
    interest = scalar("SELECT id FROM interest ORDER BY id LIMIT 1")
    targets = {"category_id": 2, "interest_id": interest, "venue_id": venue["id"], "organizer_id": organizer["id"]}
    for field, value in targets.items():
        result = push_one(client, user, op("subscription", "insert", {field: value}))
        assert result["status"] == "applied" and result["entity_id"], (field, result)
        assert sub_row(user, **{field: value})[0] == result["entity_id"]
    quiet = push_one(client, user, op("subscription", "insert", {"category_id": 3, "notify_in_app": False}))
    assert sub_row(user, category_id=3)[2] is False and quiet["status"] == "applied"


def test_subscription_insert_twice_returns_the_existing_one(client, make_user):
    user = make_user()
    first = push_one(client, user, op("subscription", "insert", {"category_id": 2}))
    again = push_one(client, user, op("subscription", "insert", {"category_id": 2, "notify_in_app": False}))
    assert again["status"] == "applied" and again["entity_id"] == first["entity_id"] and "уже существует" in again["message"]
    assert count("SELECT count(*) FROM subscription WHERE user_id = %s", user["id"]) == 1
    assert sub_row(user, category_id=2)[2] is True                                      # настройки существующей не перезаписаны


def test_subscription_insert_is_validated(client, make_user):
    user = make_user()
    plain = make_user()
    cases = [({}, "Укажите ровно одну"), ({"category_id": 1, "venue_id": 1}, "Укажите ровно одну"), ({"category_id": "1"}, "category_id"),
             ({"category_id": 987654}, "Категория не найдена"), ({"interest_id": 987654}, "Интерес не найден"),
             ({"venue_id": 987654}, "Площадка не найдена"), ({"organizer_id": plain["id"]}, "Организатор не найден"),
             ({"category_id": 1, "notify_in_app": "да"}, "notify_in_app")]
    for payload, text in cases:
        result = push_one(client, user, op("subscription", "insert", payload))
        assert result["status"] == "failed" and text in result["message"], (payload, result)
    assert count("SELECT count(*) FROM subscription WHERE user_id = %s", user["id"]) == 0


def test_subscription_update_and_delete(client, make_user):
    user = make_user()
    sub = push_one(client, user, op("subscription", "insert", {"category_id": 2}, ago=10))["entity_id"]
    off = push_one(client, user, op("subscription", "update", {"is_active": False}, entity_id=sub, ago=9))
    assert off["status"] == "applied" and off["entity_id"] == sub and sub_row(user, category_id=2)[1:] == (False, True)
    quiet = push_one(client, user, op("subscription", "update", {"notify_in_app": False, "is_active": True}, entity_id=sub, ago=8))
    assert quiet["status"] == "applied" and sub_row(user, category_id=2)[1:] == (True, False)
    gone = push_one(client, user, op("subscription", "delete", entity_id=sub, ago=7))
    assert gone["status"] == "applied" and gone["message"] is None and sub_row(user, category_id=2) is None
    again = push_one(client, user, op("subscription", "delete", entity_id=sub, ago=6))
    assert again["status"] == "applied" and "уже нет" in again["message"]
    missing = push_one(client, user, op("subscription", "update", {"is_active": False}, entity_id=sub, ago=5))
    assert missing["status"] == "failed" and "Подписка не найдена" in missing["message"]


def test_subscription_update_is_validated(client, make_user):
    user = make_user()
    sub = push_one(client, user, op("subscription", "insert", {"category_id": 2}))["entity_id"]
    for item, text in ((op("subscription", "update", {"is_active": False}), "entity_id"), (op("subscription", "update", {}, entity_id=sub), "Передайте"),
                       (op("subscription", "update", {"is_active": "нет"}, entity_id=sub), "is_active"),
                       (op("subscription", "delete"), "entity_id")):
        result = push_one(client, user, item)
        assert result["status"] == "failed" and text in result["message"], (item, result)


def test_foreign_subscription_cannot_be_touched(client, make_user):
    owner, intruder = make_user(), make_user()
    sub = push_one(client, owner, op("subscription", "insert", {"category_id": 2}))["entity_id"]
    changed = push_one(client, intruder, op("subscription", "update", {"is_active": False}, entity_id=sub))
    assert changed["status"] == "failed" and "Подписка не найдена" in changed["message"]
    removed = push_one(client, intruder, op("subscription", "delete", entity_id=sub))
    assert removed["status"] == "applied" and "уже нет" in removed["message"]           # неотличимо от несуществующей
    assert sub_row(owner, category_id=2)[1] is True                                     # подписка владельца цела


def test_subscription_latest_change_wins(client, make_user):
    user = make_user()
    sub = push_one(client, user, op("subscription", "insert", {"category_id": 2}, ago=20))["entity_id"]
    assert push_one(client, user, op("subscription", "update", {"is_active": False}, entity_id=sub, ago=1))["message"] is None
    late = push_one(client, user, op("subscription", "update", {"is_active": True}, entity_id=sub, ago=6))
    assert late["message"] == SUPERSEDED and sub_row(user, category_id=2)[1] is False
    late_delete = push_one(client, user, op("subscription", "delete", entity_id=sub, ago=7))
    assert late_delete["message"] == SUPERSEDED and sub_row(user, category_id=2) is not None


# ---------------------------------------------------------------- скрытие рекомендаций

def test_hiding_a_recommendation(client, make_user, event_id):
    user = make_user()
    result = push_one(client, user, op("recommendation", "delete", {"event_id": event_id}))
    assert result["status"] == "applied"
    assert scalar("SELECT is_dismissed FROM recommendation WHERE user_id = %s AND event_id = %s", user["id"], event_id) is True
    assert push_one(client, user, op("recommendation", "delete", {"event_id": event_id}))["status"] == "applied"       # повтор безвреден
    assert count("SELECT count(*) FROM recommendation WHERE user_id = %s", user["id"]) == 1
    for payload in ({"event_id": 987654321}, {}):
        assert push_one(client, user, op("recommendation", "delete", payload))["status"] == "failed"


# ---------------------------------------------------------------- интересы пользователя

def two_interests():
    rows = db(lambda c: c.exec_driver_sql("SELECT id FROM interest ORDER BY id LIMIT 2").fetchall())
    return rows[0][0], rows[1][0]


def test_user_interest_insert_update_delete(client, make_user):
    user = make_user()
    first, _ = two_interests()
    added = push_one(client, user, op("user_interest", "insert", {"interest_id": first, "weight": 4}, ago=10))
    assert added["status"] == "applied" and added["entity_id"] and interest_weight(user, first) == 4
    changed = push_one(client, user, op("user_interest", "update", {"interest_id": first, "weight": 2}, ago=9))
    assert changed["status"] == "applied" and changed["entity_id"] == added["entity_id"] and interest_weight(user, first) == 2
    default = push_one(client, user, op("user_interest", "update", {"interest_id": first}, ago=8))               # вес по умолчанию — 3
    assert default["status"] == "applied" and interest_weight(user, first) == 3
    removed = push_one(client, user, op("user_interest", "delete", {"interest_id": first}, ago=7))
    assert removed["status"] == "applied" and removed["entity_id"] == added["entity_id"] and interest_weight(user, first) is None
    again = push_one(client, user, op("user_interest", "delete", {"interest_id": first}, ago=6))
    assert again["status"] == "applied" and "уже нет" in again["message"]


def test_user_interest_is_validated(client, make_user):
    user = make_user()
    first, _ = two_interests()
    for payload, text in (({"interest_id": first, "weight": 9}, "weight"), ({"interest_id": first, "weight": 0}, "weight"),
                          ({"weight": 3}, "interest_id"), ({"interest_id": 987654}, "Интерес не найден")):
        result = push_one(client, user, op("user_interest", "insert", payload))
        assert result["status"] == "failed" and text in result["message"], (payload, result)
    assert push_one(client, user, op("user_interest", "delete", {}))["status"] == "failed"
    assert count("SELECT count(*) FROM user_interest WHERE user_id = %s", user["id"]) == 0


def test_user_interest_latest_change_wins_and_resets_recommendations(client, make_user, event_id):
    user = make_user()
    first, _ = two_interests()
    other_event = scalar("SELECT id FROM event WHERE status = 'published' AND id <> %s ORDER BY id LIMIT 1", event_id)
    db(lambda c: [c.exec_driver_sql("INSERT INTO recommendation (user_id, event_id, score, reason, generated_at, expires_at, is_dismissed) "
                                    "VALUES (%s, %s, 1, '{}', now(), now() + interval '1 hour', %s)", (user["id"], e, hidden))
                  for e, hidden in ((event_id, False), (other_event, True))])
    assert push_one(client, user, op("user_interest", "insert", {"interest_id": first, "weight": 5}, ago=1))["status"] == "applied"
    assert [r[0] for r in db(lambda c: c.exec_driver_sql("SELECT event_id FROM recommendation WHERE user_id = %s", (user["id"],)).fetchall())] == [other_event]
    late = push_one(client, user, op("user_interest", "update", {"interest_id": first, "weight": 1}, ago=7))
    assert late["message"] == SUPERSEDED and interest_weight(user, first) == 5
    late_delete = push_one(client, user, op("user_interest", "delete", {"interest_id": first}, ago=6))
    assert late_delete["message"] == SUPERSEDED and interest_weight(user, first) == 5


# ---------------------------------------------------------------- профиль

def profile_of(client, user):
    return call(client, "GET", "/me", user).json()


def test_profile_update_uses_the_same_rules_as_the_rest_method(client, make_user):
    user = make_user()
    result = push_one(client, user, op("profile", "update", {"full_name": "Иванов Иван", "phone": "+79001234567", "city_id": 2,
                                                              "notification_prefs": {"order": False}, "ui": {"theme": "dark"}}))
    assert result["status"] == "applied" and result["entity_id"] == user["id"]
    me = profile_of(client, user)
    assert (me["full_name"], me["phone"], me["city_id"]) == ("Иванов Иван", "+79001234567", 2)
    assert me["notification_prefs"]["order"] is False and me["ui"]["theme"] == "dark"
    more = push_one(client, user, op("profile", "update", {"notification_prefs": {"review": False}, "ui": {"hotkeys": {"search": "Ctrl+K"}}}))
    assert more["status"] == "applied"
    me = profile_of(client, user)
    assert me["notification_prefs"]["order"] is False and me["notification_prefs"]["review"] is False       # настройки объединяются
    assert me["ui"]["theme"] == "dark" and me["ui"]["hotkeys"]["search"] == "Ctrl+K" and me["full_name"] == "Иванов Иван"


def test_profile_update_is_validated(client, make_user):
    user = make_user()
    clash = push_one(client, user, op("profile", "update", {"ui": {"hotkeys": {"search": "Ctrl+K"}}}))
    assert clash["status"] == "applied"
    cases = [({}, "Передайте"), ({"phone": "не телефон"}, "phone"), ({"city_id": 987654}, "Город не найден"),
             ({"locale": "xx"}, "locale"), ({"login": "новый"}, "login"), ({"birth_date": "2999-01-01"}, "birth_date"),
             ({"ui": {"hotkeys": {"create": "Ctrl+K"}}}, "ui.hotkeys")]
    for payload, text in cases:
        result = push_one(client, user, op("profile", "update", payload))
        assert result["status"] == "failed" and text in result["message"], (payload, result)
    assert profile_of(client, user)["ui"]["hotkeys"]["search"] == "Ctrl+K"                 # неудачные операции ничего не испортили


def test_profile_email_taken_by_another_user_fails(client, make_user):
    one, two = make_user(), make_user()
    result = push_one(client, one, op("profile", "update", {"email": two["email"]}))
    assert result["status"] == "failed" and result["message"]
    assert profile_of(client, one)["email"] == one["email"]
    changed = push_one(client, one, op("profile", "update", {"email": "new-" + one["email"]}))
    assert changed["status"] == "applied" and profile_of(client, one)["email"] == "new-" + one["email"]


def test_profile_fields_are_compared_one_by_one(client, make_user):
    """Старая правка телефона не пропадает из-за более новой правки имени с другого устройства: сравнение — по каждому полю."""
    user = make_user()
    assert push_one(client, user, op("profile", "update", {"full_name": "Новое Имя"}, ago=1))["message"] is None
    mixed = push_one(client, user, op("profile", "update", {"full_name": "Старое Имя", "phone": "+79005553535"}, ago=6))
    assert mixed["status"] == "applied" and "full_name" in mixed["message"] and "phone" not in mixed["message"]
    me = profile_of(client, user)
    assert me["full_name"] == "Новое Имя" and me["phone"] == "+79005553535"
    stale = push_one(client, user, op("profile", "update", {"full_name": "Совсем Старое"}, ago=7))
    assert stale["message"] == SUPERSEDED and profile_of(client, user)["full_name"] == "Новое Имя"


def test_blocked_author_cannot_push(client, make_user, event_id):
    user = make_user()
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET is_active = false WHERE id = %s", (user["id"],)))
    r = push(client, user, op("favorite", "insert", {"event_id": event_id}))
    assert r.status_code in (401, 403) and favorites_of(user, event_id) == 0


def test_error_text_does_not_reveal_internals(client, make_user):
    user = make_user()
    result = push_one(client, user, op("subscription", "insert", {"category_id": 987654}))
    text = result["message"]
    assert all(word not in text for word in ("SELECT", "psycopg", "Traceback", "afisha.", "constraint"))
