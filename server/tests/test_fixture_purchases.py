"""Проверка реалистичности фабрики покупки для тестов, работающих с основной схемой."""
import pytest

from tests.conftest import buy_ticket, db


@pytest.mark.parametrize(
    "status,expected",
    [("new", []), ("cancelled", []), ("paid", ["valid", "valid"]),
     ("completed", ["valid", "valid"]), ("refunded", ["cancelled", "cancelled"])],
)
def test_buy_ticket_factory_creates_corresponding_tickets(status, expected, make_user, make_venue, make_event, make_ticket_type):
    organizer = make_user("organizer")
    buyer = make_user()
    venue = make_venue()
    event = make_event(organizer["id"], venue["id"])
    ticket_type = make_ticket_type(event)
    order = buy_ticket(buyer["id"], ticket_type, quantity=2, status=status)
    rows = db(lambda c: c.exec_driver_sql(
        "SELECT t.status::text, t.ticket_code FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id "
        "WHERE oi.order_id = %s ORDER BY t.id", (order,),
    ).fetchall())
    assert [row[0] for row in rows] == expected
    assert len({row[1] for row in rows}) == len(expected)
    assert all(len(row[1]) == 16 for row in rows)
