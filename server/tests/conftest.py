"""Общие настройки тестов. Тесты работают с настоящей БД PostgreSQL от имени роли afisha_app.

Строка подключения — в переменной AFISHA_TEST_DSN, например:
    postgresql+psycopg://afisha_app:ПАРОЛЬ@localhost:5432/afisha_test
Для тестов нужна БД, созданная скриптами каталога db/ (тестовая БД не должна совпадать с рабочей).
"""
import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TEST_DSN = os.environ.get("AFISHA_TEST_DSN")
if not TEST_DSN:
    pytest.skip("не задана переменная AFISHA_TEST_DSN (строка подключения к тестовой БД)", allow_module_level=True)

TMP = tempfile.mkdtemp(prefix="afisha_tests_")
ENV = {
    "AFISHA_DB_DSN": TEST_DSN,
    "AFISHA_SECRET_KEY": "test-secret-key-0123456789",
    "AFISHA_JWT_SECRET": "test-jwt-secret-0123456789-abcdefghijkl",
    "AFISHA_SCHEDULER": "0",
    "AFISHA_RATE_LIMIT": "0",
    "AFISHA_AUTH_RATE_LIMIT": "0",
    "AFISHA_LOG_DIR": os.path.join(TMP, "logs"),
    "AFISHA_DATA_DIR": os.path.join(TMP, "data"),
    "AFISHA_PAYMENT_MODE": "stub",
    "AFISHA_ENV": "dev",
    "AFISHA_NO_AUTOAPP": "1",
}
os.environ.update(ENV)

from fastapi.testclient import TestClient  # noqa: E402

from app.core import security  # noqa: E402
from app.core.config import load_settings  # noqa: E402
from app.db import session  # noqa: E402
from app.main import create_app  # noqa: E402

security.configure_hasher(time_cost=1, memory_cost=8, parallelism=1)  # быстрый Argon2id только для тестов

PASSWORD = "Test12345"
API = "/api/v1"


@pytest.fixture(scope="session")
def settings():
    return load_settings(dict(os.environ))


@pytest.fixture(scope="session")
def app(settings):
    return create_app(settings)


@pytest.fixture(scope="session")
def client(app):
    with TestClient(app, base_url="http://testserver") as c:
        yield c


def call(client, method, path, user=None, **kw):
    """Запрос к API от имени пользователя из make_user (или с явными headers)."""
    headers = kw.pop("headers", None) or (user["h"] if user else {})
    return client.request(method, API + path, headers=headers, **kw)


def scalar(sql, *params):
    """Первое значение первой строки запроса к тестовой БД (параметры в стиле %s)."""
    return db(lambda c: c.exec_driver_sql(sql, params).fetchone()[0])


def notifications_of(user_id, ntype):
    return db(lambda c: c.exec_driver_sql("SELECT title, body, event_id, order_id FROM notification WHERE user_id = %s AND notification_type = %s ORDER BY id",
                                          (user_id, ntype)).fetchall())


def uniq(prefix="u") -> str:
    return "%s%s" % (prefix, uuid.uuid4().hex[:10])


def db(fn, **kw):
    """Выполняет fn(conn) в транзакции напрямую в БД (подготовка данных для тестов)."""
    return session.run_tx(fn, **kw)


def auth_header(token: str) -> dict:
    return {"Authorization": "Bearer " + token}


@pytest.fixture()
def make_user(client):
    """Фабрика пользователей: регистрирует через API и возвращает словарь с токенами и заголовком."""
    def factory(role: str = "user", login: str = None, password: str = PASSWORD, two_factor: bool = True, **extra):
        login = login or uniq("t")
        body = {"login": login, "email": login + "@example.com", "full_name": "Тест Пользователь", "password": password}
        body.update(extra)
        r = client.post(API + "/auth/register", json=body)
        assert r.status_code == 201, r.text
        data = r.json()
        uid = data["user"]["id"]
        if role != "user":
            db(lambda c: c.exec_driver_sql("UPDATE user_account SET role_id = (SELECT id FROM user_role WHERE code = %s) WHERE id = %s",
                                           (role, uid)))
        if role == "admin" and two_factor:
            db(lambda c: c.exec_driver_sql("UPDATE user_account SET two_factor_enabled = true, two_factor_secret_enc = 'test' WHERE id = %s", (uid,)))
        return {"id": uid, "login": login, "password": password, "email": login + "@example.com",
                "access": data["access_token"], "refresh": data["refresh_token"], "h": auth_header(data["access_token"])}
    return factory


# ---------------------------------------------------------------- фабрики данных каталога

@pytest.fixture()
def make_venue():
    def factory(city_id: int = 1, name: str = None, address: str = None, latitude=None, longitude=None, capacity: int = 500,
                is_ready: bool = True) -> dict:
        name = name or uniq("Площадка ")
        address = address or "ул. Тестовая, %d" % (uuid.uuid4().int % 900 + 1)
        row = db(lambda c: c.exec_driver_sql(
            "INSERT INTO venue (city_id, name, address, latitude, longitude, capacity, is_ready) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (city_id, name, address, latitude, longitude, capacity, is_ready)).fetchone())
        return {"id": row[0], "name": name, "address": address, "city_id": city_id}
    return factory


@pytest.fixture()
def make_event():
    def factory(organizer_id: int, venue_id: int, title: str = None, category_id: int = 1, status: str = "published",
                start_in_hours: float = 24 * 7, duration_hours: float = 3, age_limit: int = 0, description: str = None,
                interest_ids=()) -> int:
        title = title or uniq("Мероприятие ")
        description = description if description is not None else "Описание мероприятия " + title

        def work(c):
            row = c.exec_driver_sql("""
                INSERT INTO event (organizer_id, venue_id, category_id, title, description, start_at, end_at, age_limit, status, published_at)
                VALUES (%s, %s, %s, %s, %s, now() + make_interval(secs => CAST(%s AS double precision)),
                        now() + make_interval(secs => CAST(%s AS double precision)), %s,
                        CAST(%s AS event_status), CASE WHEN %s = 'published' THEN now() END) RETURNING id
            """, (organizer_id, venue_id, category_id, title, description, start_in_hours * 3600,
                  (start_in_hours + duration_hours) * 3600, age_limit, status, status)).fetchone()
            for interest_id in interest_ids:
                c.exec_driver_sql("INSERT INTO event_interest (event_id, interest_id) VALUES (%s, %s)", (row[0], interest_id))
            return row[0]
        return db(work)
    return factory


@pytest.fixture()
def make_ticket_type():
    def factory(event_id: int, name: str = "Стандарт", price=500, quantity_total: int = 10, quantity_available: int = None,
                max_per_order: int = 6, sales_start_hours=None, sales_end_hours=None, is_active: bool = True) -> int:
        available = quantity_total if quantity_available is None else quantity_available
        row = db(lambda c: c.exec_driver_sql("""
            INSERT INTO ticket_type (event_id, name, price, quantity_total, quantity_available, max_per_order, is_active,
                                     sales_start_at, sales_end_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s,
                    now() + make_interval(secs => CAST(%s AS double precision)),
                    now() + make_interval(secs => CAST(%s AS double precision)))
            RETURNING id
        """, (event_id, name, price, quantity_total, available, max_per_order, is_active,
              None if sales_start_hours is None else sales_start_hours * 3600,
              None if sales_end_hours is None else sales_end_hours * 3600)).fetchone())
        return row[0]
    return factory


def add_review(user_id: int, event_id: int, rating: int = 5, status: str = "approved", content: str = None,
               moderator_id: int = None) -> int:
    content = content or "Хорошее мероприятие, всё организовано отлично, рекомендую."
    reason = "Не соответствует правилам" if status == "rejected" else None

    def work(c):
        return c.exec_driver_sql("""
            INSERT INTO review (user_id, event_id, rating, content, status, moderated_by, moderated_at, reject_reason)
            VALUES (%s, %s, %s, %s, CAST(%s AS review_status), CAST(%s AS bigint), CASE WHEN CAST(%s AS bigint) IS NULL THEN NULL ELSE now() END, %s) RETURNING id
        """, (user_id, event_id, rating, content, status, moderator_id, moderator_id, reason)).fetchone()[0]
    return db(work)


def buy_ticket(user_id: int, ticket_type_id: int, quantity: int = 1, status: str = "paid") -> int:
    """Тестовый заказ напрямую в БД; у оплаченных и возвращённых заказов есть соответствующие билеты.

    Это фабрика данных, а не проверка API покупки: она не изменяет остатки билетов.
    """
    def work(c):
        price = c.exec_driver_sql("SELECT price FROM ticket_type WHERE id = %s", (ticket_type_id,)).fetchone()[0]
        order_id = c.exec_driver_sql("""
            INSERT INTO order_header (user_id, status, total_amount, payment_method, paid_at, expires_at, cancelled_at)
            VALUES (%s, CAST(%s AS order_status), %s, 'card', CASE WHEN %s IN ('paid', 'completed', 'refunded') THEN now() END,
                    CASE WHEN %s = 'new' THEN now() + interval '15 minutes' END,
                    CASE WHEN %s IN ('cancelled', 'refunded') THEN now() END) RETURNING id
        """, (user_id, status, price * quantity, status, status, status)).fetchone()[0]
        item_id = c.exec_driver_sql(
            "INSERT INTO order_item (order_id, ticket_type_id, quantity, unit_price) VALUES (%s, %s, %s, %s) RETURNING id",
            (order_id, ticket_type_id, quantity, price),
        ).fetchone()[0]
        if status in ("paid", "completed", "refunded"):
            ticket_status = "cancelled" if status == "refunded" else "valid"
            for _ in range(quantity):
                c.exec_driver_sql(
                    "INSERT INTO ticket (order_item_id, ticket_code, status) VALUES (%s, %s, CAST(%s AS ticket_status))",
                    (item_id, uuid.uuid4().hex[:16].upper(), ticket_status),
                )
        return order_id
    return db(work)


# ---------------------------------------------------------------- магазин: организатор, мероприятия, заказы (выгрузка, планировщик)

EKB = 4                    # Екатеринбург, UTC+5: местное время отличается от московского


def make_order(buyer_id: int, items, status: str = "paid", tickets: bool = True) -> dict:
    """Заказ напрямую в БД: items — список (тип билета, количество); для оплаченных создаются билеты с кодами."""
    def work(c):
        prices = {tt: c.exec_driver_sql("SELECT price FROM ticket_type WHERE id = %s", (tt,)).fetchone()[0] for tt, _ in items}
        total = sum(prices[tt] * qty for tt, qty in items)
        order_id, number = c.exec_driver_sql("""
            INSERT INTO order_header (user_id, status, total_amount, payment_method, paid_at, expires_at, cancelled_at, cancel_reason)
            VALUES (%s, CAST(%s AS order_status), %s, 'wallet', CASE WHEN %s IN ('paid', 'completed', 'refunded') THEN now() END,
                    CASE WHEN %s = 'new' THEN now() + interval '15 minutes' END,
                    CASE WHEN %s IN ('cancelled', 'refunded') THEN now() END,
                    CASE WHEN %s IN ('cancelled', 'refunded') THEN 'Передумал' END)
            RETURNING id, order_number""", (buyer_id, status, total, status, status, status, status)).fetchone()
        codes = []
        for tt, qty in items:
            item_id = c.exec_driver_sql("INSERT INTO order_item (order_id, ticket_type_id, quantity, unit_price) VALUES (%s, %s, %s, %s) RETURNING id",
                                        (order_id, tt, qty, prices[tt])).fetchone()[0]
            if tickets and status in ("paid", "completed"):
                for _ in range(qty):
                    code = "TC" + uuid.uuid4().hex[:10].upper()
                    c.exec_driver_sql("INSERT INTO ticket (order_item_id, ticket_code) VALUES (%s, %s)", (item_id, code))
                    codes.append(code)
        return {"id": order_id, "number": number, "codes": codes, "total": total}
    return db(work)


@pytest.fixture()
def shop(make_user, make_venue, make_event, make_ticket_type):
    """Организатор с тремя мероприятиями, чужое мероприятие, покупатели и заказы.

    E1 «Джаз» (опубликовано, Москва): типы «Партер» 1500 × 10 и «Балкон» 800 × 5; E2 (черновик, Москва, без билетов);
    E3 (отменено, Екатеринбург); чужое мероприятие E4 с одним оплаченным заказом. Заказы на E1: оплачен (2 Партер + 1 Балкон),
    ожидает оплаты (1 Партер), отменён (1 Балкон)."""
    org, other, admin = make_user("organizer"), make_user("organizer"), make_user("admin")
    ivan, anna = make_user("user", full_name="Иван Петров"), make_user("user", full_name="Анна Смирнова")
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET phone = '+79991234567' WHERE id = %s", (ivan["id"],)))
    msk, ekb = make_venue(name=uniq("Зал "), address="ул. Арбат, 1", capacity=300), make_venue(city_id=EKB, name=uniq("Клуб "))
    tag = uniq("Ж")
    e1 = make_event(org["id"], msk["id"], title="Джаз-вечер " + tag, category_id=1, status="published", interest_ids=(1,))
    e2 = make_event(org["id"], msk["id"], title="Черновик " + tag, category_id=2, status="draft")
    e3 = make_event(org["id"], ekb["id"], title="Отменённый " + tag, category_id=1, status="cancelled")
    e4 = make_event(other["id"], msk["id"], title="Чужой " + tag, status="published")
    parter = make_ticket_type(e1, "Партер", 1500, 10, 7)
    balkon = make_ticket_type(e1, "Балкон", 800, 5, 4)
    make_ticket_type(e1, "Архивный", 100, 3, 3, is_active=False)
    foreign = make_ticket_type(e4, "Чужой тип", 100, 3, 3)
    paid = make_order(ivan["id"], [(parter, 2), (balkon, 1)], "paid")
    new = make_order(anna["id"], [(parter, 1)], "new")
    cancelled = make_order(anna["id"], [(balkon, 1)], "cancelled")
    foreign_order = make_order(ivan["id"], [(foreign, 1)], "paid")
    return {"org": org, "other": other, "admin": admin, "ivan": ivan, "anna": anna, "msk": msk, "ekb": ekb, "tag": tag,
            "e1": e1, "e2": e2, "e3": e3, "e4": e4, "parter": parter, "balkon": balkon, "foreign": foreign,
            "paid": paid, "new": new, "cancelled": cancelled, "foreign_order": foreign_order}


# ---------------------------------------------------------------- администрирование: внешние источники и кеш

@pytest.fixture()
def admin(make_user):
    """Администратор с включённой двухфакторной проверкой."""
    return make_user("admin")


@pytest.fixture()
def net(client):
    """Подменяет транспорт клиента внешних API «сервером без сети»; после теста возвращает боевой транспорт."""
    from app.integrations import http
    from tests.netfake import FakeNet

    fake = FakeNet().install()
    yield fake
    http.reset()


@pytest.fixture()
def make_source(client, admin):
    """Создаёт источник через API; после теста удаляет его (кеш и журнал запросов уходят каскадом)."""
    created = []

    def factory(**over):
        code = over.pop("code", None) or uniq("s")
        body = {"code": code, "name": "Тестовый " + code, "base_url": "https://api.%s.example.com/v1" % code}
        body.update(over)
        r = call(client, "POST", "/admin/api-sources", admin, json=body)
        assert r.status_code == 201, r.text
        created.append(r.json()["id"])
        return r.json()

    yield factory
    from app.integrations import http

    for source_id in created:
        db(lambda c, i=source_id: c.exec_driver_sql("DELETE FROM api_source WHERE id = %s", (i,)))
    http.invalidate_sources()
