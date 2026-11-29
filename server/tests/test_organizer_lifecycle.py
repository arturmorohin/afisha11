"""Организатор — жизненный цикл мероприятия (методы 68–74): публикация, снятие, отмена с возвратами, корзина, окончательное удаление.
Правила UA050, UA010 и каскад отмены живут в триггерах БД; здесь проверяется, что сервер ими пользуется правильно."""
import threading
import uuid
from datetime import timedelta

import pytest

from tests.conftest import add_review, buy_ticket, call, db, notifications_of, scalar
from tests.helpers import buy, errors_of, event_row, place, pay, setting, stock, ticket_body
from tests.test_organizer_events import admin, create, make_published, org, other, venue  # noqa: F401  (общие фикстуры)


def audit_actions(event_id):
    rows = db(lambda c: c.exec_driver_sql("SELECT action, user_id, severity FROM audit_log WHERE entity_type = 'event' AND entity_id = %s ORDER BY id", (event_id,)).fetchall())
    return [(a, u, s) for a, u, s in rows]


def subscribe(client, user, **target):
    r = call(client, "POST", "/me/subscriptions", user, json=target)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------- публикация (69)

def test_publish_sets_status_and_notifies_subscribers_once(client, org, venue, make_user, make_ticket_type):
    follower, muted, quiet, lurker = make_user(), make_user(), make_user(), make_user()
    subscribe(client, follower, venue_id=venue["id"])
    subscribe(client, muted, venue_id=venue["id"], notify_in_app=False)
    subscribe(client, quiet, venue_id=venue["id"])
    assert call(client, "PATCH", "/me", quiet, json={"notification_prefs": {"new_event": False}}).status_code == 200
    subscribe(client, org, venue_id=venue["id"])                     # организатор сам на себя не подписывается через рассылку
    event = create(client, org, venue, title="Открытие сезона")
    make_ticket_type(event["id"], quantity_total=10)

    r = call(client, "POST", "/organizer/events/%d/publish" % event["id"], org)
    assert r.status_code == 200, r.text
    published = r.json()
    assert published["status"] == "published" and published["published_at"] and r.headers["etag"] == published["etag"]
    assert published["actions"]["can_publish"] is False and published["actions"]["can_unpublish"] is True and published["publish_blockers"] == []
    (title, body, event_id, _), = notifications_of(follower["id"], "new_event")
    assert event_id == event["id"] and "Открытие сезона" in title
    for user in (muted, quiet, lurker, org):
        assert notifications_of(user["id"], "new_event") == []

    again = call(client, "POST", "/organizer/events/%d/publish" % event["id"], org)
    assert again.status_code == 200 and again.json()["published_at"] == published["published_at"]
    assert len(notifications_of(follower["id"], "new_event")) == 1          # повтор подписчикам второй раз не пишет
    assert [a for a, *_ in audit_actions(event["id"])][-1] == "status_change"
    assert audit_actions(event["id"])[-1][1] == org["id"]                   # журнал знает, кто опубликовал


def test_publish_requires_ready_venue(client, org, make_venue):
    closed = make_venue(is_ready=False)
    event = create(client, org, closed)
    r = call(client, "POST", "/organizer/events/%d/publish" % event["id"], org)
    assert r.status_code == 409 and r.json()["code"] == "UA005" and closed["name"] in r.json()["detail"]
    assert event_row(event["id"])["status"] == "draft"
    db(lambda c: c.exec_driver_sql("UPDATE venue SET is_ready = true WHERE id = %s", (closed["id"],)))
    assert call(client, "POST", "/organizer/events/%d/publish" % event["id"], org).status_code == 200


def test_publish_rechecks_fields_and_reports_everything(client, org, venue, make_event, make_ticket_type):
    stale = make_event(org["id"], venue["id"], status="draft", start_in_hours=-3, duration_hours=1)
    make_ticket_type(stale, quantity_total=60)
    db(lambda c: c.exec_driver_sql("UPDATE venue SET capacity = 40 WHERE id = %s", (venue["id"],)))
    r = call(client, "POST", "/organizer/events/%d/publish" % stale, org)
    assert errors_of(r) == {"start_at": "Начало должно быть в будущем", "ticket_types": "Билетов в продаже (60) больше вместимости площадки (40)"}
    assert event_row(stale)["status"] == "draft" and event_row(stale)["published_at"] is None


def test_publish_with_deleted_venue_is_rejected(client, org, make_venue):
    gone = make_venue()
    event = create(client, org, gone)
    db(lambda c: c.exec_driver_sql("UPDATE venue SET deleted_at = now() WHERE id = %s", (gone["id"],)))
    assert errors_of(call(client, "POST", "/organizer/events/%d/publish" % event["id"], org))["venue_id"] == "Площадка удалена из справочника: выберите другую"


def test_publish_of_cancelled_and_finished_is_refused_by_the_database(client, org, venue, make_event):
    for status, hours in (("cancelled", 100), ("finished", -10)):
        event = make_event(org["id"], venue["id"], status=status, start_in_hours=hours)
        r = call(client, "POST", "/organizer/events/%d/publish" % event, org)
        assert r.status_code == 409 and r.json()["code"] == "UA010", (status, r.text)
        assert event_row(event)["status"] == status
        assert call(client, "POST", "/organizer/events/%d/unpublish" % event, org).status_code == 409


def test_publish_of_trashed_event_is_refused(client, org, venue):
    event = create(client, org, venue)
    call(client, "DELETE", "/organizer/events/%d" % event["id"], org)
    for action in ("publish", "unpublish", "cancel"):
        r = call(client, "POST", "/organizer/events/%d/%s" % (event["id"], action), org)
        assert r.status_code == 409 and r.json()["code"] == "event_in_trash", action


# ---------------------------------------------------------------- снятие с публикации (70)

def test_unpublish_returns_to_draft_and_is_idempotent(client, org, venue, make_ticket_type):
    event, _ = make_published(client, org, venue, make_ticket_type)
    # Известное старое время позволяет проверить повторную публикацию без ожидания часов.
    db(lambda c: c.exec_driver_sql("UPDATE event SET published_at = now() - interval '1 day' WHERE id = %s", (event["id"],)))
    previous = call(client, "GET", "/organizer/events/%d" % event["id"], org).json()["published_at"]
    r = call(client, "POST", "/organizer/events/%d/unpublish" % event["id"], org)
    assert r.status_code == 200 and r.json()["status"] == "draft" and r.json()["published_at"] == previous
    assert r.json()["actions"]["can_publish"] is True
    again = call(client, "POST", "/organizer/events/%d/unpublish" % event["id"], org)
    assert again.status_code == 200 and again.json()["status"] == "draft" and again.json()["published_at"] == previous
    republished = call(client, "POST", "/organizer/events/%d/publish" % event["id"], org)
    assert republished.status_code == 200 and republished.json()["status"] == "published"
    assert republished.json()["published_at"] != previous
    assert scalar("SELECT published_at > now() - interval '1 minute' FROM event WHERE id = %s", event["id"])


def test_unpublish_is_blocked_by_active_orders_until_they_are_gone(client, org, venue, make_user, make_ticket_type):
    event, types = make_published(client, org, venue, make_ticket_type)
    paid_buyer, waiting_buyer = make_user(), make_user()
    paid = buy(client, paid_buyer, (types["Стандарт"], 1))
    waiting = place(client, waiting_buyer, (types["Стандарт"], 2)).json()
    r = call(client, "POST", "/organizer/events/%d/unpublish" % event["id"], org)
    assert r.status_code == 409 and r.json()["code"] == "UA050"
    assert "новых: 1" in r.json()["detail"] and "оплаченных: 1" in r.json()["detail"] and "отмените мероприятие" in r.json()["detail"]
    assert event_row(event["id"])["status"] == "published"
    assert call(client, "GET", "/organizer/events/%d" % event["id"], org).json()["actions"]["can_unpublish"] is False
    assert call(client, "POST", "/orders/%d/cancel" % waiting["id"], waiting_buyer).status_code == 200
    assert call(client, "POST", "/organizer/events/%d/unpublish" % event["id"], org).status_code == 409    # оплаченный заказ остался
    assert call(client, "POST", "/orders/%d/cancel" % paid["id"], paid_buyer).status_code == 200            # возврат
    assert call(client, "POST", "/organizer/events/%d/unpublish" % event["id"], org).json()["status"] == "draft"


# ---------------------------------------------------------------- отмена (71)

def test_cancel_runs_the_cascade_and_reports_numbers(client, org, venue, make_user, make_ticket_type):
    event, types = make_published(client, org, venue, make_ticket_type, Стандарт=(1000, 10), VIP=(2000, 5))
    paid_buyer, waiting_buyer, quitter = make_user(), make_user(), make_user()
    paid = buy(client, paid_buyer, (types["Стандарт"], 2), (types["VIP"], 1))
    waiting = place(client, waiting_buyer, (types["Стандарт"], 3)).json()
    gone = place(client, quitter, (types["VIP"], 1)).json()
    assert call(client, "POST", "/orders/%d/cancel" % gone["id"], quitter).status_code == 200
    assert (stock(types["Стандарт"]), stock(types["VIP"])) == (5, 4)      # VIP: 5 − 1 оплачен; резерв отказавшегося вернулся
    assert len(paid["tickets"]) == 3

    r = call(client, "POST", "/organizer/events/%d/cancel" % event["id"], org)
    assert r.status_code == 200, r.text
    result = r.json()
    assert (result["orders_cancelled"], result["orders_refunded"], result["refund_amount"], result["tickets_voided"]) == (1, 1, "4000.00", 3)
    assert result["event"]["status"] == "cancelled" and result["event"]["actions"]["can_edit"] is False
    statuses = {o: scalar("SELECT status::text FROM order_header WHERE id = %s", o) for o in (paid["id"], waiting["id"], gone["id"])}
    assert statuses == {paid["id"]: "refunded", waiting["id"]: "cancelled", gone["id"]: "cancelled"}
    assert scalar("SELECT cancel_reason FROM order_header WHERE id = %s", paid["id"]) == "event_cancelled"
    assert scalar("SELECT cancel_reason FROM order_header WHERE id = %s", gone["id"]) != "event_cancelled"      # прежняя отмена не тронута
    assert (stock(types["Стандарт"]), stock(types["VIP"])) == (10, 5)
    assert scalar("""SELECT count(*) FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id WHERE oi.order_id = %s AND t.status = 'valid'""", paid["id"]) == 0
    assert len(notifications_of(paid_buyer["id"], "event_cancelled")) == 1 and len(notifications_of(waiting_buyer["id"], "event_cancelled")) == 1
    assert notifications_of(quitter["id"], "event_cancelled") == []

    again = call(client, "POST", "/organizer/events/%d/cancel" % event["id"], org)
    assert again.status_code == 200 and (again.json()["orders_cancelled"], again.json()["orders_refunded"], again.json()["tickets_voided"]) == (0, 0, 0)
    assert len(notifications_of(paid_buyer["id"], "event_cancelled")) == 1
    refused = place(client, make_user(), (types["Стандарт"], 1))
    assert refused.status_code >= 400 and refused.json()["code"] == "UA002"


def test_cancel_draft_is_allowed_and_finished_is_not(client, org, venue, make_event):
    draft = create(client, org, venue)
    r = call(client, "POST", "/organizer/events/%d/cancel" % draft["id"], org)
    assert r.status_code == 200 and r.json()["event"]["status"] == "cancelled" and r.json()["refund_amount"] == "0.00"
    finished = make_event(org["id"], venue["id"], status="finished", start_in_hours=-10)
    refused = call(client, "POST", "/organizer/events/%d/cancel" % finished, org)
    assert refused.status_code == 409 and refused.json()["code"] == "UA010" and event_row(finished)["status"] == "finished"


def test_cancel_and_payment_race_never_leaves_a_paid_order(client, org, venue, make_user, make_ticket_type):
    """Покупатель оплачивает ровно в тот момент, когда организатор отменяет мероприятие: порядок любой, итог один —
    заказ возвращён или отменён, остатки на месте, оплаченных заказов у отменённого мероприятия нет."""
    for _ in range(6):
        event, types = make_published(client, org, venue, make_ticket_type)
        buyer = make_user()
        order = place(client, buyer, (types["Стандарт"], 2)).json()
        gate = threading.Barrier(2)
        out = {}

        def do_pay():
            gate.wait()
            out["pay"] = pay(client, buyer, order["id"])

        def do_cancel():
            gate.wait()
            out["cancel"] = call(client, "POST", "/organizer/events/%d/cancel" % event["id"], org)

        threads = [threading.Thread(target=do_pay), threading.Thread(target=do_cancel)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert out["cancel"].status_code == 200, out["cancel"].text
        assert out["pay"].status_code in (200, 409), out["pay"].text
        assert scalar("SELECT status::text FROM order_header WHERE id = %s", order["id"]) in ("refunded", "cancelled")
        assert stock(types["Стандарт"]) == 10 and event_row(event["id"])["status"] == "cancelled"
        if out["pay"].status_code == 200:
            assert scalar("SELECT status::text FROM order_header WHERE id = %s", order["id"]) == "refunded"


# ---------------------------------------------------------------- корзина: удаление и восстановление (68, 73)

def test_soft_delete_and_restore_roundtrip(client, org, venue, make_ticket_type):
    event, _ = make_published(client, org, venue, make_ticket_type)
    assert call(client, "GET", "/events/%d" % event["id"]).status_code == 200
    r = call(client, "DELETE", "/organizer/events/%d" % event["id"], org)
    assert r.status_code == 200, r.text
    moved = r.json()
    assert moved["id"] == event["id"] and moved["keep_days"] == 30 and moved["deleted_at"]
    from datetime import datetime
    assert datetime.fromisoformat(moved["purge_at"]) - datetime.fromisoformat(moved["deleted_at"]) == timedelta(days=30)
    assert scalar("SELECT deleted_by FROM event WHERE id = %s", event["id"]) == org["id"]
    assert event["id"] not in [e["id"] for e in call(client, "GET", "/organizer/events", org).json()["items"]]
    assert call(client, "GET", "/events/%d" % event["id"]).status_code == 404            # из афиши пропало
    row = call(client, "GET", "/organizer/events/trash", org).json()["items"][0]
    assert (row["id"], row["status"], row["days_left"], row["can_restore"], row["can_purge"]) == (event["id"], "published", 30, True, False)
    assert row["deleted_by"] == org["id"] and row["venue_name"] == venue["name"] and row["orders_count"] == 0

    assert call(client, "DELETE", "/organizer/events/%d" % event["id"], org).json()["deleted_at"] == moved["deleted_at"]   # повтор ничего не меняет
    back = call(client, "POST", "/organizer/events/%d/restore" % event["id"], org)
    assert back.status_code == 200 and back.json()["status"] == "published" and back.json()["deleted_at"] is None
    assert back.json()["actions"]["can_edit"] is True and back.json()["ticket_types"]
    assert call(client, "GET", "/events/%d" % event["id"]).status_code == 200
    assert event["id"] in [e["id"] for e in call(client, "GET", "/organizer/events", org).json()["items"]]
    assert call(client, "POST", "/organizer/events/%d/restore" % event["id"], org).status_code == 200        # уже не в корзине: ничего не меняет
    kinds = [a for a, *_ in audit_actions(event["id"])]          # журнал аудита ведёт триггер БД
    assert "delete" in kinds and kinds.index("delete") < kinds.index("restore")


def test_draft_stays_draft_after_trash(client, org, venue):
    event = create(client, org, venue)
    call(client, "DELETE", "/organizer/events/%d" % event["id"], org)
    assert call(client, "POST", "/organizer/events/%d/restore" % event["id"], org).json()["status"] == "draft"


def test_delete_is_blocked_by_active_orders_but_not_by_finished_ones(client, org, venue, make_user, make_ticket_type):
    event, types = make_published(client, org, venue, make_ticket_type)
    buyer = make_user()
    buy(client, buyer, (types["Стандарт"], 1))
    place(client, make_user(), (types["Стандарт"], 1))
    r = call(client, "DELETE", "/organizer/events/%d" % event["id"], org)
    assert r.status_code == 409 and r.json()["code"] == "UA050" and "новых: 1" in r.json()["detail"] and "оплаченных: 1" in r.json()["detail"]
    assert event_row(event["id"])["deleted_at"] is None
    assert call(client, "GET", "/organizer/events/%d" % event["id"], org).json()["actions"]["can_delete"] is False
    assert call(client, "POST", "/organizer/events/%d/cancel" % event["id"], org).status_code == 200
    assert call(client, "DELETE", "/organizer/events/%d" % event["id"], org).status_code == 200       # заказы возвращены и отменены

    old, old_types = make_published(client, org, venue, make_ticket_type)
    buy_ticket(buyer["id"], old_types["Стандарт"], 1, status="completed")
    assert call(client, "DELETE", "/organizer/events/%d" % old["id"], org).status_code == 200          # завершённые заказы не мешают


def test_trash_listing_scopes_search_sort_and_days_left(client, org, other, admin, venue, make_event, make_user):
    tag = uuid.uuid4().hex[:8]
    ids = {name: make_event(org["id"], venue["id"], title="%s %s" % (name, tag), status="draft") for name in ("Альфа", "Бета", "Гамма", "Дельта")}
    foreign = make_event(other["id"], venue["id"], title="Чужое " + tag, status="draft")
    for event_id in (*ids.values(), foreign):
        assert call(client, "DELETE", "/organizer/events/%d" % event_id, org if event_id != foreign else other).status_code == 200
    # состарим удаление: 10, 29.5 и 40 суток назад
    for name, ago in (("Бета", "10 days"), ("Гамма", "29 days 12 hours"), ("Дельта", "40 days")):
        db(lambda c: c.exec_driver_sql("UPDATE event SET deleted_at = now() - CAST(%s AS interval) WHERE id = %s", (ago, ids[name])))
    mine = call(client, "GET", "/organizer/events/trash", org, params={"q": tag, "sort": "title"}).json()
    assert [e["id"] for e in mine["items"]] == [ids["Альфа"], ids["Бета"], ids["Гамма"], ids["Дельта"]] and mine["total"] == 4
    assert {e["title"].split()[0]: e["days_left"] for e in mine["items"]} == {"Альфа": 30, "Бета": 20, "Гамма": 1, "Дельта": 0}
    assert foreign not in [e["id"] for e in mine["items"]]
    newest = call(client, "GET", "/organizer/events/trash", org, params={"q": tag}).json()["items"]
    assert newest[0]["id"] == ids["Альфа"] and newest[-1]["id"] == ids["Дельта"]                     # недавние первыми
    assert [e["id"] for e in call(client, "GET", "/organizer/events/trash", org, params={"q": "бета " + tag}).json()["items"]] == [ids["Бета"]]
    assert all(e["can_purge"] is False for e in mine["items"])

    everyone = call(client, "GET", "/organizer/events/trash", admin, params={"q": tag}).json()
    assert everyone["total"] == 5 and all(e["can_purge"] is True for e in everyone["items"])
    only_other = call(client, "GET", "/organizer/events/trash", admin, params={"q": tag, "organizer_id": other["id"]}).json()
    assert [e["id"] for e in only_other["items"]] == [foreign] and only_other["items"][0]["organizer_name"]
    assert call(client, "GET", "/organizer/events/trash", org, params={"organizer_id": other["id"]}).status_code == 403
    assert call(client, "GET", "/organizer/events/trash", org, params={"sort": "venue"}).status_code == 422


def test_trash_keep_days_setting_is_used(client, org, venue, make_event):
    event = make_event(org["id"], venue["id"], status="draft")
    with setting("trash_keep_days", 7):
        moved = call(client, "DELETE", "/organizer/events/%d" % event, org).json()
        row = call(client, "GET", "/organizer/events/trash", org).json()["items"][0]
    from datetime import datetime
    assert moved["keep_days"] == 7 and datetime.fromisoformat(moved["purge_at"]) - datetime.fromisoformat(moved["deleted_at"]) == timedelta(days=7)
    assert row["id"] == event and row["days_left"] == 7


def test_event_with_orders_or_reviews_has_no_purge_date(client, org, admin, venue, make_user, make_ticket_type):
    buyer = make_user()
    sold, sold_types = make_published(client, org, venue, make_ticket_type)
    buy_ticket(buyer["id"], sold_types["Стандарт"], 2, status="completed")
    reviewed, reviewed_types = make_published(client, org, venue, make_ticket_type)
    buy_ticket(buyer["id"], reviewed_types["Стандарт"], 1, status="completed")
    db(lambda c: c.exec_driver_sql("UPDATE event SET start_at = now() - interval '5 hours', end_at = now() - interval '2 hours' WHERE id = %s", (reviewed["id"],)))
    add_review(buyer["id"], reviewed["id"])
    for event in (sold, reviewed):
        r = call(client, "DELETE", "/organizer/events/%d" % event["id"], org)
        assert r.status_code == 200 and r.json()["purge_at"] is None, r.text
    rows = {e["id"]: e for e in call(client, "GET", "/organizer/events/trash", admin, params={"organizer_id": org["id"]}).json()["items"]}
    assert (rows[sold["id"]]["orders_count"], rows[sold["id"]]["reviews_count"]) == (1, 0)
    assert (rows[reviewed["id"]]["orders_count"], rows[reviewed["id"]]["reviews_count"]) == (1, 1)
    for event in (sold, reviewed):
        assert rows[event["id"]]["purge_at"] is None and rows[event["id"]]["days_left"] is None and rows[event["id"]]["can_purge"] is False


def test_action_flags_follow_the_state(client, org, admin, venue, make_event, make_user, make_ticket_type):
    def flags(event_id, user=org):
        return call(client, "GET", "/organizer/events/%d" % event_id, user).json()["actions"]
    keys = ("can_edit", "can_publish", "can_unpublish", "can_cancel", "can_delete", "can_restore", "can_purge")
    pick = lambda f: tuple(k for k in keys if f[k])

    draft = make_event(org["id"], venue["id"], status="draft")
    assert pick(flags(draft)) == ("can_edit", "can_publish", "can_cancel", "can_delete")
    live, types = make_published(client, org, venue, make_ticket_type)
    assert pick(flags(live["id"])) == ("can_edit", "can_unpublish", "can_cancel", "can_delete")
    buy(client, make_user(), (types["Стандарт"], 1))
    assert pick(flags(live["id"])) == ("can_edit", "can_cancel")
    cancelled = make_event(org["id"], venue["id"], status="cancelled")
    assert pick(flags(cancelled)) == ("can_delete",)
    finished = make_event(org["id"], venue["id"], status="finished", start_in_hours=-10)
    assert pick(flags(finished)) == ("can_delete",)
    call(client, "DELETE", "/organizer/events/%d" % draft, org)
    assert pick(flags(draft)) == ("can_restore",) and pick(flags(draft, admin)) == ("can_restore", "can_purge")


# ---------------------------------------------------------------- окончательное удаление (74)

def test_purge_rules(client, org, admin, venue, make_user, make_ticket_type):
    event = create(client, org, venue, interest_ids=[1, 2], ticket_types=[ticket_body(name="Партер")])
    ticket_type_id = event["ticket_types"][0]["id"]
    # организатору окончательное удаление недоступно даже для своего мероприятия из корзины
    call(client, "DELETE", "/organizer/events/%d" % event["id"], org)
    assert call(client, "DELETE", "/organizer/events/%d/purge" % event["id"], org).status_code == 403
    # администратору — только из корзины
    live = create(client, org, venue)
    r = call(client, "DELETE", "/organizer/events/%d/purge" % live["id"], admin)
    assert r.status_code == 409 and r.json()["code"] == "event_not_in_trash"
    assert call(client, "DELETE", "/organizer/events/987654321/purge", admin).status_code == 404
    # чистое мероприятие уходит вместе с типами билетов и интересами
    assert call(client, "DELETE", "/organizer/events/%d/purge" % event["id"], admin).status_code == 204
    assert event_row(event["id"]) is None
    assert scalar("SELECT count(*) FROM ticket_type WHERE id = %s", ticket_type_id) == 0
    assert scalar("SELECT count(*) FROM event_interest WHERE event_id = %s", event["id"]) == 0
    assert call(client, "GET", "/organizer/events/%d" % event["id"], admin).status_code == 404
    assert ("delete", admin["id"], "warning") in audit_actions(event["id"])


def test_purge_is_refused_with_orders_or_reviews(client, org, admin, venue, make_user, make_ticket_type):
    buyer = make_user()
    with_order, types = make_published(client, org, venue, make_ticket_type)
    buy_ticket(buyer["id"], types["Стандарт"], 1, status="completed")
    call(client, "DELETE", "/organizer/events/%d" % with_order["id"], org)
    r = call(client, "DELETE", "/organizer/events/%d/purge" % with_order["id"], admin)
    assert r.status_code == 409 and r.json()["code"] == "has_references" and r.json()["references"] == {"orders": 1, "reviews": 0}
    assert "заказы (1)" in r.json()["detail"] and event_row(with_order["id"]) is not None

    with_review, review_types = make_published(client, org, venue, make_ticket_type)
    buy_ticket(buyer["id"], review_types["Стандарт"], 1, status="completed")
    db(lambda c: c.exec_driver_sql("UPDATE event SET start_at = now() - interval '5 hours', end_at = now() - interval '2 hours' WHERE id = %s", (with_review["id"],)))
    add_review(buyer["id"], with_review["id"])
    db(lambda c: c.exec_driver_sql("DELETE FROM order_item WHERE ticket_type_id = %s", (review_types["Стандарт"],)))     # остаётся только отзыв
    call(client, "DELETE", "/organizer/events/%d" % with_review["id"], org)
    r = call(client, "DELETE", "/organizer/events/%d/purge" % with_review["id"], admin)
    assert r.status_code == 409 and r.json()["references"] == {"orders": 0, "reviews": 1} and "отзывы (1)" in r.json()["detail"]
    db(lambda c: c.exec_driver_sql("UPDATE review SET deleted_at = now() WHERE event_id = %s", (with_review["id"],)))
    again = call(client, "DELETE", "/organizer/events/%d/purge" % with_review["id"], admin)
    assert again.status_code == 409 and again.json()["references"]["reviews"] == 1      # удалённый автором отзыв тоже держит ссылку


def test_purge_keeps_notifications_without_event_link(client, org, admin, venue, make_user, make_ticket_type):
    follower = make_user()
    subscribe(client, follower, venue_id=venue["id"])
    event, _ = make_published(client, org, venue, make_ticket_type)
    assert len(notifications_of(follower["id"], "new_event")) == 1
    call(client, "DELETE", "/organizer/events/%d" % event["id"], org)
    assert call(client, "DELETE", "/organizer/events/%d/purge" % event["id"], admin).status_code == 204
    assert scalar("SELECT count(*) FROM notification WHERE user_id = %s AND notification_type = 'new_event' AND event_id IS NULL", follower["id"]) == 1
