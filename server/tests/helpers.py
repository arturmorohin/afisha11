"""Общие помощники тестов блока «Организатор»: даты, тела запросов, покупка билетов через API, настройки."""
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from app.integrations import http
from app.services import settings as sysset
from tests.conftest import call, db


def at(days: float = 0, hours: float = 0, base: datetime = None) -> str:
    """Момент ISO 8601 в UTC: сейчас (или base) плюс days суток и hours часов."""
    moment = (base or datetime.now(timezone.utc)) + timedelta(days=days, hours=hours)
    return moment.replace(microsecond=0).isoformat()


def event_body(venue_id: int, /, **over) -> dict:
    """Допустимое тело создания мероприятия: через 10 суток, 3 часа, 12+."""
    start = datetime.now(timezone.utc) + timedelta(days=10)
    body = {"title": "Вечер джаза " + uuid.uuid4().hex[:6], "description": "Живой концерт джазового квартета: классика и авторские композиции.",
            "category_id": 1, "venue_id": venue_id, "start_at": at(base=start), "end_at": at(hours=3, base=start), "age_limit": 12}
    body.update(over)
    return body


def ticket_body(**over) -> dict:
    body = {"name": "Тип " + uuid.uuid4().hex[:5], "price": "1500.00", "quantity_total": 10, "max_per_order": 6}
    body.update(over)
    return body


def place(client, user, *pairs, **kw):
    """Создать заказ: place(client, user, (ticket_type_id, количество), ...)."""
    return call(client, "POST", "/orders", user, json={"items": [{"ticket_type_id": t, "quantity": q} for t, q in pairs]}, **kw)


def pay(client, user, order_id, token="tok_test_ok", **kw):
    return call(client, "POST", "/orders/%d/pay" % order_id, user, json={"method": "card", "gateway_token": token}, **kw)


def buy(client, user, *pairs):
    """Создать и оплатить заказ; возвращает оплаченный заказ."""
    order = place(client, user, *pairs)
    assert order.status_code == 201, order.text
    paid = pay(client, user, order.json()["id"])
    assert paid.status_code == 200, paid.text
    return paid.json()


def stock(ticket_type_id: int) -> int:
    return db(lambda c: c.exec_driver_sql("SELECT quantity_available FROM ticket_type WHERE id = %s", (ticket_type_id,)).fetchone()[0])


def event_row(event_id: int) -> dict:
    row = db(lambda c: c.exec_driver_sql("SELECT status::text, deleted_at, published_at, title FROM event WHERE id = %s", (event_id,)).fetchone())
    return {"status": row[0], "deleted_at": row[1], "published_at": row[2], "title": row[3]} if row else None


@contextmanager
def setting(key, value):
    """Временно меняет значение в расходной БД; восстанавливает его даже при исключении.

    Контексты с одинаковым ключом не предназначены для параллельных тестов. Триггер БД
    при восстановлении меняет updated_at и пишет аудит — полная изоляция здесь не обеспечена.
    """
    original = db(lambda c: c.exec_driver_sql(
        "SELECT setting_value FROM app_setting WHERE setting_key = %s", (key,),
    ).fetchone())
    db(lambda c: c.exec_driver_sql("""INSERT INTO app_setting (setting_key, setting_value) VALUES (%s, CAST(%s AS jsonb))
                                      ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value""", (key, json.dumps(value))))
    sysset.cache.invalidate()
    try:
        yield
    finally:
        try:
            if original is None:
                db(lambda c: c.exec_driver_sql("DELETE FROM app_setting WHERE setting_key = %s", (key,)))
            else:
                db(lambda c: c.exec_driver_sql("UPDATE app_setting SET setting_value = CAST(%s AS jsonb) WHERE setting_key = %s",
                                              (json.dumps(original[0]), key)))
        finally:
            sysset.cache.invalidate()


def errors_of(response) -> dict:
    """Ошибки полей ответа 422 в виде {поле: сообщение}."""
    assert response.status_code == 422, response.text
    return {e["field"]: e["message"] for e in response.json()["errors"]}


def ago(**delta) -> datetime:
    """Момент в прошлом (или в будущем при отрицательных значениях): ago(hours=2), ago(days=100), ago(minutes=-5)."""
    return datetime.now(timezone.utc) - timedelta(**delta)


def add_log(source_id: int, *, status=200, ms=100, cached=False, error=None, at=None, url="/log", user_id=None, attempt=1) -> None:
    """Строка журнала запросов к внешнему API напрямую в БД; `at` — момент (datetime или строка), по умолчанию — сейчас."""
    db(lambda c: c.exec_driver_sql("""
        INSERT INTO api_request_log (api_source_id, user_id, request_url, http_method, http_status, duration_ms, from_cache, attempt,
                                     error_message, created_at)
        VALUES (%s, %s, %s, 'GET', %s, %s, %s, %s, %s, COALESCE(CAST(%s AS timestamptz), now()))""",
                                   (source_id, user_id, url, status, ms, cached, attempt, error, at)))


def add_entry(source_id: int, *, status: str = "ok", fetched=None, expires=None, url: str = None, params: dict = None, body=None,
              hits: int = 0, last_hit=None, error: str = None, http_status: int = 200) -> int:
    """Запись кеша напрямую в БД с заданными сроками. `status`: ok, invalidated или error; свежесть определяет `expires`
    (по умолчанию через час, то есть запись свежая). Возвращает номер записи."""
    fetched = fetched or ago(hours=2)
    expires = expires or ago(hours=-1)
    url = url or "https://cache.example.com/" + uuid.uuid4().hex
    params = params or {}
    key = http.cache_key(url.split("?", 1)[0], params)                                     # тот же ключ, что у записей, созданных клиентом внешних API
    if status == "error":
        payload, error, http_status = None, error or "HTTP 500", http_status if http_status != 200 else 500
    else:
        payload = json.dumps({"v": uuid.uuid4().hex} if body is None else body)
    return db(lambda c: c.exec_driver_sql("""
        INSERT INTO api_cache (api_source_id, cache_key, request_url, request_params, response_body, http_status, status, error_message,
                               hit_count, fetched_at, expires_at, last_hit_at)
        VALUES (%s, %s, %s, CAST(%s AS jsonb), CAST(%s AS jsonb), %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                                          (source_id, key, url, json.dumps(params), payload, http_status, status, error, hits, fetched, expires,
                                           last_hit)).fetchone()[0])
