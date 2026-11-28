"""Офлайн-очередь клиента: приём пачки (метод 136) и статусы своих операций (метод 138) — ОФЛ-03, ОФЛ-05, БП-32, ПТ-32.

Здесь проверяется то, что общее для всех сущностей: идемпотентность по client_uuid, независимость операций друг от друга,
проверка запроса, часы клиента, сбои сервера. Правила по каждой сущности — в test_sync_personal.py и test_sync_shared.py."""
import uuid

import pytest

from app.core.errors import ApiError
from app.services import sync_apply
from tests.conftest import call, db, uniq
from tests.helpers import errors_of
from tests.sync_support import count, moment, op, push, push_one, stored


@pytest.fixture()
def event_id(make_user, make_venue, make_event):
    organizer = make_user("organizer")
    return make_event(organizer["id"], make_venue()["id"])


def is_favorite(user, event):
    return count("SELECT count(*) FROM favorite WHERE user_id = %s AND event_id = %s", user["id"], event) == 1


# ---------------------------------------------------------------- запрос

def test_guest_is_refused(client):
    r = call(client, "POST", "/sync/push", None, json={"operations": [op("favorite", "insert", {"event_id": 1})]})
    assert r.status_code == 401
    assert call(client, "GET", "/sync/operations").status_code == 401


def test_request_is_validated(client, make_user):
    user = make_user()
    good = op("favorite", "insert", {"event_id": 1})
    cases = {
        "operations": {"operations": []},
        "operations.0.entity_type": {"operations": [{**good, "entity_type": "order"}]},
        "operations.0.operation": {"operations": [{**good, "operation": "upsert"}]},
        "operations.0.entity_id": {"operations": [{**good, "entity_id": 0}]},
        "operations.0.client_updated_at": {"operations": [{k: v for k, v in good.items() if k != "client_updated_at"}]},
        "operations.0.client_uuid": {"operations": [{**good, "client_uuid": "не-uuid"}]},
        "operations.0.extra": {"operations": [{**good, "extra": 1}]},
        "operations.0.payload": {"operations": [{**good, "payload": {"event_id": "я" * 70000}}]},
    }
    for field, body in cases.items():
        r = call(client, "POST", "/sync/push", user, json=body)
        assert field in errors_of(r), (field, r.text)
    r = call(client, "POST", "/sync/push", user, json={"operations": [good for _ in range(2)]})          # один uuid дважды в пачке
    assert "operations" in errors_of(r)
    r = call(client, "POST", "/sync/push", user, json={"operations": [op("favorite", "insert", {"event_id": 1}) for _ in range(201)]})
    assert "operations" in errors_of(r)
    r = call(client, "POST", "/sync/push", user, json={"device_id": "x" * 65, "operations": [good]})
    assert "device_id" in errors_of(r)
    assert count("SELECT count(*) FROM sync_operation WHERE user_id = %s", user["id"]) == 0       # ничего не записано


def test_batch_size_is_limited(client, make_user):
    """Размер запроса ограничивает общий предел сервера (2 МБ): большая пачка отклоняется до разбора, ничего не записывается."""
    user = make_user()
    big = {"text": "a" * 30000}
    r = call(client, "POST", "/sync/push", user, json={"operations": [op("profile", "update", big) for _ in range(100)]})
    assert r.status_code == 413 and r.json()["code"] == "payload_too_large"
    assert count("SELECT count(*) FROM sync_operation WHERE user_id = %s", user["id"]) == 0


def test_time_without_zone_means_utc(client, make_user, event_id):
    user = make_user()
    item = op("favorite", "insert", {"event_id": event_id}, when="2026-03-01T10:00:00")
    assert push_one(client, user, item)["status"] == "applied"
    assert str(stored(item["client_uuid"])["client_updated_at"]) == "2026-03-01 10:00:00+00:00"


def test_results_follow_request_order_and_summary(client, make_user, event_id):
    user = make_user()
    items = [op("favorite", "insert", {"event_id": event_id}), op("favorite", "insert", {"event_id": 987654321}),
             op("favorite", "delete", {"event_id": event_id}, ago=-1)]
    body = push(client, user, *items).json()
    assert [r["client_uuid"] for r in body["results"]] == [i["client_uuid"] for i in items]
    assert [r["status"] for r in body["results"]] == ["applied", "failed", "applied"]
    assert body["summary"] == {"applied": 2, "conflict": 0, "failed": 1, "pending": 0, "discarded": 0, "duplicates": 0}
    assert all(r["operation_id"] for r in body["results"]) and body["server_time"]
    assert not is_favorite(user, event_id)                  # последняя операция пачки — удаление


# ---------------------------------------------------------------- идемпотентность (ОФЛ-05, БП-32, ПТ-32)

def test_resending_the_same_batch_applies_it_once(client, make_user, event_id):
    user = make_user()
    items = [op("favorite", "insert", {"event_id": event_id}), op("subscription", "insert", {"category_id": 2})]
    first = push(client, user, *items).json()
    second = push(client, user, *items).json()
    assert [r["duplicate"] for r in first["results"]] == [False, False]
    assert [r["duplicate"] for r in second["results"]] == [True, True]
    for a, b in zip(first["results"], second["results"]):
        assert (a["operation_id"], a["status"], a["entity_id"]) == (b["operation_id"], b["status"], b["entity_id"])
    assert second["summary"]["duplicates"] == 2 and second["summary"]["applied"] == 2
    assert count("SELECT count(*) FROM sync_operation WHERE user_id = %s", user["id"]) == 2            # записей не прибавилось
    assert count("SELECT count(*) FROM favorite WHERE user_id = %s", user["id"]) == 1
    assert count("SELECT count(*) FROM subscription WHERE user_id = %s", user["id"]) == 1


def test_resending_does_not_undo_later_changes(client, make_user, event_id):
    """Повтор старой операции не «переприменяется»: удалённое после неё избранное не возвращается."""
    user = make_user()
    add = op("favorite", "insert", {"event_id": event_id}, ago=10)
    assert push_one(client, user, add)["status"] == "applied"
    assert push_one(client, user, op("favorite", "delete", {"event_id": event_id}, ago=5))["status"] == "applied"
    again = push_one(client, user, add)
    assert again["duplicate"] is True and again["status"] == "applied"
    assert not is_favorite(user, event_id)


def test_failed_operation_is_remembered_too(client, make_user):
    user = make_user()
    item = op("favorite", "insert", {"event_id": 987654321})
    first = push_one(client, user, item)
    again = push_one(client, user, item)
    assert (first["status"], again["status"], again["duplicate"]) == ("failed", "failed", True)
    assert again["message"] == first["message"] and again["operation_id"] == first["operation_id"]


def test_uuid_of_another_user_is_refused_without_a_record(client, make_user, event_id):
    owner, other = make_user(), make_user()
    item = op("favorite", "insert", {"event_id": event_id})
    assert push_one(client, owner, item)["status"] == "applied"
    result = push_one(client, other, item)
    assert result["status"] == "failed" and result["operation_id"] is None and result["duplicate"] is False
    assert "client_uuid" in result["message"]
    assert stored(item["client_uuid"])["user_id"] == owner["id"]                  # запись по-прежнему принадлежит первому
    assert not is_favorite(other, event_id)
    assert count("SELECT count(*) FROM sync_operation WHERE user_id = %s", other["id"]) == 0


def test_same_uuid_with_other_content_is_refused(client, make_user, event_id, make_event, make_venue):
    user = make_user()
    item = op("favorite", "insert", {"event_id": event_id})
    assert push_one(client, user, item)["status"] == "applied"
    other_event = make_event(make_user("organizer")["id"], make_venue()["id"])
    changed = {**item, "payload": {"event_id": other_event}}
    result = push_one(client, user, changed)
    assert result["status"] == "failed" and "другой операции" in result["message"] and result["operation_id"] is None
    assert not is_favorite(user, other_event)
    assert stored(item["client_uuid"])["payload"] == {"event_id": event_id}                # запись не тронута
    assert push_one(client, user, {**item, "operation": "delete"})["status"] == "failed"
    assert is_favorite(user, event_id)


def test_entity_id_of_a_created_object_is_not_part_of_the_comparison(client, make_user):
    """У создающей операции клиент не знает номер: повтор без entity_id должен найти запись, где номер уже проставлен."""
    user = make_user()
    item = op("subscription", "insert", {"category_id": 3})
    first = push_one(client, user, item)
    assert first["status"] == "applied" and first["entity_id"]
    again = push_one(client, user, item)
    assert again["duplicate"] is True and again["entity_id"] == first["entity_id"]


# ---------------------------------------------------------------- независимость операций

def test_one_bad_operation_does_not_stop_the_others(client, make_user, event_id):
    user = make_user()
    items = [op("favorite", "insert", {"event_id": event_id}), op("favorite", "insert", {"event_id": 987654321}),
             op("subscription", "insert", {"category_id": 1}), op("favorite", "insert", {"event_id": "восемь"})]
    results = push(client, user, *items).json()["results"]
    assert [r["status"] for r in results] == ["applied", "failed", "applied", "failed"]
    assert "Мероприятие не найдено" in results[1]["message"] and "event_id" in results[3]["message"]
    assert is_favorite(user, event_id) and count("SELECT count(*) FROM subscription WHERE user_id = %s", user["id"]) == 1
    failed = stored(items[1]["client_uuid"])
    assert failed["status"] == "failed" and failed["error_message"] == results[1]["message"] and failed["processed_at"] is not None


def test_failed_operation_leaves_no_traces_of_its_changes(client, make_user, make_venue):
    """Операция, упавшая посреди работы, откатывается целиком (savepoint), а её запись в очереди остаётся."""
    organizer = make_user("organizer")
    venue = make_venue(capacity=50)
    body = {"title": uniq("Вечер джаза "), "description": "Живой концерт джазового квартета: классика и авторские композиции.",
            "category_id": 1, "venue_id": venue["id"], "start_at": moment(-60 * 24 * 10), "end_at": moment(-60 * 24 * 10 - 180),
            "ticket_types": [{"name": "Стандарт", "price": "500.00", "quantity_total": 500, "max_per_order": 6}]}
    result = push_one(client, organizer, op("event", "insert", body))
    assert result["status"] == "failed" and "вместимост" in result["message"]
    assert count("SELECT count(*) FROM event WHERE title = %s", body["title"]) == 0
    assert count("SELECT count(*) FROM sync_operation WHERE user_id = %s", organizer["id"]) == 1


def test_unsupported_combinations_fail_with_a_message(client, make_user, event_id):
    user = make_user()
    for entity, operation, payload in (("favorite", "update", {"event_id": event_id}), ("recommendation", "insert", {"event_id": event_id}),
                                       ("profile", "insert", {"full_name": "Имя"}), ("profile", "delete", {}),
                                       ("user_interest", "insert", {})):
        result = push_one(client, user, op(entity, operation, payload))
        if (entity, operation) == ("user_interest", "insert"):
            assert result["status"] == "failed"                                     # поддерживается, но поля не заполнены
        else:
            assert result["status"] == "failed" and "не поддерживается" in result["message"], (entity, operation, result)


# ---------------------------------------------------------------- часы клиента

def test_time_from_the_future_is_refused(client, make_user, event_id):
    user = make_user()
    item = op("favorite", "insert", {"event_id": event_id}, ago=-60)                       # на час вперёд
    result = push_one(client, user, item)
    assert result["status"] == "failed" and "опережает" in result["message"]
    assert not is_favorite(user, event_id)
    soon = op("favorite", "insert", {"event_id": event_id}, ago=-4)                        # 4 минуты вперёд — допустимо
    assert push_one(client, user, soon)["status"] == "applied" and is_favorite(user, event_id)


# ---------------------------------------------------------------- сбои сервера

def test_server_failure_is_not_hidden_and_the_batch_can_be_resent(client, make_user, event_id, monkeypatch):
    """503 посреди пачки не превращается в статус failed: уже принятые операции остаются, пачка повторяется целиком, принятые
    возвращаются как повторные, а прерванная применяется."""
    user = make_user()
    first = op("subscription", "insert", {"category_id": 1})
    second = op("favorite", "insert", {"event_id": event_id})
    original = sync_apply.HANDLERS[("favorite", "insert")]

    def busy(conn, actor, operation, force):
        raise ApiError(503, "db_unavailable", "Сервис недоступен", "База данных временно недоступна")

    monkeypatch.setitem(sync_apply.HANDLERS, ("favorite", "insert"), busy)
    r = push(client, user, first, second)
    assert r.status_code == 503
    assert stored(first["client_uuid"])["status"] == "applied"                         # первая принята и осталась
    assert stored(second["client_uuid"]) is None                                       # прерванная не записана: откат её транзакции
    monkeypatch.setitem(sync_apply.HANDLERS, ("favorite", "insert"), original)
    again = push(client, user, first, second).json()
    assert [r["duplicate"] for r in again["results"]] == [True, False]
    assert [r["status"] for r in again["results"]] == ["applied", "applied"]
    assert is_favorite(user, event_id)


def test_unexpected_error_fails_only_that_operation(client, make_user, event_id, monkeypatch):
    user = make_user()

    def broken(conn, actor, operation, force):
        raise RuntimeError("внутренняя деталь, которой не должно быть в ответе")

    monkeypatch.setitem(sync_apply.HANDLERS, ("recommendation", "delete"), broken)
    items = [op("recommendation", "delete", {"event_id": event_id}), op("favorite", "insert", {"event_id": event_id})]
    results = push(client, user, *items).json()["results"]
    assert [r["status"] for r in results] == ["failed", "applied"]
    assert "внутренней ошибки" in results[0]["message"] and "внутренняя деталь" not in results[0]["message"]


def test_push_is_written_to_the_audit_log(client, make_user, event_id):
    user = make_user()
    push(client, user, op("favorite", "insert", {"event_id": event_id}), op("favorite", "insert", {"event_id": 987654321}), device="WS-AUDIT")
    row = db(lambda c: c.exec_driver_sql("""SELECT new_values FROM audit_log WHERE user_id = %s AND action = 'sync' AND entity_type = 'sync_operation'
                                            ORDER BY id DESC LIMIT 1""", (user["id"],)).fetchone())
    assert row is not None
    assert row[0]["device_id"] == "WS-AUDIT" and row[0]["operations"] == 2 and row[0]["applied"] == 1 and row[0]["failed"] == 1


# ---------------------------------------------------------------- мои операции (метод 138)

def test_my_operations_lists_only_own_with_counts(client, make_user, event_id):
    me, other = make_user(), make_user()
    push(client, me, op("favorite", "insert", {"event_id": event_id}, ago=3), op("favorite", "insert", {"event_id": 987654321}, ago=2),
         op("subscription", "insert", {"category_id": 1}, ago=1))
    push(client, other, op("favorite", "insert", {"event_id": event_id}))
    body = call(client, "GET", "/sync/operations", me).json()
    assert body["total"] == 3 and [i["entity_type"] for i in body["items"]] == ["subscription", "favorite", "favorite"]    # новые первыми
    assert body["counts"] == {"pending": 0, "conflict": 0, "failed": 1}
    item = body["items"][1]
    assert item["status"] == "failed" and item["error_message"] and item["payload"] == {"event_id": 987654321}
    assert item["client_uuid"] and item["processed_at"] and item["device_id"] == "WS-TEST"
    assert call(client, "GET", "/sync/operations", other).json()["total"] == 1


def test_my_operations_filters_sorting_and_pages(client, make_user, event_id):
    user = make_user()
    items = [op("favorite", "insert", {"event_id": event_id}, ago=10), op("favorite", "insert", {"event_id": 987654321}, ago=9),
             op("subscription", "insert", {"category_id": 1}, ago=8), op("subscription", "insert", {"category_id": 987654}, ago=7)]
    push(client, user, *items)
    listing = lambda **q: call(client, "GET", "/sync/operations", user, params=q).json()
    assert listing(status="failed")["total"] == 2 and listing(status="applied")["total"] == 2
    assert listing(status="failed,applied")["total"] == 4
    assert listing(entity_type="subscription")["total"] == 2
    assert listing(status="failed", entity_type="favorite")["total"] == 1
    assert [i["client_uuid"] for i in listing(sort="client_updated_at")["items"]] == [i["client_uuid"] for i in items]
    assert [i["client_uuid"] for i in listing(sort="-client_updated_at")["items"]] == [i["client_uuid"] for i in reversed(items)]
    page = listing(page=2, page_size=3)
    assert page["total"] == 4 and page["pages"] == 2 and len(page["items"]) == 1
    assert listing(status="failed")["counts"]["failed"] == 2                          # счётчики не зависят от фильтров
    assert call(client, "GET", "/sync/operations", user, params={"status": "done"}).status_code == 422
    assert call(client, "GET", "/sync/operations", user, params={"entity_type": "order"}).status_code == 422
    assert call(client, "GET", "/sync/operations", user, params={"sort": "payload"}).status_code == 422


def test_client_uuid_is_unique_in_the_database(client, make_user):
    user = make_user()
    key = str(uuid.uuid4())
    db(lambda c: c.exec_driver_sql("INSERT INTO sync_operation (user_id, client_uuid, entity_type, operation, payload, client_updated_at) "
                                   "VALUES (%s, %s, 'favorite', 'insert', '{}', now())", (user["id"], key)))
    with pytest.raises(Exception) as caught:
        db(lambda c: c.exec_driver_sql("INSERT INTO sync_operation (user_id, client_uuid, entity_type, operation, payload, client_updated_at) "
                                       "VALUES (%s, %s, 'favorite', 'insert', '{}', now())", (user["id"], key)))
    assert "uniq_sync_operation_client_uuid" in str(caught.value)
