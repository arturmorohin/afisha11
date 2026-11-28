"""Организатор — типы билетов, продажи и заказы мероприятия (методы 75–79): правила количества и вместимости, удаление без
продаж, гонки при изменении, итоги продаж по единому снимку, маскирование покупателей."""
import threading
from concurrent.futures import ThreadPoolExecutor

from app.services.sales import mask_email, mask_phone
from tests.conftest import buy_ticket, call, db, scalar
from tests.helpers import at, buy, errors_of, place, stock, ticket_body
from tests.test_organizer_events import admin, create, make_published, org, other, venue  # noqa: F401  (общие фикстуры)


def type_row(type_id):
    row = db(lambda c: c.exec_driver_sql("SELECT name, price, quantity_total, quantity_available, is_active, description, sales_end_at FROM ticket_type WHERE id = %s", (type_id,)).fetchone())
    return None if row is None else dict(zip(("name", "price", "total", "available", "active", "description", "sales_end_at"), row))


# ---------------------------------------------------------------- добавление (75)

def test_add_ticket_type_to_draft_and_to_published_event(client, org, venue, make_ticket_type):
    draft = create(client, org, venue)
    r = call(client, "POST", "/organizer/events/%d/ticket-types" % draft["id"], org,
             json=ticket_body(name="Партер", description="Места в партере", price="1999.5", quantity_total=40, max_per_order=4, sales_end_at=at(5)))
    assert r.status_code == 201, r.text
    created = r.json()
    assert (created["event_id"], created["name"], created["price"], created["quantity_total"], created["quantity_available"]) == (draft["id"], "Партер", "1999.50", 40, 40)
    assert (created["sold"], created["reserved"], created["orders_count"], created["max_per_order"], created["is_active"], created["can_delete"]) == (0, 0, 0, 4, True, True)
    assert created["description"] == "Места в партере" and created["sales_end_at"] and created["sales_start_at"] is None
    assert [t["id"] for t in call(client, "GET", "/organizer/events/%d" % draft["id"], org).json()["ticket_types"]] == [created["id"]]

    live, types = make_published(client, org, venue, make_ticket_type)
    extra = call(client, "POST", "/organizer/events/%d/ticket-types" % live["id"], org, json=ticket_body(name="Балкон", quantity_total=5))
    assert extra.status_code == 201 and extra.json()["quantity_available"] == 5
    assert call(client, "GET", "/organizer/events/%d" % live["id"], org).json()["tickets_total"] == 15


def test_add_ticket_type_rules(client, org, admin, venue):
    event = create(client, org, venue, ticket_types=[ticket_body(name="Стандарт", quantity_total=60)])
    path = "/organizer/events/%d/ticket-types" % event["id"]
    assert errors_of(call(client, "POST", path, org, json=ticket_body(name="  СТАНДАРТ ")))["name"] == "Тип билета с таким названием уже есть"
    assert errors_of(call(client, "POST", path, org, json=ticket_body(quantity_total=50)))["quantity_total"] == "Билетов в продаже (110) больше вместимости площадки (100)"
    assert call(client, "POST", path, org, json=ticket_body(quantity_total=50, is_active=False)).status_code == 201     # отключённый не в счёт
    assert call(client, "POST", path, org, json=ticket_body(quantity_total=40)).status_code == 201                      # ровно по вместимость
    assert errors_of(call(client, "POST", path, org, json=ticket_body(quantity_total=1)))["quantity_total"].startswith("Билетов в продаже (101)")
    assert errors_of(call(client, "POST", path, org, json=ticket_body(sales_start_at=at(2), sales_end_at=at(1), quantity_total=1, is_active=False)))["sales_end_at"] == "Окончание продаж должно быть позже начала"
    bad = errors_of(call(client, "POST", path, org, json={"name": "а", "price": "-1", "quantity_total": 0, "max_per_order": 21}))
    assert set(bad) == {"name", "price", "quantity_total", "max_per_order"} and bad["name"] == "Название типа билета — от 2 до 100 символов"
    assert "знаков после запятой" in errors_of(call(client, "POST", path, org, json=ticket_body(price="10.999")))["price"]
    assert call(client, "POST", path, org, json={"name": "Только имя"}).status_code == 422
    assert call(client, "POST", path, admin, json=ticket_body(quantity_total=1, is_active=False)).status_code == 201     # администратор добавляет к любому


def test_ticket_types_are_not_added_to_cancelled_or_trashed_events(client, org, venue):
    gone = create(client, org, venue)
    call(client, "DELETE", "/organizer/events/%d" % gone["id"], org)
    r = call(client, "POST", "/organizer/events/%d/ticket-types" % gone["id"], org, json=ticket_body())
    assert r.status_code == 409 and r.json()["code"] == "event_in_trash"
    stopped = create(client, org, venue)
    call(client, "POST", "/organizer/events/%d/cancel" % stopped["id"], org)
    assert call(client, "POST", "/organizer/events/%d/ticket-types" % stopped["id"], org, json=ticket_body()).json()["code"] == "event_locked"


# ---------------------------------------------------------------- изменение (76)

def test_quantity_cannot_drop_below_sold_and_reserved(client, org, venue, make_user, make_ticket_type):
    event, types = make_published(client, org, venue, make_ticket_type, Стандарт=(1000, 10))
    type_id = types["Стандарт"]
    buy(client, make_user(), (type_id, 4))
    place(client, make_user(), (type_id, 2))                       # продано 4 + в резерве 2, остаток 4
    path = "/organizer/ticket-types/%d" % type_id
    r = call(client, "PATCH", path, org, json={"quantity_total": 5})
    assert errors_of(r)["quantity_total"] == "Нельзя установить меньше, чем уже продано и зарезервировано (6)"
    assert (type_row(type_id)["total"], type_row(type_id)["available"]) == (10, 4)
    shrink = call(client, "PATCH", path, org, json={"quantity_total": 6})
    assert shrink.status_code == 200 and (shrink.json()["quantity_total"], shrink.json()["quantity_available"]) == (6, 0)
    assert (shrink.json()["sold"], shrink.json()["reserved"], shrink.json()["can_delete"], shrink.json()["orders_count"]) == (4, 2, False, 2)
    grow = call(client, "PATCH", path, org, json={"quantity_total": 100})
    assert (grow.json()["quantity_total"], grow.json()["quantity_available"]) == (100, 94)       # остаток вырос на ту же величину
    assert errors_of(call(client, "PATCH", path, org, json={"quantity_total": 101}))["quantity_total"] == "Билетов в продаже (101) больше вместимости площадки (100)"
    assert stock(type_id) == 94


def test_price_change_applies_to_new_orders_only(client, org, venue, make_user, make_ticket_type):
    event, types = make_published(client, org, venue, make_ticket_type, Стандарт=(1000, 10))
    first = buy(client, make_user(), (types["Стандарт"], 2))
    r = call(client, "PATCH", "/organizer/ticket-types/%d" % types["Стандарт"], org, json={"price": "1250.5"})
    assert r.status_code == 200 and r.json()["price"] == "1250.50"
    second = place(client, make_user(), (types["Стандарт"], 2)).json()
    assert (first["total_amount"], second["total_amount"]) == ("2000.00", "2501.00")
    assert scalar("SELECT unit_price FROM order_item WHERE order_id = %s", first["id"]) == 1000


def test_deactivated_type_stops_selling_and_reactivation_checks_capacity(client, org, venue, make_user, make_ticket_type):
    event, types = make_published(client, org, venue, make_ticket_type, Стандарт=(1000, 60), VIP=(3000, 30))
    held = buy(client, make_user(), (types["VIP"], 1))
    off = call(client, "PATCH", "/organizer/ticket-types/%d" % types["VIP"], org, json={"is_active": False})
    assert off.status_code == 200 and off.json()["is_active"] is False
    refused = place(client, make_user(), (types["VIP"], 1))
    assert refused.status_code >= 400 and refused.json()["code"] == "UA002"
    assert scalar("SELECT status::text FROM order_header WHERE id = %s", held["id"]) == "paid"            # купленное сохраняется
    assert call(client, "GET", "/organizer/events/%d" % event["id"], org).json()["tickets_total"] == 60      # в продаже только активные
    # пока VIP выключен, добавим ещё билетов — включить VIP обратно уже не поместится
    assert call(client, "POST", "/organizer/events/%d/ticket-types" % event["id"], org, json=ticket_body(quantity_total=40)).status_code == 201
    back = call(client, "PATCH", "/organizer/ticket-types/%d" % types["VIP"], org, json={"is_active": True})
    assert errors_of(back)["quantity_total"] == "Билетов в продаже (130) больше вместимости площадки (100)"
    assert type_row(types["VIP"])["active"] is False


def test_patch_ticket_type_validation_and_clearing(client, org, venue):
    event = create(client, org, venue, ticket_types=[ticket_body(name="Стандарт", quantity_total=10, sales_end_at=at(3)), ticket_body(name="VIP", quantity_total=5, description="Ложа")])
    standard, vip = (t["id"] for t in event["ticket_types"])
    path = "/organizer/ticket-types/%d" % standard
    assert call(client, "PATCH", path, org, json={}).status_code == 422
    for field in ("name", "price", "quantity_total", "max_per_order", "is_active"):
        assert field in errors_of(call(client, "PATCH", path, org, json={field: None})), field
    assert errors_of(call(client, "PATCH", path, org, json={"name": " vip "}))["name"] == "Тип билета с таким названием уже есть"   # латинские «VIP» и «vip» — один и тот же тип
    assert call(client, "PATCH", path, org, json={"name": "Стандарт"}).status_code == 200                       # своё имя — не дубль
    assert errors_of(call(client, "PATCH", path, org, json={"max_per_order": 0}))["max_per_order"]
    assert errors_of(call(client, "PATCH", path, org, json={"price": "-1"}))["price"]
    assert errors_of(call(client, "PATCH", path, org, json={"sales_start_at": at(10)}))["sales_end_at"] == "Окончание продаж должно быть позже начала"
    cleared = call(client, "PATCH", "/organizer/ticket-types/%d" % vip, org, json={"description": ""}).json()
    assert cleared["description"] is None
    open_end = call(client, "PATCH", path, org, json={"sales_end_at": None}).json()
    assert open_end["sales_end_at"] is None
    renamed = call(client, "PATCH", path, org, json={"name": "  Партер  ", "max_per_order": 3, "price": 0}).json()
    assert (renamed["name"], renamed["max_per_order"], renamed["price"]) == ("Партер", 3, "0.00")
    assert call(client, "PATCH", "/organizer/ticket-types/987654321", org, json={"price": 1}).status_code == 404


def test_ticket_type_of_locked_events_cannot_be_changed(client, org, venue):
    event = create(client, org, venue, ticket_types=[ticket_body(name="Партер")])
    type_id = event["ticket_types"][0]["id"]
    call(client, "POST", "/organizer/events/%d/cancel" % event["id"], org)
    for method, body in (("PATCH", {"price": "5"}), ("DELETE", None)):
        r = call(client, method, "/organizer/ticket-types/%d" % type_id, org, json=body)
        assert r.status_code == 409 and r.json()["code"] == "event_locked", method
    trashed = create(client, org, venue, ticket_types=[ticket_body(name="Партер")])
    call(client, "DELETE", "/organizer/events/%d" % trashed["id"], org)
    r = call(client, "PATCH", "/organizer/ticket-types/%d" % trashed["ticket_types"][0]["id"], org, json={"price": "5"})
    assert r.status_code == 409 and r.json()["code"] == "event_in_trash"


# ---------------------------------------------------------------- удаление (77)

def test_delete_ticket_type_only_without_orders(client, org, venue, make_user, make_ticket_type):
    event, types = make_published(client, org, venue, make_ticket_type, Стандарт=(1000, 10), VIP=(3000, 5), Балкон=(500, 5))
    buyer = make_user()
    paid = buy(client, buyer, (types["Стандарт"], 1))
    cancelled = place(client, buyer, (types["VIP"], 1)).json()
    assert call(client, "POST", "/orders/%d/cancel" % cancelled["id"], buyer).status_code == 200

    r = call(client, "DELETE", "/organizer/ticket-types/%d" % types["Стандарт"], org)
    assert r.status_code == 409 and r.json()["code"] == "ticket_type_has_sales" and r.json()["references"] == {"orders": 1}
    assert "Отключите" in r.json()["detail"] and type_row(types["Стандарт"]) is not None
    r = call(client, "DELETE", "/organizer/ticket-types/%d" % types["VIP"], org)                 # отменённый заказ тоже держит ссылку
    assert r.status_code == 409 and r.json()["code"] == "ticket_type_has_sales"
    assert call(client, "DELETE", "/organizer/ticket-types/%d" % types["Балкон"], org).status_code == 204
    assert type_row(types["Балкон"]) is None
    assert call(client, "DELETE", "/organizer/ticket-types/%d" % types["Балкон"], org).status_code == 404
    kinds = {t["name"]: t["can_delete"] for t in call(client, "GET", "/organizer/events/%d" % event["id"], org).json()["ticket_types"]}
    assert kinds == {"Стандарт": False, "VIP": False}
    assert call(client, "PATCH", "/organizer/ticket-types/%d" % types["VIP"], org, json={"is_active": False}).status_code == 200      # вместо удаления — отключить


# ---------------------------------------------------------------- гонки

def test_parallel_additions_cannot_exceed_venue_capacity(client, org, venue):
    for _ in range(3):
        event = create(client, org, venue)
        gate = threading.Barrier(2)

        def add(i):
            gate.wait()
            return call(client, "POST", "/organizer/events/%d/ticket-types" % event["id"], org, json=ticket_body(name="Тип %d" % i, quantity_total=60))

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(add, range(2)))
        assert sorted(r.status_code for r in results) == [201, 422], [r.text for r in results]
        assert call(client, "GET", "/organizer/events/%d" % event["id"], org).json()["tickets_total"] == 60


def test_stock_stays_consistent_while_organizer_edits_and_buyers_buy(client, org, venue, make_user, make_ticket_type):
    """Покупатели берут билеты, пока организатор меняет общее количество: блокировки в одном порядке не дают ни
    взаимных блокировок, ни расхождения «всего − остаток = продано + в резерве»."""
    event, types = make_published(client, org, venue, make_ticket_type, Стандарт=(100, 20))
    type_id = types["Стандарт"]
    buyers = [make_user() for _ in range(4)]
    gate = threading.Barrier(8)

    def buyer_work(user):
        gate.wait()
        return [place(client, user, (type_id, 1)).status_code for _ in range(4)]

    def organizer_work(total):
        gate.wait()
        return [call(client, "PATCH", "/organizer/ticket-types/%d" % type_id, org, json={"quantity_total": total + k}).status_code for k in range(4)]

    with ThreadPoolExecutor(8) as pool:
        buys = [pool.submit(buyer_work, u) for u in buyers]
        edits = [pool.submit(organizer_work, t) for t in (12, 20, 30, 40)]
        bought = [c for f in buys for c in f.result()]
        edited = [c for f in edits for c in f.result()]
    assert set(bought) <= {201, 409} and set(edited) <= {200, 422}, (set(bought), set(edited))
    total, available = scalar("SELECT quantity_total FROM ticket_type WHERE id = %s", type_id), stock(type_id)
    held = scalar("""SELECT COALESCE(sum(oi.quantity), 0) FROM order_item oi JOIN order_header o ON o.id = oi.order_id
                      WHERE oi.ticket_type_id = %s AND o.status IN ('new', 'paid')""", type_id)
    assert 0 <= available <= total and total - available == held and bought.count(201) == held


# ---------------------------------------------------------------- продажи (78)

def seed_sales(client, org, venue, make_user, make_ticket_type):
    """Мероприятие с типами «Стандарт» (100 ₽, 10 шт.), «VIP» (250,50 ₽, 5 шт.) и отключённым «Старый»; заказы всех статусов."""
    event, types = make_published(client, org, venue, make_ticket_type, Стандарт=(100, 10), VIP=(250.5, 5))
    old = make_ticket_type(event["id"], "Старый", price=10, quantity_total=3, is_active=False)
    b1, b2, b3, b4 = make_user(), make_user(), make_user(), make_user()
    orders = {"paid_a": buy_ticket(b1["id"], types["Стандарт"], 3, "paid"), "paid_b": buy_ticket(b2["id"], types["VIP"], 2, "paid"),
              "done_a": buy_ticket(b3["id"], types["Стандарт"], 1, "completed"), "new_a": buy_ticket(b4["id"], types["Стандарт"], 1, "new"),
              "refunded_b": buy_ticket(b1["id"], types["VIP"], 1, "refunded"), "cancelled_a": buy_ticket(b2["id"], types["Стандарт"], 2, "cancelled")}
    db(lambda c: c.exec_driver_sql("UPDATE ticket_type SET quantity_available = 5 WHERE id = %s", (types["Стандарт"],)))     # 10 − 3 − 1 − 1
    db(lambda c: c.exec_driver_sql("UPDATE ticket_type SET quantity_available = 3 WHERE id = %s", (types["VIP"],)))          # 5 − 2
    return event, types, old, orders, (b1, b2, b3, b4)


def test_sales_totals_and_breakdown_by_type(client, org, venue, make_user, make_ticket_type):
    event, types, old, orders, _ = seed_sales(client, org, venue, make_user, make_ticket_type)
    r = call(client, "GET", "/organizer/events/%d/sales" % event["id"], org)
    assert r.status_code == 200, r.text
    sales = r.json()
    assert sales["event"]["id"] == event["id"] and sales["event"]["status"] == "published"
    by = {t["name"]: t for t in sales["by_type"]}
    assert list(by) == ["Стандарт", "VIP", "Старый"]
    assert (by["Стандарт"]["sold"], by["Стандарт"]["reserved"], by["Стандарт"]["revenue"], by["Стандарт"]["available"], by["Стандарт"]["sold_percent"]) == (4, 1, "400.00", 5, 40.0)
    assert (by["VIP"]["sold"], by["VIP"]["reserved"], by["VIP"]["revenue"], by["VIP"]["available"], by["VIP"]["sold_percent"], by["VIP"]["price"]) == (2, 0, "501.00", 3, 40.0, "250.50")
    assert (by["Старый"]["sold"], by["Старый"]["is_active"], by["Старый"]["revenue"], by["Старый"]["sold_percent"]) == (0, False, "0.00", 0.0)
    assert sales["totals"] == {"revenue": "901.00", "tickets_sold": 6, "tickets_reserved": 1, "tickets_available": 8, "tickets_total": 15,
                               "orders_paid": 3, "orders_reserved": 1, "orders_refunded": 1, "refund_amount": "250.50", "avg_check": "300.33"}
    assert sum(float(t["revenue"]) for t in sales["by_type"]) == float(sales["totals"]["revenue"])          # итог равен сумме по типам


def test_sales_of_event_without_orders_and_for_trashed_event(client, org, admin, venue):
    event = create(client, org, venue, ticket_types=[ticket_body(name="Партер", quantity_total=10)])
    totals = call(client, "GET", "/organizer/events/%d/sales" % event["id"], org).json()["totals"]
    assert totals == {"revenue": "0.00", "tickets_sold": 0, "tickets_reserved": 0, "tickets_available": 10, "tickets_total": 10,
                      "orders_paid": 0, "orders_reserved": 0, "orders_refunded": 0, "refund_amount": "0.00", "avg_check": "0.00"}
    bare = create(client, org, venue)
    assert call(client, "GET", "/organizer/events/%d/sales" % bare["id"], org).json()["by_type"] == []
    call(client, "DELETE", "/organizer/events/%d" % event["id"], org)
    assert call(client, "GET", "/organizer/events/%d/sales" % event["id"], org).status_code == 200      # отчёт по удалённому остаётся доступным
    assert call(client, "GET", "/organizer/events/%d/sales" % event["id"], admin).status_code == 200


def test_sales_agree_with_the_events_list(client, org, venue, make_user, make_ticket_type):
    event, types, old, orders, _ = seed_sales(client, org, venue, make_user, make_ticket_type)
    row = call(client, "GET", "/organizer/events", org).json()["items"][0]
    totals = call(client, "GET", "/organizer/events/%d/sales" % event["id"], org).json()["totals"]
    assert row["id"] == event["id"]
    assert (row["revenue"], row["tickets_sold"], row["tickets_reserved"], row["tickets_available"], row["tickets_total"], row["orders_paid"]) == (
        totals["revenue"], totals["tickets_sold"], totals["tickets_reserved"], totals["tickets_available"], totals["tickets_total"], totals["orders_paid"])


# ---------------------------------------------------------------- заказы мероприятия (79)

def test_event_orders_mask_buyers_and_support_filters(client, org, admin, venue, make_user, make_ticket_type):
    event, types, old, orders, (b1, b2, b3, b4) = seed_sales(client, org, venue, make_user, make_ticket_type)
    assert call(client, "PATCH", "/me", b1, json={"full_name": "Иван Петров"}).status_code == 200
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET phone = '+79991234567' WHERE id = %s", (b1["id"],)))
    path = "/organizer/events/%d/orders" % event["id"]

    r = call(client, "GET", path, org)
    assert r.status_code == 200, r.text
    page = r.json()
    assert page["total"] == 3 and [o["id"] for o in page["items"]] == [orders["done_a"], orders["paid_b"], orders["paid_a"]]     # недавно оплаченные первыми
    first = next(o for o in page["items"] if o["id"] == orders["paid_a"])
    assert first["buyer"] == {"name": "Иван П.", "email": b1["email"][0] + "***@example.com", "phone": "+7********67"}
    assert first["status"] == "paid" and first["total_amount"] == "300.00" and first["tickets_count"] == 3 and first["paid_at"]
    assert first["items"] == [{"ticket_type_id": types["Стандарт"], "ticket_type_name": "Стандарт", "quantity": 3, "unit_price": "100.00", "line_total": "300.00"}]
    assert first["order_number"].startswith("A11-")
    # ни логина, ни адреса, ни телефона покупателя в ответе нет
    for secret in (b1["login"], b1["email"], b2["email"], "+79991234567", "9991234567"):
        assert secret not in r.text, secret
    no_phone = next(o for o in page["items"] if o["id"] == orders["paid_b"])
    assert no_phone["buyer"]["phone"] is None and no_phone["buyer"]["name"] == "Тест П."

    ids = lambda **params: [o["id"] for o in call(client, "GET", path, org, params=params).json()["items"]]
    assert ids(status="refunded") == [orders["refunded_b"]]
    assert sorted(ids(status="paid,completed,refunded")) == sorted([orders["paid_a"], orders["paid_b"], orders["done_a"], orders["refunded_b"]])
    assert ids(status="completed") == [orders["done_a"]]
    assert call(client, "GET", path, org, params={"status": "new"}).status_code == 422
    assert sorted(ids(ticket_type_id=types["VIP"])) == [orders["paid_b"]]
    assert ids(number=first["order_number"][4:]) == [orders["paid_a"]]
    assert ids(sort="-total_amount") == [orders["paid_b"], orders["paid_a"], orders["done_a"]]          # 501 ₽, 300 ₽, 100 ₽
    assert ids(sort="total_amount") == [orders["done_a"], orders["paid_a"], orders["paid_b"]]
    assert call(client, "GET", path, org, params={"sort": "buyer_email"}).status_code == 422             # сортировка по скрытым данным недопустима
    assert call(client, "GET", path, org, params={"date_from": "вчера"}).status_code == 422
    paged = call(client, "GET", path, org, params={"page_size": 2}).json()
    assert (len(paged["items"]), paged["total"], paged["pages"]) == (2, 3, 2)
    assert [o["id"] for o in call(client, "GET", path, admin).json()["items"]] == [o["id"] for o in page["items"]]


def test_event_orders_do_not_mix_events(client, org, venue, make_user, make_ticket_type):
    first, first_types = make_published(client, org, venue, make_ticket_type)
    second, second_types = make_published(client, org, venue, make_ticket_type)
    buyer = make_user()
    a = buy_ticket(buyer["id"], first_types["Стандарт"], 1)
    b = buy_ticket(buyer["id"], second_types["Стандарт"], 1)
    assert [o["id"] for o in call(client, "GET", "/organizer/events/%d/orders" % first["id"], org).json()["items"]] == [a]
    assert [o["id"] for o in call(client, "GET", "/organizer/events/%d/orders" % second["id"], org).json()["items"]] == [b]
    assert call(client, "GET", "/organizer/events/%d/orders" % first["id"], org, params={"ticket_type_id": second_types["Стандарт"]}).json()["items"] == []


def test_event_orders_period_filter_counts_whole_moscow_days(client, org, venue, make_user, make_ticket_type):
    """Фильтр по датам: «ГГГГ-ММ-ДД» означает целые сутки по Москве (с 00:00:00 до 23:59:59), а не по UTC."""
    event, types = make_published(client, org, venue, make_ticket_type, Стандарт=(100, 10))
    buyer = make_user()
    stamps = {"early": "2026-03-10 12:00+00", "middle": "2026-03-12 12:00+00", "late": "2026-03-14 12:00+00",
              "after_midnight": "2026-03-12 21:30+00"}                    # 21:30 UTC — это уже 00:30 13 марта по Москве
    made = {}
    for name, stamp in stamps.items():
        made[name] = buy_ticket(buyer["id"], types["Стандарт"], 1)
        db(lambda c, order_id=made[name], moment=stamp: c.exec_driver_sql("UPDATE order_header SET paid_at = %s WHERE id = %s", (moment, order_id)))
    path = "/organizer/events/%d/orders" % event["id"]
    found = lambda **params: sorted(o["id"] for o in call(client, "GET", path, org, params=params).json()["items"])
    want = lambda *names: sorted(made[n] for n in names)

    assert found() == want("early", "middle", "late", "after_midnight")
    assert found(date_from="2026-03-11") == want("middle", "after_midnight", "late")
    assert found(date_to="2026-03-12") == want("early", "middle")                       # заказ в 00:30 13 марта в этот день не входит
    assert found(date_from="2026-03-13", date_to="2026-03-13") == want("after_midnight")
    assert found(date_from="2026-03-12", date_to="2026-03-12") == want("middle")
    assert found(date_from="2026-03-12T12:00:00Z", date_to="2026-03-12T12:00:00Z") == want("middle")     # точный момент включается с обеих сторон
    assert found(date_from="2026-03-15") == []
    for bad in ({"date_from": "вчера"}, {"date_to": "2026-13-40"}):
        assert call(client, "GET", path, org, params=bad).status_code == 422, bad


def test_masking_helpers():
    assert mask_email("ivan@example.com") == "i***@example.com"
    assert mask_email("@example.com") == "***@example.com" and mask_email("no-at-sign") == "***" and mask_email(None) == "***"
    assert mask_phone("+79991234567") == "+7********67" and mask_phone("89991234567") == "89*******67"
    assert mask_phone("123456") == "***" and mask_phone("") is None and mask_phone(None) is None
