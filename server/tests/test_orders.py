"""Заказы и билеты (методы 50–57): резерв остатков, оплата через шлюз-заглушку, отмена и возврат, истечение резерва,
идемпотентность, параллельные покупки и проход по билету."""
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services import orders
from tests.conftest import API, buy_ticket, call, db, notifications_of, scalar
from tests.helpers import setting

CODE_RE = re.compile(r"^[0-9A-F]{16}$")


def items(*pairs):
    return {"items": [{"ticket_type_id": t, "quantity": q} for t, q in pairs]}


def place(client, user, *pairs, **kw):
    return call(client, "POST", "/orders", user, json=items(*pairs), **kw)


def pay(client, user, order_id, token="tok_test_ok", method="card", **kw):
    return call(client, "POST", "/orders/%d/pay" % order_id, user, json={"method": method, "gateway_token": token}, **kw)


def stock(ticket_type_id):
    return db(lambda c: c.exec_driver_sql("SELECT quantity_available FROM ticket_type WHERE id = %s", (ticket_type_id,)).fetchone()[0])


def order_status(order_id):
    return scalar("SELECT status::text FROM order_header WHERE id = %s", order_id)


@pytest.fixture()
def shop(make_user, make_venue, make_event, make_ticket_type):
    """Организатор, площадка, опубликованное мероприятие через неделю и два типа билетов: «Стандарт» и VIP."""
    org = make_user("organizer")
    venue = make_venue()
    event = make_event(org["id"], venue["id"], title="Вечер джаза " + uuid.uuid4().hex[:6], start_in_hours=24 * 7)
    standard = make_ticket_type(event, "Стандарт", price=1500, quantity_total=10, max_per_order=6)
    vip = make_ticket_type(event, "VIP", price=3000, quantity_total=4, max_per_order=2)
    return {"org": org, "venue": venue, "event": event, "standard": standard, "vip": vip}


# ---------------------------------------------------------------- доступ

@pytest.mark.parametrize("method,path", [
    ("POST", "/orders"), ("GET", "/orders"), ("GET", "/orders/1"), ("POST", "/orders/1/pay"), ("POST", "/orders/1/cancel"),
    ("GET", "/tickets"), ("GET", "/tickets/1"), ("POST", "/organizer/tickets/scan"),
])
def test_order_methods_require_login(client, method, path):
    r = client.request(method, API + path)
    assert r.status_code == 401 and r.json()["code"] in ("unauthorized", "invalid_token")


# ---------------------------------------------------------------- создание заказа

def test_create_order_reserves_stock_and_fixes_prices(client, make_user, shop):
    buyer = make_user()
    r = place(client, buyer, (shop["standard"], 2), (shop["vip"], 1))
    assert r.status_code == 201, r.text
    order = r.json()
    assert r.headers["location"] == "/api/v1/orders/%d" % order["id"]
    assert order["status"] == "new" and order["order_number"].startswith("A11-")
    assert order["total_amount"] == "6000.00" and order["tickets_count"] == 3
    assert order["actions"] == ["pay", "cancel"] and order["tickets"] == [] and order["refund_until"] is None
    assert 0 < order["seconds_left"] <= 15 * 60 and order["expires_at"]
    assert {i["ticket_type_name"]: (i["quantity"], i["unit_price"], i["line_total"]) for i in order["items"]} == {
        "Стандарт": (2, "1500.00", "3000.00"), "VIP": (1, "3000.00", "3000.00")}
    assert order["event"]["id"] == shop["event"] and order["event"]["venue_name"] == shop["venue"]["name"]
    assert stock(shop["standard"]) == 8 and stock(shop["vip"]) == 3
    assert call(client, "GET", "/orders/%d" % order["id"], buyer).json()["total_amount"] == "6000.00"


def test_same_types_are_summed_and_price_is_fixed(client, make_user, shop):
    buyer = make_user()
    order = place(client, buyer, (shop["standard"], 1), (shop["standard"], 2)).json()
    assert [(i["quantity"], i["line_total"]) for i in order["items"]] == [(3, "4500.00")]
    db(lambda c: c.exec_driver_sql("UPDATE ticket_type SET price = 9999 WHERE id = %s", (shop["standard"],)))
    again = call(client, "GET", "/orders/%d" % order["id"], buyer).json()
    assert again["total_amount"] == "4500.00" and again["items"][0]["unit_price"] == "1500.00"


def test_reservation_minutes_setting_is_used(client, make_user, shop):
    with setting("order_reservation_minutes", 5):
        order = place(client, make_user(), (shop["standard"], 1)).json()
    assert 4 * 60 < order["seconds_left"] <= 5 * 60


def test_order_composition_errors(client, make_user, shop, make_event, make_ticket_type):
    buyer = make_user()
    r = call(client, "POST", "/orders", buyer, json={"items": []})
    assert r.status_code == 422 and r.json()["code"] == "UA009"

    other_event = make_event(shop["org"]["id"], shop["venue"]["id"], start_in_hours=48)
    other_type = make_ticket_type(other_event)
    r = place(client, buyer, (shop["standard"], 1), (other_type, 1))
    assert r.status_code == 422 and r.json()["code"] == "UA009"

    for qty in (0, -1, 21):
        r = place(client, buyer, (shop["standard"], qty))
        assert r.status_code == 422 and r.json()["code"] == "UA004", qty
    r = place(client, buyer, (shop["standard"], 7))   # у типа max_per_order = 6
    assert r.status_code == 422 and r.json()["code"] == "UA004" and "не более 6" in r.json()["detail"]
    r = place(client, buyer, (shop["vip"], 3))
    assert r.status_code == 422 and r.json()["code"] == "UA004"
    r = place(client, buyer, (shop["standard"], 6), (shop["vip"], 2), (make_ticket_type(shop["event"], "Балкон", quantity_total=10), 3))
    assert r.status_code == 422 and r.json()["code"] == "UA004" and "не более 10" in r.json()["detail"]
    assert call(client, "POST", "/orders", buyer, json={"items": [{"ticket_type_id": "x", "quantity": 1}]}).status_code == 422
    assert stock(shop["standard"]) == 10 and stock(shop["vip"]) == 4      # ни один отказ не оставил резерва


def test_max_tickets_setting_is_used(client, make_user, shop):
    with setting("max_tickets_per_order", 3):
        r = place(client, make_user(), (shop["standard"], 4))
        assert r.status_code == 422 and r.json()["code"] == "UA004"
        assert place(client, make_user(), (shop["standard"], 3)).status_code == 201


def test_not_enough_tickets(client, make_user, shop, make_ticket_type):
    few = make_ticket_type(shop["event"], "Мало", quantity_total=5, quantity_available=4, max_per_order=6)
    r = place(client, make_user(), (few, 5))
    body = r.json()
    assert r.status_code == 409 and body["code"] == "UA001" and body["detail"] == "Недостаточно билетов «Мало»: осталось 4"
    assert body["type"].endswith("/UA001") and body["request_id"]
    assert stock(few) == 4
    sold_out = make_ticket_type(shop["event"], "Нет", quantity_total=5, quantity_available=0)
    assert place(client, make_user(), (sold_out, 1)).json()["detail"] == "Недостаточно билетов «Нет»: осталось 0"


def test_unavailable_event_or_type(client, make_user, shop, make_event, make_ticket_type):
    buyer = make_user()
    org, venue = shop["org"]["id"], shop["venue"]["id"]
    r = place(client, buyer, (987654321, 1))
    assert r.status_code == 404 and r.json()["code"] == "UA002"

    draft = make_ticket_type(make_event(org, venue, status="draft"))
    cancelled = make_ticket_type(make_event(org, venue, status="cancelled"))
    ended = make_ticket_type(make_event(org, venue, start_in_hours=-5, duration_hours=1))
    inactive = make_ticket_type(shop["event"], "Снят", is_active=False)
    for type_id in (draft, cancelled, ended, inactive):
        r = place(client, buyer, (type_id, 1))
        assert r.status_code == 404 and r.json()["code"] == "UA002", type_id
    deleted = make_event(org, venue)
    deleted_type = make_ticket_type(deleted)
    db(lambda c: c.exec_driver_sql("UPDATE event SET deleted_at = now() WHERE id = %s", (deleted,)))
    assert place(client, buyer, (deleted_type, 1)).json()["code"] == "UA002"


def test_venue_must_be_ready(client, make_user, shop):
    db(lambda c: c.exec_driver_sql("UPDATE venue SET is_ready = false WHERE id = %s", (shop["venue"]["id"],)))
    r = place(client, make_user(), (shop["standard"], 1))
    assert r.status_code == 409 and r.json()["code"] == "UA005"
    db(lambda c: c.exec_driver_sql("UPDATE venue SET is_ready = true WHERE id = %s", (shop["venue"]["id"],)))
    assert place(client, make_user(), (shop["standard"], 1)).status_code == 201


def test_sales_window(client, make_user, shop, make_ticket_type):
    buyer = make_user()
    early = make_ticket_type(shop["event"], "Скоро", sales_start_hours=5)
    r = place(client, buyer, (early, 1))
    assert r.status_code == 409 and r.json()["code"] == "UA003" and "начнётся" in r.json()["detail"]
    late = make_ticket_type(shop["event"], "Прошло", sales_start_hours=-10, sales_end_hours=-1)
    r = place(client, buyer, (late, 1))
    assert r.status_code == 409 and r.json()["code"] == "UA003" and "завершена" in r.json()["detail"]
    open_now = make_ticket_type(shop["event"], "Идёт", sales_start_hours=-1, sales_end_hours=5)
    assert place(client, buyer, (open_now, 1)).status_code == 201


def test_age_limit(client, make_user, shop, make_event, make_ticket_type):
    adult_event = make_event(shop["org"]["id"], shop["venue"]["id"], age_limit=18, start_in_hours=100)
    adult_type = make_ticket_type(adult_event)
    child = make_user(birth_date="2015-03-01")
    r = place(client, child, (adult_type, 1))
    assert r.status_code == 403 and r.json()["code"] == "UA011" and "18+" in r.json()["detail"]
    assert stock(adult_type) == 10
    assert place(client, make_user(birth_date="1990-05-05"), (adult_type, 1)).status_code == 201
    assert place(client, make_user(), (adult_type, 1)).status_code == 201     # дата рождения не указана — проверки нет
    # день рождения после начала мероприятия: до 18 лет не хватает нескольких дней
    young = db(lambda c: c.exec_driver_sql("SELECT (now() + interval '100 hours')::date - interval '18 years' + interval '10 days'").fetchone()[0])
    almost = make_user(birth_date=young.date().isoformat())
    assert place(client, almost, (adult_type, 1)).json()["code"] == "UA011"


# ---------------------------------------------------------------- оплата

def test_pt11_two_ticket_types_one_plus_two(client, make_user, shop):
    """ПТ-11: два типа, количества 1 + 2, всего три билета; см. tz/УТОЧНЕНИЯ.md."""
    buyer = make_user()
    response = place(client, buyer, (shop["standard"], 1), (shop["vip"], 2))
    assert response.status_code == 201, response.text
    order = response.json()
    assert order["status"] == "new" and order["total_amount"] == "7500.00"
    assert {item["ticket_type_id"]: item["quantity"] for item in order["items"]} == {
        shop["standard"]: 1, shop["vip"]: 2,
    }
    assert 0 < order["seconds_left"] <= 15 * 60
    assert (stock(shop["standard"]), stock(shop["vip"])) == (9, 2)

    response = pay(client, buyer, order["id"])
    assert response.status_code == 200, response.text
    paid = response.json()
    assert paid["status"] == "paid"
    codes = [ticket["ticket_code"] for ticket in paid["tickets"]]
    assert len(codes) == len(set(codes)) == 3 and all(CODE_RE.fullmatch(code) for code in codes)
    assert sorted(ticket["ticket_type_name"] for ticket in paid["tickets"]) == ["VIP", "VIP", "Стандарт"]
    response = call(client, "GET", "/tickets", buyer)
    assert response.status_code == 200, response.text
    assert sorted(ticket["ticket_code"] for ticket in response.json()["items"]) == sorted(codes)
    notices = notifications_of(buyer["id"], "order_paid")
    assert len(notices) == 1 and notices[0][2:] == (shop["event"], order["id"])


def test_payment_issues_tickets_and_notifies(client, make_user, shop):
    buyer = make_user()
    order = place(client, buyer, (shop["standard"], 2), (shop["vip"], 1)).json()
    r = pay(client, buyer, order["id"], method="sbp")
    assert r.status_code == 200, r.text
    paid = r.json()
    assert paid["status"] == "paid" and paid["payment_method"] == "sbp" and paid["paid_at"]
    assert paid["actions"] == ["refund"] and paid["refund_until"] and paid["seconds_left"] is None
    codes = [t["ticket_code"] for t in paid["tickets"]]
    assert len(codes) == 3 == len(set(codes)) and all(CODE_RE.match(c) for c in codes)
    assert sorted(t["ticket_type_name"] for t in paid["tickets"]) == ["VIP", "Стандарт", "Стандарт"]
    assert all(t["status"] == "valid" and t["holder_name"] == "Тест Пользователь" for t in paid["tickets"])
    assert stock(shop["standard"]) == 8 and stock(shop["vip"]) == 3     # оплата остатки не меняет
    [(title, body, event_id, order_id)] = notifications_of(buyer["id"], "order_paid")
    assert title == "Заказ %s оплачен" % order["order_number"] and event_id == shop["event"] and order_id == order["id"]
    assert "Билетов: 3" in body


def test_declined_payment_keeps_order_new(client, make_user, shop):
    buyer = make_user()
    order = place(client, buyer, (shop["standard"], 2)).json()
    for token in ("tok_test_declined", "tok_card_fail"):
        r = pay(client, buyer, order["id"], token=token)
        body = r.json()
        assert r.status_code == 402 and body["code"] == "payment_declined" and body["order_status"] == "new"
    assert order_status(order["id"]) == "new" and stock(shop["standard"]) == 8
    assert scalar("SELECT count(*) FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id WHERE oi.order_id = %s", order["id"]) == 0
    assert notifications_of(buyer["id"], "order_paid") == []
    assert pay(client, buyer, order["id"]).status_code == 200          # повторная попытка с исправным токеном проходит


def test_payment_validation_and_gateway_errors(client, make_user, shop):
    buyer = make_user()
    order = place(client, buyer, (shop["standard"], 1)).json()
    assert pay(client, buyer, order["id"], token="4000000000000002").status_code == 422     # номер карты вместо токена
    assert pay(client, buyer, order["id"], method="cash").status_code == 422
    assert call(client, "POST", "/orders/%d/pay" % order["id"], buyer, json={"method": "card"}).status_code == 422
    r = pay(client, buyer, order["id"], token="tok_test_unavailable")
    assert r.status_code == 503 and r.json()["code"] == "payment_unavailable" and order_status(order["id"]) == "new"
    assert pay(client, buyer, order["id"]).status_code == 200


def test_payment_state_errors(client, make_user, shop):
    buyer, stranger = make_user(), make_user()
    order = place(client, buyer, (shop["standard"], 1)).json()
    r = pay(client, stranger, order["id"])
    assert r.status_code == 404 and r.json()["code"] == "UA006"          # чужой заказ неотличим от несуществующего
    assert pay(client, buyer, 987654321).status_code == 404
    assert call(client, "GET", "/orders/%d" % order["id"], stranger).status_code == 404

    assert pay(client, buyer, order["id"]).status_code == 200
    r = pay(client, buyer, order["id"])
    assert r.status_code == 409 and r.json()["code"] == "UA006" and "оплачен" in r.json()["detail"]

    late = place(client, buyer, (shop["standard"], 1)).json()
    db(lambda c: c.exec_driver_sql("UPDATE order_header SET expires_at = now() - interval '1 minute' WHERE id = %s", (late["id"],)))
    r = pay(client, buyer, late["id"])
    assert r.status_code == 409 and r.json()["code"] == "UA007"
    assert order_status(late["id"]) == "new"                              # статус меняет служебный проход, а не оплата
    late_view = call(client, "GET", "/orders/%d" % late["id"], buyer).json()
    assert late_view["seconds_left"] == 0 and late_view["actions"] == ["cancel"]


def test_payment_for_ended_event_is_refused(client, make_user, shop, make_event, make_ticket_type):
    soon = make_event(shop["org"]["id"], shop["venue"]["id"], start_in_hours=1, duration_hours=1)
    type_id = make_ticket_type(soon)
    buyer = make_user()
    order = place(client, buyer, (type_id, 1)).json()
    db(lambda c: c.exec_driver_sql("UPDATE event SET start_at = now() - interval '3 hours', end_at = now() - interval '1 hour' WHERE id = %s", (soon,)))
    r = pay(client, buyer, order["id"])
    assert r.status_code == 409 and r.json()["code"] == "UA002"


# ---------------------------------------------------------------- отмена и возврат

def test_cancel_new_order_restores_stock(client, make_user, shop):
    buyer = make_user()
    order = place(client, buyer, (shop["standard"], 3), (shop["vip"], 2)).json()
    assert (stock(shop["standard"]), stock(shop["vip"])) == (7, 2)
    r = call(client, "POST", "/orders/%d/cancel" % order["id"], buyer)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "cancelled" and body["cancelled_at"] and body["cancel_reason"] == "user"
    assert body["actions"] == [] and body["seconds_left"] is None and body["refund_amount"] is None
    assert (stock(shop["standard"]), stock(shop["vip"])) == (10, 4)
    assert call(client, "POST", "/orders/%d/cancel" % order["id"], buyer).json()["code"] == "UA006"     # повторно нельзя
    assert pay(client, buyer, order["id"]).json()["code"] == "UA006"
    assert call(client, "POST", "/orders/%d/cancel" % order["id"], make_user()).status_code == 404


def test_refund_of_paid_order(client, make_user, shop):
    buyer = make_user()
    order = place(client, buyer, (shop["standard"], 2), (shop["vip"], 1)).json()
    codes = [t["ticket_code"] for t in pay(client, buyer, order["id"]).json()["tickets"]]
    r = call(client, "POST", "/orders/%d/cancel" % order["id"], buyer)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "refunded" and body["refund_amount"] == "6000.00" and body["cancel_reason"] == "user"
    assert body["actions"] == [] and all(t["status"] == "cancelled" for t in body["tickets"])
    assert (stock(shop["standard"]), stock(shop["vip"])) == (10, 4)
    [(title, text, _, order_id)] = notifications_of(buyer["id"], "order_paid")[1:]
    assert "Возврат по заказу" in title and "6000.00" in text and order_id == order["id"]
    tickets = call(client, "GET", "/tickets", buyer, params={"status": "cancelled"}).json()
    assert sorted(t["ticket_code"] for t in tickets["items"]) == sorted(codes)
    assert call(client, "POST", "/orders/%d/cancel" % order["id"], buyer).json()["code"] == "UA006"


@pytest.mark.parametrize("start_in_hours,allowed", [(24.5, True), (23.5, False), (3, False), (72, True)])
def test_refund_deadline(client, make_user, shop, make_event, make_ticket_type, start_in_hours, allowed):
    event = make_event(shop["org"]["id"], shop["venue"]["id"], start_in_hours=start_in_hours)
    type_id = make_ticket_type(event)
    buyer = make_user()
    order = place(client, buyer, (type_id, 2)).json()
    assert pay(client, buyer, order["id"]).status_code == 200
    view = call(client, "GET", "/orders/%d" % order["id"], buyer).json()
    assert view["actions"] == (["refund"] if allowed else [])
    r = call(client, "POST", "/orders/%d/cancel" % order["id"], buyer)
    if allowed:
        assert r.status_code == 200 and r.json()["status"] == "refunded" and stock(type_id) == 10
    else:
        assert r.status_code == 409 and r.json()["code"] == "UA008"
        assert order_status(order["id"]) == "paid" and stock(type_id) == 8
        assert all(t["status"] == "valid" for t in call(client, "GET", "/orders/%d" % order["id"], buyer).json()["tickets"])


def test_refund_deadline_setting_is_used(client, make_user, shop, make_event, make_ticket_type):
    event = make_event(shop["org"]["id"], shop["venue"]["id"], start_in_hours=30)
    type_id = make_ticket_type(event)
    buyer = make_user()
    order = place(client, buyer, (type_id, 1)).json()
    pay(client, buyer, order["id"])
    with setting("refund_deadline_hours", 48):
        r = call(client, "POST", "/orders/%d/cancel" % order["id"], buyer)
        assert r.status_code == 409 and r.json()["code"] == "UA008" and "48" in r.json()["detail"]
    assert call(client, "POST", "/orders/%d/cancel" % order["id"], buyer).status_code == 200


def test_completed_and_used_orders_cannot_be_refunded(client, make_user, shop):
    buyer = make_user()
    done = buy_ticket(buyer["id"], shop["standard"], 1, status="completed")
    r = call(client, "POST", "/orders/%d/cancel" % done, buyer)
    assert r.status_code == 409 and r.json()["code"] == "UA006" and "завершён" in r.json()["detail"]

    order = place(client, buyer, (shop["standard"], 2)).json()
    code = pay(client, buyer, order["id"]).json()["tickets"][0]["ticket_code"]
    assert call(client, "POST", "/organizer/tickets/scan", shop["org"], json={"ticket_code": code}).status_code == 200
    r = call(client, "POST", "/orders/%d/cancel" % order["id"], buyer)
    assert r.status_code == 409 and r.json()["code"] == "UA008" and "проход" in r.json()["detail"]
    assert order_status(order["id"]) == "paid"


# ---------------------------------------------------------------- служебные проходы

def test_expired_orders_are_cancelled_and_stock_returns(client, make_user, shop):
    buyer = make_user()
    stale = place(client, buyer, (shop["standard"], 3)).json()
    fresh = place(client, buyer, (shop["vip"], 1)).json()
    paid = place(client, buyer, (shop["standard"], 1)).json()
    pay(client, buyer, paid["id"])
    db(lambda c: c.exec_driver_sql("UPDATE order_header SET expires_at = now() - interval '5 minutes' WHERE id IN (%s, %s)", (stale["id"], paid["id"])))
    assert (stock(shop["standard"]), stock(shop["vip"])) == (6, 3)
    assert db(lambda c: orders.expire_orders(c)) >= 1
    assert order_status(stale["id"]) == "cancelled" and order_status(fresh["id"]) == "new" and order_status(paid["id"]) == "paid"
    assert (stock(shop["standard"]), stock(shop["vip"])) == (9, 3)
    row = db(lambda c: c.exec_driver_sql("SELECT cancel_reason, cancelled_at FROM order_header WHERE id = %s", (stale["id"],)).fetchone())
    assert row[0] == "reservation_expired" and row[1] is not None
    [(title, _, event_id, order_id)] = notifications_of(buyer["id"], "order_expired")
    assert stale["order_number"] in title and order_id == stale["id"] and event_id == shop["event"]
    assert db(lambda c: orders.expire_orders(c)) >= 0 and (stock(shop["standard"]), stock(shop["vip"])) == (9, 3)   # повтор безопасен


def test_finished_events_complete_paid_orders(client, make_user, shop, make_event, make_ticket_type):
    over = make_event(shop["org"]["id"], shop["venue"]["id"], start_in_hours=-6, duration_hours=2)
    over_type = make_ticket_type(over)
    buyer = make_user()
    paid = buy_ticket(buyer["id"], over_type, 2, status="paid")
    upcoming = place(client, buyer, (shop["standard"], 1)).json()
    pay(client, buyer, upcoming["id"])
    result = db(lambda c: orders.finish_events(c))
    assert result["events"] >= 1 and result["orders"] >= 1
    assert scalar("SELECT status::text FROM event WHERE id = %s", over) == "finished"
    assert order_status(paid) == "completed" and scalar("SELECT completed_at IS NOT NULL FROM order_header WHERE id = %s", paid)
    assert scalar("SELECT status::text FROM event WHERE id = %s", shop["event"]) == "published"
    assert order_status(upcoming["id"]) == "paid"


def test_event_cancellation_cascade_keeps_stock_consistent(client, make_user, shop):
    """Отмену мероприятия обрабатывает триггер БД; API заказов не должен возвращать остатки второй раз."""
    buyer = make_user()
    new = place(client, buyer, (shop["standard"], 2)).json()
    paid = place(client, buyer, (shop["standard"], 3), (shop["vip"], 1)).json()
    pay(client, buyer, paid["id"])
    assert (stock(shop["standard"]), stock(shop["vip"])) == (5, 3)
    db(lambda c: c.exec_driver_sql("UPDATE event SET status = 'cancelled' WHERE id = %s", (shop["event"],)))
    assert (stock(shop["standard"]), stock(shop["vip"])) == (10, 4)
    new_view = call(client, "GET", "/orders/%d" % new["id"], buyer).json()
    paid_view = call(client, "GET", "/orders/%d" % paid["id"], buyer).json()
    assert (new_view["status"], new_view["cancel_reason"]) == ("cancelled", "event_cancelled")
    assert (paid_view["status"], paid_view["cancel_reason"], paid_view["refund_amount"]) == ("refunded", "event_cancelled", "7500.00")
    assert all(t["status"] == "cancelled" for t in paid_view["tickets"]) and paid_view["actions"] == []
    assert call(client, "POST", "/orders/%d/cancel" % paid["id"], buyer).json()["code"] == "UA006"
    assert (stock(shop["standard"]), stock(shop["vip"])) == (10, 4)
    assert len(notifications_of(buyer["id"], "event_cancelled")) == 2


# ---------------------------------------------------------------- идемпотентность

def test_create_order_is_idempotent(client, make_user, shop):
    buyer = make_user()
    key = {"Idempotency-Key": "key-" + uuid.uuid4().hex}
    first = place(client, buyer, (shop["standard"], 2), headers={**buyer["h"], **key})
    again = place(client, buyer, (shop["standard"], 2), headers={**buyer["h"], **key})
    assert first.status_code == again.status_code == 201
    assert first.json() == again.json() and again.headers["idempotent-replayed"] == "true" and "idempotent-replayed" not in first.headers
    assert again.headers["location"] == first.headers["location"]
    assert stock(shop["standard"]) == 8
    assert call(client, "GET", "/orders", buyer).json()["total"] == 1
    # тот же ключ с другим составом — ошибка; без ключа каждый запрос создаёт заказ
    r = place(client, buyer, (shop["standard"], 3), headers={**buyer["h"], **key})
    assert r.status_code == 422 and r.json()["code"] == "idempotency_key_reused"
    assert place(client, buyer, (shop["standard"], 2)).json()["id"] != first.json()["id"]
    # ключ другого пользователя независим
    other = make_user()
    assert place(client, other, (shop["standard"], 2), headers={**other["h"], **key}).json()["id"] != first.json()["id"]
    assert place(client, buyer, (shop["standard"], 1), headers={**buyer["h"], "Idempotency-Key": "x"}).status_code == 400


def test_failed_request_does_not_consume_the_key(client, make_user, shop, make_ticket_type):
    buyer = make_user()
    few = make_ticket_type(shop["event"], "Один", quantity_total=1, max_per_order=2)
    key = {"Idempotency-Key": "fail-" + uuid.uuid4().hex}
    assert place(client, buyer, (few, 2), headers={**buyer["h"], **key}).status_code == 409
    assert place(client, buyer, (few, 1), headers={**buyer["h"], **key}).status_code == 201   # другие данные, ключ свободен


def test_pay_is_idempotent(client, make_user, shop):
    buyer = make_user()
    order = place(client, buyer, (shop["standard"], 2)).json()
    key = {**buyer["h"], "Idempotency-Key": "pay-" + uuid.uuid4().hex}
    declined = pay(client, buyer, order["id"], token="tok_test_declined", headers=key)
    assert declined.status_code == 402
    first = pay(client, buyer, order["id"], headers=key)       # отказ ключ не занял
    again = pay(client, buyer, order["id"], headers=key)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert again.headers["idempotent-replayed"] == "true"
    assert scalar("SELECT count(*) FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id WHERE oi.order_id = %s", order["id"]) == 2
    assert len(notifications_of(buyer["id"], "order_paid")) == 1
    other_order = place(client, buyer, (shop["standard"], 1)).json()
    assert pay(client, buyer, other_order["id"], headers=key).json()["code"] == "idempotency_key_reused"


def test_parallel_identical_requests_create_one_order(client, make_user, shop):
    buyer = make_user()
    headers = {**buyer["h"], "Idempotency-Key": "par-" + uuid.uuid4().hex}
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda _: place(client, buyer, (shop["standard"], 2), headers=headers), range(6)))
    codes = sorted(r.status_code for r in results)
    assert set(codes) <= {201, 409} and 201 in codes
    created = {r.json()["id"] for r in results if r.status_code == 201}
    assert len(created) == 1
    assert all(r.json()["code"] == "idempotency_in_progress" for r in results if r.status_code == 409)
    assert scalar("SELECT count(*) FROM order_header WHERE user_id = %s", buyer["id"]) == 1
    assert stock(shop["standard"]) == 8


# ---------------------------------------------------------------- гонка за остатки

def test_concurrent_purchases_never_oversell(client, make_user, shop, make_ticket_type):
    last = make_ticket_type(shop["event"], "Последние", quantity_total=3, max_per_order=2)
    buyers = [make_user() for _ in range(8)]
    barrier = threading.Barrier(len(buyers))

    def attempt(buyer):
        barrier.wait()
        return place(client, buyer, (last, 1))

    with ThreadPoolExecutor(len(buyers)) as pool:
        results = list(pool.map(attempt, buyers))
    statuses = sorted(r.status_code for r in results)
    assert statuses == [201] * 3 + [409] * 5, [(r.status_code, r.text[:120]) for r in results]
    assert all(r.json()["code"] == "UA001" for r in results if r.status_code == 409)
    assert stock(last) == 0
    assert scalar("""SELECT COALESCE(sum(oi.quantity), 0) FROM order_item oi JOIN order_header o ON o.id = oi.order_id
                      WHERE oi.ticket_type_id = %s AND o.status = 'new'""", last) == 3


def test_concurrent_multi_type_orders_do_not_deadlock(client, make_user, shop, make_ticket_type):
    """Заказы с одними и теми же типами в разном порядке блокируют строки в едином порядке — без взаимных блокировок."""
    first = make_ticket_type(shop["event"], "Партер", quantity_total=10)
    second = make_ticket_type(shop["event"], "Ложа", quantity_total=10)
    buyers = [make_user() for _ in range(6)]

    def attempt(n_buyer):
        n, buyer = n_buyer
        pairs = [(first, 1), (second, 1)]
        return place(client, buyer, *(pairs if n % 2 else pairs[::-1]))

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(attempt, enumerate(buyers)))
    assert [r.status_code for r in results] == [201] * 6, [r.text[:160] for r in results if r.status_code != 201]
    assert (stock(first), stock(second)) == (4, 4)


def test_concurrent_pay_and_cancel_end_in_one_state(client, make_user, shop):
    buyer = make_user()
    order = place(client, buyer, (shop["standard"], 2)).json()
    barrier = threading.Barrier(2)

    def pay_it():
        barrier.wait()
        return pay(client, buyer, order["id"])

    def cancel_it():
        barrier.wait()
        return call(client, "POST", "/orders/%d/cancel" % order["id"], buyer)

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(pay_it), pool.submit(cancel_it)
        pay_result, cancel_result = a.result(), b.result()
    final = order_status(order["id"])
    assert final in ("paid", "refunded", "cancelled")
    # остатки согласованы с итоговым состоянием: билеты возвращены, если заказ закрыт
    assert stock(shop["standard"]) == (8 if final == "paid" else 10)
    assert 200 in (pay_result.status_code, cancel_result.status_code)


# ---------------------------------------------------------------- мои заказы

def test_my_orders_filters_and_pages(client, make_user, shop, make_event, make_ticket_type):
    buyer, stranger = make_user(), make_user()
    other_event = make_event(shop["org"]["id"], shop["venue"]["id"], start_in_hours=48)
    other_type = make_ticket_type(other_event, price=200)
    first = place(client, buyer, (shop["standard"], 1)).json()
    second = place(client, buyer, (other_type, 2)).json()
    third = place(client, buyer, (shop["vip"], 1)).json()
    pay(client, buyer, second["id"])
    call(client, "POST", "/orders/%d/cancel" % third["id"], buyer)
    place(client, stranger, (shop["standard"], 1))

    page = call(client, "GET", "/orders", buyer).json()
    assert [o["id"] for o in page["items"]] == [third["id"], second["id"], first["id"]] and page["total"] == 3
    assert all(o["tickets"] is None and o["items"] and o["event"]["title"] for o in page["items"])
    only = lambda **p: [o["id"] for o in call(client, "GET", "/orders", buyer, params=p).json()["items"]]
    assert only(status="paid") == [second["id"]] and only(status="new") == [first["id"]]
    assert sorted(only(status="paid,cancelled")) == sorted([second["id"], third["id"]])
    assert only(event_id=other_event) == [second["id"]] and only(event_id=shop["event"]) == [third["id"], first["id"]]
    assert only(number=first["order_number"][4:]) == [first["id"]] and only(number="no-such") == []
    assert only(date_from="2999-01-01") == [] and len(only(date_from="2000-01-01", date_to="2999-12-31")) == 3
    assert only(sort="total_amount") == [second["id"], first["id"], third["id"]]
    assert only(sort="-total_amount") == [third["id"], first["id"], second["id"]]
    small = call(client, "GET", "/orders", buyer, params={"page_size": 2, "page": 2}).json()
    assert small["pages"] == 2 and [o["id"] for o in small["items"]] == [first["id"]]
    assert call(client, "GET", "/orders", buyer, params={"status": "bogus"}).status_code == 422
    assert call(client, "GET", "/orders", buyer, params={"sort": "password"}).status_code == 422
    assert call(client, "GET", "/orders", buyer, params={"date_from": "вчера"}).status_code == 422
    sparse = call(client, "GET", "/orders", buyer, params={"fields": "id,status"}).json()
    assert set(sparse["items"][0]) == {"id", "status"}


# ---------------------------------------------------------------- билеты

def test_my_tickets_and_ticket_card(client, make_user, shop):
    buyer, stranger = make_user(), make_user()
    order = place(client, buyer, (shop["standard"], 2), (shop["vip"], 1)).json()
    assert call(client, "GET", "/tickets", buyer).json()["total"] == 0          # до оплаты билетов нет
    pay(client, buyer, order["id"])
    used_code = call(client, "GET", "/orders/%d" % order["id"], buyer).json()["tickets"][0]["ticket_code"]
    call(client, "POST", "/organizer/tickets/scan", shop["org"], json={"ticket_code": used_code})

    page = call(client, "GET", "/tickets", buyer).json()
    assert page["total"] == 3
    ticket = page["items"][0]
    assert {"id", "ticket_code", "status", "holder_name", "issued_at", "order_number", "ticket_type_name", "unit_price", "event"} <= set(ticket)
    assert ticket["event"]["title"] and ticket["event"]["venue_address"] and ticket["event"]["city_name"] and ticket["order_id"] == order["id"]
    valid = call(client, "GET", "/tickets", buyer, params={"status": "valid"}).json()
    used = call(client, "GET", "/tickets", buyer, params={"status": "used"}).json()
    assert valid["total"] == 2 and used["total"] == 1 and used["items"][0]["ticket_code"] == used_code and used["items"][0]["used_at"]
    assert call(client, "GET", "/tickets", buyer, params={"status": "valid,used"}).json()["total"] == 3
    assert call(client, "GET", "/tickets", buyer, params={"event_id": shop["event"]}).json()["total"] == 3
    assert call(client, "GET", "/tickets", buyer, params={"event_id": 987654321}).json()["total"] == 0
    assert call(client, "GET", "/tickets", buyer, params={"status": "expired"}).status_code == 422
    assert call(client, "GET", "/tickets", stranger).json()["total"] == 0

    card = call(client, "GET", "/tickets/%d" % ticket["id"], buyer)
    assert card.status_code == 200 and card.json()["ticket_code"] == ticket["ticket_code"]
    assert call(client, "GET", "/tickets/%d" % ticket["id"], stranger).status_code == 404
    assert call(client, "GET", "/tickets/987654321", buyer).status_code == 404


# ---------------------------------------------------------------- проход по билету

def test_scan_marks_ticket_used_once(client, make_user, shop):
    buyer = make_user()
    order = place(client, buyer, (shop["standard"], 2)).json()
    code = pay(client, buyer, order["id"]).json()["tickets"][0]["ticket_code"]
    r = call(client, "POST", "/organizer/tickets/scan", shop["org"], json={"ticket_code": code.lower()})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "used" and body["used_at"] and body["scanned_at"] == body["used_at"]
    assert body["ticket_code"] == code and body["event"]["id"] == shop["event"] and body["order_number"] == order["order_number"]
    again = call(client, "POST", "/organizer/tickets/scan", shop["org"], json={"ticket_code": code})
    err = again.json()
    assert again.status_code == 409 and err["code"] == "UA010" and err["ticket_status"] == "used" and err["used_at"] and "использован" in err["detail"]
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'ticket' AND action = 'status_change' AND user_id = %s", shop["org"]["id"]) >= 1


def test_scan_access_rules(client, make_user, shop):
    buyer, other_org, admin = make_user(), make_user("organizer"), make_user("admin")
    order = place(client, buyer, (shop["standard"], 3)).json()
    codes = [t["ticket_code"] for t in pay(client, buyer, order["id"]).json()["tickets"]]
    scan = lambda user, code: call(client, "POST", "/organizer/tickets/scan", user, json={"ticket_code": code})
    r = scan(other_org, codes[0])
    assert r.status_code == 403 and r.json()["code"] == "foreign_event"
    assert scalar("SELECT status::text FROM ticket WHERE ticket_code = %s", codes[0]) == "valid"
    assert scan(buyer, codes[0]).status_code == 403                                      # роль «пользователь»
    assert scan(make_user("moderator"), codes[0]).status_code == 403
    assert scan(shop["org"], "ZZZZZZZZZZZZZZZZ").status_code == 404
    assert scan(shop["org"], "bad").status_code == 422 and scan(shop["org"], "").status_code == 422
    assert scan(admin, codes[0]).status_code == 200                                       # администратору доступны любые билеты
    assert scan(make_user("admin", two_factor=False), codes[2]).json()["code"] == "two_factor_setup_required"
    assert scan(shop["org"], codes[1]).status_code == 200


def test_cancelled_ticket_cannot_be_scanned(client, make_user, shop):
    buyer = make_user()
    order = place(client, buyer, (shop["standard"], 1)).json()
    code = pay(client, buyer, order["id"]).json()["tickets"][0]["ticket_code"]
    call(client, "POST", "/orders/%d/cancel" % order["id"], buyer)
    r = call(client, "POST", "/organizer/tickets/scan", shop["org"], json={"ticket_code": code})
    assert r.status_code == 409 and r.json()["code"] == "UA010" and r.json()["ticket_status"] == "cancelled"
