"""Справочники (методы 80–83): категории, интересы, площадки, города — права, список со счётчиками ссылок, создание,
изменение с If-Match, удаление только без ссылок, мягкое удаление площадок, гонки с созданием мероприятий."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.dictionaries import slugify
from tests.conftest import call, db, scalar, uniq
from tests.helpers import errors_of, event_body, ticket_body

CATALOGS = ("categories", "interests", "venues", "cities")
NOT_FOUND = {"categories": "Категория не найдена", "interests": "Интерес не найден", "venues": "Площадка не найдена", "cities": "Город не найден"}


@pytest.fixture()
def org(make_user):
    return make_user("organizer")


@pytest.fixture()
def admin(make_user):
    return make_user("admin")


@pytest.fixture()
def buyer(make_user):
    return make_user()


@pytest.fixture()
def moderator(make_user):
    return make_user("moderator")


def sql(query, *params):
    return db(lambda c: c.exec_driver_sql(query, params))


def add(client, user, catalog, **body):
    r = call(client, "POST", "/catalogs/" + catalog, user, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def category(client, admin, **over):
    over.setdefault("name", uniq("Кат "))
    return add(client, admin, "categories", **over)


def interest(client, user, category_id, **over):
    over.setdefault("name", uniq("Инт "))
    return add(client, user, "interests", category_id=category_id, **over)


def venue(client, user, **over):
    over.setdefault("name", uniq("Зал "))
    over.setdefault("address", "ул. Тестовая, 1")
    over.setdefault("city_id", 1)
    return add(client, user, "venues", **over)


def city(client, admin, **over):
    over.setdefault("name", uniq("Город "))
    return add(client, admin, "cities", **over)


def listing(client, user, catalog, **params):
    r = call(client, "GET", "/catalogs/" + catalog, user, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def record(client, user, catalog, name):
    """Запись по точному названию (метода «одна запись» в API нет — ищем через q)."""
    found = [i for i in listing(client, user, catalog, q=name, page_size=100)["items"] if i["name"] == name]
    assert len(found) == 1, (catalog, name, found)
    return found[0]


def patch(client, user, catalog, item_id, body, **headers):
    return call(client, "PATCH", "/catalogs/%s/%d" % (catalog, item_id), user, json=body, headers={**user["h"], **headers})


def delete(client, user, catalog, item_id, **headers):
    return call(client, "DELETE", "/catalogs/%s/%d" % (catalog, item_id), user, headers={**user["h"], **headers})


# ---------------------------------------------------------------- доступ

def test_guest_is_not_authenticated(client):
    for method, path in (("GET", "/catalogs/categories"), ("POST", "/catalogs/venues"), ("PATCH", "/catalogs/cities/1"), ("DELETE", "/catalogs/interests/1")):
        r = call(client, method, path, json={"name": "Тест"} if method in ("POST", "PATCH") else None)
        assert r.status_code == 401, (method, path, r.text)


@pytest.mark.parametrize("name", CATALOGS)
def test_buyer_and_moderator_are_forbidden_everywhere(client, buyer, moderator, name):
    """Читать справочники «для редактирования» могут только организатор и администратор (пара read у всех есть — ею доступ не даётся)."""
    for user in (buyer, moderator):
        for method, path, body in (("GET", "/catalogs/%s" % name, None), ("POST", "/catalogs/%s" % name, {"name": "Тест"}),
                                   ("PATCH", "/catalogs/%s/1" % name, {"name": "Тест"}), ("DELETE", "/catalogs/%s/1" % name, None)):
            r = call(client, method, path, user, json=body)
            assert r.status_code == 403, (name, method, r.text)


def test_organizer_reads_everything_but_edits_only_interests_and_venues(client, org, admin):
    for name in CATALOGS:
        assert call(client, "GET", "/catalogs/" + name, org).status_code == 200
    for name, body in (("categories", {"name": uniq("Кат ")}), ("cities", {"name": uniq("Город ")})):
        assert call(client, "POST", "/catalogs/" + name, org, json=body).status_code == 403, name
        assert patch(client, org, name, 1, {"name": uniq("Новое ")}).status_code == 403, name
        assert delete(client, org, name, 1).status_code == 403, name
    cat = category(client, admin)
    assert interest(client, org, cat["id"])["category_id"] == cat["id"]
    assert venue(client, org)["city_id"] == 1
    assert scalar("SELECT count(*) FROM category WHERE id = 1 AND name = 'Концерты'") == 1       # отказ не изменил данные


def test_unknown_catalog_and_unknown_record_are_404(client, admin):
    r = call(client, "GET", "/catalogs/unicorns", admin)
    assert r.status_code == 404 and r.json()["detail"] == "Справочник не найден"
    assert call(client, "POST", "/catalogs/unicorns", admin, json={"name": "Тест"}).status_code == 404
    for name, text in NOT_FOUND.items():
        for response in (patch(client, admin, name, 999999999, {"name": "Тест"}), delete(client, admin, name, 999999999)):
            assert response.status_code == 404 and response.json()["detail"] == text, (name, response.text)


# ---------------------------------------------------------------- список

def test_list_items_carry_flags_references_and_version(client, admin, org):
    cat = category(client, admin, description="Тест")
    item = record(client, admin, "categories", cat["name"])
    assert item == {**cat, "references": {}, "references_total": 0}
    assert (item["can_edit"], item["can_delete"]) == (True, True) and item["etag"].startswith('W/"')
    for_org = record(client, org, "categories", cat["name"])
    assert (for_org["can_edit"], for_org["can_delete"]) == (False, False)                 # организатор категории не правит
    ven = venue(client, org)
    assert record(client, org, "venues", ven["name"])["can_delete"] is True
    assert record(client, admin, "cities", "Москва")["references_total"] > 0
    prefix = uniq("Страница ")
    created = [category(client, admin, name="%s %02d" % (prefix, i)) for i in range(10)]
    page = listing(client, admin, "categories", q=prefix, page_size=3)
    assert (page["page_size"], len(page["items"]), page["total"], page["pages"]) == (3, 3, 10, 4)
    pages = [page] + [listing(client, admin, "categories", q=prefix, page_size=3, page=i) for i in range(2, 5)]
    assert [len(p["items"]) for p in pages] == [3, 3, 3, 1]
    assert {item["id"] for p in pages for item in p["items"]} == {item["id"] for item in created}


def test_category_references_are_counted(client, admin, org, make_user, make_venue, make_event):
    cat = category(client, admin)
    interest(client, org, cat["id"])
    place = make_venue()
    make_event(org["id"], place["id"], category_id=cat["id"])
    in_trash = make_event(org["id"], place["id"], category_id=cat["id"])
    sql("UPDATE event SET deleted_at = now() WHERE id = %s", in_trash)
    sql("INSERT INTO subscription (user_id, category_id) VALUES (%s, %s)", make_user()["id"], cat["id"])
    item = record(client, admin, "categories", cat["name"])
    assert item["references"] == {"events": 2, "interests": 1, "subscriptions": 1}          # мероприятие в корзине тоже держит категорию
    assert item["references_total"] == 4 and item["can_delete"] is False


def test_interest_references_are_counted(client, admin, org, make_user, make_venue, make_event):
    cat = category(client, admin)
    topic = interest(client, org, cat["id"])
    make_event(org["id"], make_venue()["id"], category_id=cat["id"], interest_ids=[topic["id"]])
    fan = make_user()
    sql("INSERT INTO user_interest (user_id, interest_id) VALUES (%s, %s)", fan["id"], topic["id"])
    sql("INSERT INTO subscription (user_id, interest_id) VALUES (%s, %s)", fan["id"], topic["id"])
    item = record(client, org, "interests", topic["name"])
    assert item["references"] == {"events": 1, "users": 1, "subscriptions": 1} and item["category_name"] == cat["name"]
    assert item["references_total"] == 3 and item["can_delete"] is False


def test_venue_references_count_only_events_outside_the_trash(client, org, make_event):
    ven = venue(client, org)
    assert record(client, org, "venues", ven["name"])["references"] == {}
    live = make_event(org["id"], ven["id"])
    trashed = make_event(org["id"], ven["id"])
    sql("UPDATE event SET deleted_at = now() WHERE id = %s", trashed)
    item = record(client, org, "venues", ven["name"])
    assert item["references"] == {"events": 1} and item["can_delete"] is False
    sql("UPDATE event SET deleted_at = now() WHERE id = %s", live)
    assert record(client, org, "venues", ven["name"])["can_delete"] is True


def test_city_references_include_deleted_venues_and_residents(client, admin, org, make_user):
    town = city(client, admin)
    resident = make_user()
    sql("UPDATE user_account SET city_id = %s WHERE id = %s", town["id"], resident["id"])
    kept = venue(client, org, city_id=town["id"])
    gone = venue(client, org, city_id=town["id"], name=uniq("Старый зал "))
    assert delete(client, org, "venues", gone["id"]).status_code == 204
    item = record(client, admin, "cities", town["name"])
    assert item["references"] == {"venues": 1, "deleted_venues": 1, "users": 1}              # удалённая площадка тоже держит город (FK)
    assert kept["id"] != gone["id"] and item["can_delete"] is False


def test_search_filters_sorting_and_paging(client, admin, org):
    tag = uniq("zz")
    alpha, beta = category(client, admin, name="Альфа " + tag), category(client, admin, name="Бета " + tag)
    first = interest(client, org, alpha["id"], name="Аккорд " + tag)
    second = interest(client, org, alpha["id"], name="Бас " + tag)
    third = interest(client, org, beta["id"], name="Вальс " + tag)

    def ids(**params):
        return [i["id"] for i in listing(client, org, "interests", **params)["items"]]

    assert ids(q=tag) == [first["id"], second["id"], third["id"]]                              # по категории, затем по названию
    assert ids(q=tag, category_id=alpha["id"]) == [first["id"], second["id"]]
    assert ids(q=tag, sort="-name") == [third["id"], second["id"], first["id"]]
    assert ids(q="Бета " + tag) == [third["id"]]                                               # поиск и по названию категории
    assert ids(q=second["slug"]) == [second["id"]]
    assert ids(q="%") == [] and ids(q="_") == []                                               # служебные символы LIKE не работают как маски
    paged = listing(client, org, "interests", q=tag, page_size=2, page=2)
    assert (len(paged["items"]), paged["total"], paged["pages"]) == (1, 3, 2)
    bad = call(client, "GET", "/catalogs/interests", org, params={"sort": "bogus"})
    assert bad.status_code == 422 and errors_of(bad)["sort"].startswith("Сортировка по полю «bogus» недоступна")

    zoo = venue(client, org, name="Зал " + tag, address="ул. Альфа %s, 1" % tag, capacity=300)
    far = venue(client, org, name="Клуб " + tag, address="ул. Бета %s, 2" % tag, city_id=4, capacity=100, is_ready=False)
    off = venue(client, org, name="Дом " + tag, address="ул. Гамма %s, 3" % tag, capacity=500, is_ready=False)

    def venue_ids(**params):
        return [i["id"] for i in listing(client, org, "venues", **params)["items"]]

    assert venue_ids(q=tag, sort="name") == [off["id"], zoo["id"], far["id"]]                  # Дом, Зал, Клуб
    assert venue_ids(q=tag, city_id=1, sort="-capacity") == [off["id"], zoo["id"]]
    assert sorted(venue_ids(q=tag, ready="false")) == sorted([far["id"], off["id"]])
    assert venue_ids(q=tag, ready="true") == [zoo["id"]]
    assert venue_ids(q="Бета %s" % tag) == [far["id"]]                                          # поиск по адресу
    assert venue_ids(q=tag, sort="city") == [far["id"], zoo["id"], off["id"]]                  # Екатеринбург, затем Москва (по номеру)

    live, closed = city(client, admin, name="Живой " + tag), city(client, admin, name="Закрытый " + tag, is_active=False)
    assert [i["id"] for i in listing(client, org, "cities", q=tag, active="false")["items"]] == [closed["id"]]
    assert [i["id"] for i in listing(client, org, "cities", q=tag, active="true")["items"]] == [live["id"]]
    # фильтры чужих справочников игнорируются
    same = listing(client, org, "categories", q=tag)["total"]
    assert listing(client, org, "categories", q=tag, city_id=5, ready="true", active="false", category_id=3)["total"] == same == 2


def test_deleted_venues_disappear_from_the_list(client, org):
    ven = venue(client, org)
    assert delete(client, org, "venues", ven["id"]).status_code == 204
    assert listing(client, org, "venues", q=ven["name"])["total"] == 0


# ---------------------------------------------------------------- добавление

def test_create_category_builds_code_and_order(client, admin):
    tag = uniq("")
    top = listing(client, admin, "categories", sort="-sort_order", page_size=1)["items"][0]["sort_order"]
    r = call(client, "POST", "/catalogs/categories", admin, json={"name": "  Ёж-фестиваль %s  " % tag, "description": "  Описание  ", "external_slug": "ezh"})
    assert r.status_code == 201, r.text
    item = r.json()
    assert (item["name"], item["slug"], item["description"], item["external_slug"]) == ("Ёж-фестиваль " + tag, "ezh-festival-" + tag, "Описание", "ezh")
    assert item["sort_order"] == min(32767, top + 10) and item["etag"] == r.headers["ETag"]
    assert (item["references"], item["can_edit"], item["can_delete"]) == ({}, True, True)
    own = category(client, admin, slug="code-" + tag, sort_order=5, description="")
    assert (own["slug"], own["sort_order"], own["description"]) == ("code-" + tag, 5, None)


def test_create_category_rejects_duplicates(client, admin):
    tag = uniq("")
    first = category(client, admin, name="Ёж " + tag)
    assert errors_of(call(client, "POST", "/catalogs/categories", admin, json={"name": "ёж " + tag.upper()}))["name"] == "Такое название уже есть"
    taken = errors_of(call(client, "POST", "/catalogs/categories", admin, json={"name": uniq("Другая "), "slug": first["slug"]}))
    assert taken["slug"] == "Код категории уже занят"
    twin = category(client, admin, name="Еж " + tag)                                          # тот же перевод — код получает номер
    assert (first["slug"], twin["slug"]) == ("ezh-" + tag, "ezh-%s-2" % tag)
    third = category(client, admin, name="Её ж " + tag)
    assert third["slug"] != twin["slug"]


def test_create_interest(client, admin, org):
    one, two = category(client, admin), category(client, admin)
    tag = uniq("")
    jazz = interest(client, org, one["id"], name="Джаз " + tag)
    assert (jazz["category_name"], jazz["slug"]) == (one["name"], "dzhaz-" + tag)
    assert errors_of(call(client, "POST", "/catalogs/interests", org, json={"category_id": one["id"], "name": "джаз " + tag}))["name"] == "Такое название уже есть"
    assert interest(client, org, two["id"], name="Джаз " + tag)["slug"] == "dzhaz-%s-2" % tag      # в другой категории название допустимо
    missing = errors_of(call(client, "POST", "/catalogs/interests", org, json={"category_id": 999999999, "name": "Новый интерес"}))
    assert missing == {"category_id": "Категория не найдена"}
    assert errors_of(call(client, "POST", "/catalogs/interests", org, json={"category_id": one["id"], "name": "Другой", "slug": jazz["slug"]}))["slug"] == "Код интереса уже занят"


def test_create_venue(client, org):
    tag = uniq("")
    body = {"city_id": 1, "name": "  Клуб " + tag, "address": "ул. Тверская, 7", "latitude": "55.7558264", "longitude": 37.6173,
            "capacity": 250, "phone": "+7 (495) 123-45-67", "website_url": "https://example.com", "description": "Описание", "is_ready": False}
    r = call(client, "POST", "/catalogs/venues", org, json=body)
    assert r.status_code == 201, r.text
    item = r.json()
    assert (item["name"], item["city_name"], item["latitude"], item["longitude"], item["capacity"], item["is_ready"], item["is_external"]) == (
        "Клуб " + tag, "Москва", 55.755826, 37.6173, 250, False, False)                          # лишние знаки координат отброшены
    assert item["geocoded_at"] and item["created_at"] and item["phone"] == "+7 (495) 123-45-67"
    bare = venue(client, org)
    assert (bare["latitude"], bare["longitude"], bare["capacity"], bare["geocoded_at"], bare["is_ready"]) == (None, None, None, None, True)
    # тот же город, название и адрес — повтор; другой адрес — нет; в другом городе — нет
    same = {"city_id": 1, "name": "КЛУБ " + tag, "address": "УЛ. ТВЕРСКАЯ, 7"}
    assert errors_of(call(client, "POST", "/catalogs/venues", org, json=same))["name"] == "Площадка с таким названием и адресом в этом городе уже есть"
    assert call(client, "POST", "/catalogs/venues", org, json={**same, "address": "ул. Тверская, 9"}).status_code == 201
    assert call(client, "POST", "/catalogs/venues", org, json={**same, "city_id": 2}).status_code == 201


def test_create_venue_field_rules(client, org):
    def errors(**over):
        return errors_of(call(client, "POST", "/catalogs/venues", org, json={"city_id": 1, "name": uniq("Зал "), "address": "ул. Тестовая, 1", **over}))

    assert errors(address="ул") == {"address": "Укажите адрес"}
    assert errors(latitude=55.7) == {"longitude": "Укажите широту и долготу вместе"}
    assert errors(longitude=37.6) == {"latitude": "Укажите широту и долготу вместе"}
    assert errors(latitude=91, longitude=0) == {"latitude": "Широта — число от -90 до 90"}
    assert errors(latitude=0, longitude="abc") == {"longitude": "Долгота — число от -180 до 180"}
    assert errors(capacity=0) == {"capacity": "Вместимость должна быть больше нуля"}
    assert errors(capacity=1.5) == {"capacity": "Ожидается целое число"}
    assert errors(capacity=2000000) == {"capacity": "Вместимость — не больше 1 000 000"}
    assert errors(website_url="example.com") == {"website_url": "Ссылка должна начинаться с http:// или https:// (до 255 символов)"}
    assert "Телефон" in errors(phone="звоните")["phone"]
    assert errors(city_id=999999999) == {"city_id": "Город не найден"}
    several = errors(address="", capacity=-5, latitude=500, longitude=0, website_url="x")
    assert set(several) == {"address", "capacity", "latitude", "website_url"}                  # все ошибки сразу
    ok = call(client, "POST", "/catalogs/venues", org, json={"city_id": 1, "name": uniq("Зал "), "address": "ул. Тестовая, 1", "capacity": "120", "latitude": "", "longitude": ""})
    assert ok.status_code == 201 and ok.json()["capacity"] == 120 and ok.json()["latitude"] is None


def test_create_city(client, admin):
    tag = uniq("")
    plain = city(client, admin, name="Нижний Новгород " + tag)
    assert (plain["slug"], plain["country_code"], plain["timezone"], plain["is_active"], plain["latitude"]) == ("nizhniy-novgorod-" + tag, "RU", "Europe/Moscow", True, None)
    full = city(client, admin, name="Минск " + tag, slug="mn-" + tag, country_code="by", timezone="Europe/Minsk", latitude=53.9, longitude="27.5667", is_active=False)
    assert (full["slug"], full["country_code"], full["timezone"], full["latitude"], full["longitude"], full["is_active"]) == ("mn-" + tag, "BY", "Europe/Minsk", 53.9, 27.5667, False)
    assert errors_of(call(client, "POST", "/catalogs/cities", admin, json={"name": "МИНСК " + tag}))["name"] == "Такое название уже есть"
    assert errors_of(call(client, "POST", "/catalogs/cities", admin, json={"name": uniq("Город "), "slug": "mn-" + tag}))["slug"] == "Код города уже занят"
    assert errors_of(call(client, "POST", "/catalogs/cities", admin, json={"name": uniq("Город "), "timezone": "Mars/Base"}))["timezone"].startswith("Часовой пояс не найден")
    assert errors_of(call(client, "POST", "/catalogs/cities", admin, json={"name": uniq("Город "), "country_code": "russia"}))["country_code"].startswith("Код страны")
    assert errors_of(call(client, "POST", "/catalogs/cities", admin, json={"name": uniq("Город "), "latitude": 10}))["longitude"] == "Укажите широту и долготу вместе"


@pytest.mark.parametrize("name,body", [("categories", {}), ("interests", {"category_id": 1}), ("venues", {"city_id": 1, "address": "ул. Тестовая, 1"}), ("cities", {})])
def test_name_rules_are_the_same_everywhere(client, admin, name, body):
    for wrong in ("", " ", "а", None, 123):
        errors = errors_of(call(client, "POST", "/catalogs/" + name, admin, json={**body, "name": wrong}))
        assert errors == {"name": "Введите название (от 2 символов)"}, (name, wrong, errors)
    assert errors_of(call(client, "POST", "/catalogs/" + name, admin, json=body))["name"] == "Поле обязательно"
    assert errors_of(call(client, "POST", "/catalogs/" + name, admin, json={**body, "name": "я" * 151}))["name"].startswith("Название — не длиннее")


def test_unknown_and_foreign_fields_are_rejected(client, admin):
    r = call(client, "POST", "/catalogs/categories", admin, json={"name": uniq("Кат "), "capacity": 10, "colour": "red"})
    assert errors_of(r) == {"capacity": "Неизвестное поле", "colour": "Неизвестное поле"}
    assert errors_of(call(client, "POST", "/catalogs/cities", admin, json={"name": uniq("Город "), "address": "ул. Тестовая, 1"})) == {"address": "Неизвестное поле"}
    assert call(client, "POST", "/catalogs/categories", admin, json=["name"]).status_code == 422
    assert call(client, "POST", "/catalogs/categories", admin, content=b"{broken", headers={**admin["h"], "Content-Type": "application/json"}).status_code == 422
    typed = errors_of(call(client, "POST", "/catalogs/venues", admin, json={"city_id": "один", "name": uniq("Зал "), "address": "ул. Тестовая, 1", "is_ready": "может быть"}))
    assert set(typed) == {"city_id", "is_ready"}


def test_slugify():
    assert slugify("Нижний Новгород", 30) == "nizhniy-novgorod"
    assert slugify("Щёки!", 30) == "shcheki"
    assert slugify("ёлка & палка", 30) == "elka-palka"
    assert slugify("Café Au Lait", 30) == "caf-au-lait"
    assert slugify("  --  ", 30) == "item" and slugify("", 30, "x") == "x"
    assert slugify("Очень длинное название справочника", 12) == "ochen-dlinno" and len(slugify("я" * 100, 30)) <= 30


# ---------------------------------------------------------------- изменение

def test_patch_changes_only_given_fields_and_clears_optional_ones(client, admin):
    cat = category(client, admin, description="Старое описание", external_slug="old-code")
    r = patch(client, admin, "categories", cat["id"], {"description": "Новое описание"})
    assert r.status_code == 200 and r.json()["description"] == "Новое описание"
    assert (r.json()["name"], r.json()["slug"], r.json()["external_slug"], r.json()["sort_order"]) == (cat["name"], cat["slug"], "old-code", cat["sort_order"])
    assert r.headers["ETag"] == r.json()["etag"] != cat["etag"]
    cleared = patch(client, admin, "categories", cat["id"], {"description": None, "external_slug": ""}).json()
    assert (cleared["description"], cleared["external_slug"]) == (None, None)
    for field, wrong in (("name", None), ("slug", None), ("sort_order", None), ("name", " ")):
        assert field in errors_of(patch(client, admin, "categories", cat["id"], {field: wrong})), (field, wrong)
    assert errors_of(patch(client, admin, "categories", cat["id"], {})) == {None: "Передайте хотя бы одно изменяемое поле"}
    assert errors_of(patch(client, admin, "categories", cat["id"], {"sort_order": 40000}))["sort_order"] == "Значение должно быть не больше 32767"
    assert patch(client, admin, "categories", cat["id"], {"sort_order": 0, "name": "  Новое имя " + uniq("")}).json()["sort_order"] == 0


def test_noop_patch_keeps_version_and_writes_nothing_to_audit(client, org):
    ven = venue(client, org, capacity=100, latitude=55.1, longitude=37.2)
    audit = lambda: scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'venue' AND entity_id = %s", ven["id"])
    before = audit()
    same = patch(client, org, "venues", ven["id"], {"name": ven["name"], "capacity": 100, "latitude": "55.100000", "longitude": 37.2, "is_ready": True})
    assert same.status_code == 200 and same.json()["etag"] == ven["etag"] and same.json()["geocoded_at"] == ven["geocoded_at"]
    assert audit() == before                                                                  # UPDATE не выполнялся: журнал не засорён
    assert patch(client, org, "venues", ven["id"], {"phone": "+79990001122"}).status_code == 200
    assert audit() == before + 1


def test_rename_ignores_itself_but_not_neighbours(client, admin):
    tag = uniq("")
    one, two = category(client, admin, name="Один " + tag), category(client, admin, name="Два " + tag)
    assert patch(client, admin, "categories", one["id"], {"name": "ОДИН " + tag}).status_code == 200             # свой регистр — не повтор
    assert errors_of(patch(client, admin, "categories", two["id"], {"name": "один " + tag}))["name"] == "Такое название уже есть"
    assert errors_of(patch(client, admin, "categories", two["id"], {"slug": one["slug"]}))["slug"] == "Код категории уже занят"
    assert patch(client, admin, "categories", two["id"], {"slug": two["slug"]}).status_code == 200                # свой код — не повтор
    renamed = patch(client, admin, "categories", two["id"], {"slug": "new-" + tag}).json()
    assert renamed["slug"] == "new-" + tag


def test_interest_can_move_between_categories(client, admin, org):
    tag = uniq("")
    one, two = category(client, admin), category(client, admin)
    topic = interest(client, org, one["id"], name="Тема " + tag)
    interest(client, org, two["id"], name="Тема " + tag)
    clash = patch(client, org, "interests", topic["id"], {"category_id": two["id"]})
    assert errors_of(clash)["name"] == "Такое название уже есть"                              # в новой категории такая тема уже есть
    moved = patch(client, org, "interests", topic["id"], {"category_id": two["id"], "name": "Другая тема " + tag})
    assert moved.status_code == 200 and (moved.json()["category_id"], moved.json()["category_name"]) == (two["id"], two["name"])
    assert errors_of(patch(client, org, "interests", topic["id"], {"category_id": 999999999})) == {"category_id": "Категория не найдена"}


def test_patch_venue_coordinates_and_geocoding_time(client, org):
    ven = venue(client, org)
    assert errors_of(patch(client, org, "venues", ven["id"], {"latitude": 55.7})) == {"longitude": "Укажите широту и долготу вместе"}
    placed = patch(client, org, "venues", ven["id"], {"latitude": 55.75, "longitude": 37.61}).json()
    assert (placed["latitude"], placed["longitude"]) == (55.75, 37.61) and placed["geocoded_at"]
    stamp = placed["geocoded_at"]
    assert patch(client, org, "venues", ven["id"], {"latitude": "55.750000", "longitude": 37.61}).json()["geocoded_at"] == stamp      # без изменений
    moved = patch(client, org, "venues", ven["id"], {"latitude": 59.9, "longitude": 30.3}).json()
    assert moved["geocoded_at"] > stamp
    assert errors_of(patch(client, org, "venues", ven["id"], {"longitude": None})) == {"longitude": "Укажите широту и долготу вместе"}
    reset = patch(client, org, "venues", ven["id"], {"latitude": None, "longitude": None, "capacity": None, "phone": ""}).json()
    assert (reset["latitude"], reset["longitude"], reset["geocoded_at"], reset["capacity"], reset["phone"]) == (None,) * 5
    assert patch(client, org, "venues", ven["id"], {"is_ready": False}).json()["is_ready"] is False
    assert "is_ready" in errors_of(patch(client, org, "venues", ven["id"], {"is_ready": None}))
    assert errors_of(patch(client, org, "venues", ven["id"], {"address": "ул"})) == {"address": "Укажите адрес"}


def test_patch_venue_duplicate_and_city(client, org):
    tag = uniq("")
    one = venue(client, org, name="Зал " + tag, address="ул. Первая, 1")
    two = venue(client, org, name="Зал " + tag, address="ул. Вторая, 2")
    assert errors_of(patch(client, org, "venues", two["id"], {"address": "УЛ. ПЕРВАЯ, 1"}))["name"] == "Площадка с таким названием и адресом в этом городе уже есть"
    assert patch(client, org, "venues", two["id"], {"city_id": 2, "address": "ул. Первая, 1"}).json()["city_name"] == "Санкт-Петербург"
    assert errors_of(patch(client, org, "venues", one["id"], {"city_id": 999999999})) == {"city_id": "Город не найден"}


def test_venue_capacity_cannot_drop_below_tickets_of_upcoming_events(client, org, make_event, make_ticket_type):
    ven = venue(client, org, capacity=100)
    live = make_event(org["id"], ven["id"], status="published")
    make_ticket_type(live, "Партер", quantity_total=60)
    make_ticket_type(live, "Выключенный", quantity_total=30, is_active=False)             # отключённые типы в продажу не входят
    for status, hours in (("finished", -48), ("cancelled", 48)):
        old = make_event(org["id"], ven["id"], status=status, start_in_hours=hours)
        make_ticket_type(old, "Партер", quantity_total=90)
    gone = make_event(org["id"], ven["id"], status="draft")
    make_ticket_type(gone, "Партер", quantity_total=95)
    sql("UPDATE event SET deleted_at = now() WHERE id = %s", gone)
    r = patch(client, org, "venues", ven["id"], {"capacity": 50})
    assert errors_of(r) == {"capacity": "Вместимость меньше числа билетов в продаже у предстоящего мероприятия (60)"}
    assert patch(client, org, "venues", ven["id"], {"capacity": 60}).json()["capacity"] == 60
    assert patch(client, org, "venues", ven["id"], {"capacity": 5000}).json()["capacity"] == 5000        # увеличивать можно всегда
    unlimited = venue(client, org)
    ev = make_event(org["id"], unlimited["id"], status="draft")
    make_ticket_type(ev, "Партер", quantity_total=40)
    assert errors_of(patch(client, org, "venues", unlimited["id"], {"capacity": 30}))["capacity"].endswith("(40)")
    assert patch(client, org, "venues", unlimited["id"], {"capacity": 40}).status_code == 200
    # и наоборот: мероприятие не получит билетов сверх вместимости
    over = call(client, "POST", "/organizer/events/%d/ticket-types" % ev, org, json=ticket_body(quantity_total=1))
    assert errors_of(over)["quantity_total"] == "Билетов в продаже (41) больше вместимости площадки (40)"


def test_patch_city(client, admin):
    town = city(client, admin, name=uniq("Город "))
    r = patch(client, admin, "cities", town["id"], {"timezone": "Asia/Omsk", "country_code": "kz", "latitude": 54.99, "longitude": 73.36, "is_active": False})
    assert r.status_code == 200
    assert (r.json()["timezone"], r.json()["country_code"], r.json()["is_active"], r.json()["latitude"]) == ("Asia/Omsk", "KZ", False, 54.99)
    assert errors_of(patch(client, admin, "cities", town["id"], {"timezone": "Mars/Base"}))["timezone"].startswith("Часовой пояс не найден")
    assert errors_of(patch(client, admin, "cities", town["id"], {"latitude": None})) == {"latitude": "Укажите широту и долготу вместе"}
    assert patch(client, admin, "cities", town["id"], {"latitude": None, "longitude": None}).json()["latitude"] is None
    assert "is_active" in errors_of(patch(client, admin, "cities", town["id"], {"is_active": None}))


def test_if_match_protects_against_lost_updates(client, org):
    ven = venue(client, org)
    stale = ven["etag"]
    first = patch(client, org, "venues", ven["id"], {"phone": "+79990000000"}, **{"If-Match": stale})
    assert first.status_code == 200
    second = patch(client, org, "venues", ven["id"], {"phone": "+79991111111"}, **{"If-Match": stale})
    assert second.status_code == 412 and second.json()["code"] == "precondition_failed" and second.headers["ETag"] == first.json()["etag"]
    assert scalar("SELECT phone FROM venue WHERE id = %s", ven["id"]) == "+79990000000"
    assert patch(client, org, "venues", ven["id"], {"phone": "+79991111111"}, **{"If-Match": first.headers["ETag"]}).status_code == 200
    assert patch(client, org, "venues", ven["id"], {"phone": "+79992222222"}, **{"If-Match": "*"}).status_code == 200
    assert patch(client, org, "venues", ven["id"], {"phone": "+79993333333"}).status_code == 200          # без заголовка проверки нет
    assert delete(client, org, "venues", ven["id"], **{"If-Match": stale}).status_code == 412
    assert scalar("SELECT deleted_at IS NULL FROM venue WHERE id = %s", ven["id"]) is True


def test_changes_are_recorded_in_the_audit_log_under_the_actor(client, admin, org):
    cat = category(client, admin)
    topic = interest(client, org, cat["id"])
    assert patch(client, org, "interests", topic["id"], {"name": uniq("Новое ")}).status_code == 200
    assert delete(client, org, "interests", topic["id"]).status_code == 204
    rows = db(lambda c: c.exec_driver_sql("SELECT action, user_id FROM audit_log WHERE entity_type = 'interest' AND entity_id = %s ORDER BY id", (topic["id"],)).fetchall())
    assert rows == [("insert", org["id"]), ("update", org["id"]), ("delete", org["id"])]


def test_public_dictionaries_reflect_changes(client, admin):
    cat = category(client, admin)
    first = client.get("/api/v1/dictionaries")
    assert any(c["id"] == cat["id"] for c in first.json()["categories"])
    assert patch(client, admin, "categories", cat["id"], {"name": uniq("Переименована ")}).status_code == 200
    second = client.get("/api/v1/dictionaries")
    assert second.headers["ETag"] != first.headers["ETag"]
    assert delete(client, admin, "categories", cat["id"]).status_code == 204
    assert all(c["id"] != cat["id"] for c in client.get("/api/v1/dictionaries").json()["categories"])


# ---------------------------------------------------------------- удаление

def test_unreferenced_records_are_deleted_for_real(client, admin, org):
    cat = category(client, admin)
    topic = interest(client, org, cat["id"])
    town = city(client, admin)
    assert delete(client, org, "interests", topic["id"]).status_code == 204
    assert delete(client, admin, "categories", cat["id"]).status_code == 204
    assert delete(client, admin, "cities", town["id"]).status_code == 204
    for table, item_id in (("interest", topic["id"]), ("category", cat["id"]), ("city", town["id"])):
        assert scalar("SELECT count(*) FROM %s WHERE id = %%s" % table, item_id) == 0
    assert delete(client, admin, "categories", cat["id"]).status_code == 404


def test_referenced_category_is_not_deleted_and_the_answer_lists_references(client, admin, org, make_venue, make_event):
    cat = category(client, admin)
    topic = interest(client, org, cat["id"])
    event_id = make_event(org["id"], make_venue()["id"], category_id=cat["id"])
    r = delete(client, admin, "categories", cat["id"])
    assert r.status_code == 409 and r.json()["code"] == "has_references"
    assert r.json()["references"] == {"events": 1, "interests": 1} and r.json()["references_total"] == 2
    assert "мероприятий — 1, интересов — 1" in r.json()["detail"]
    assert scalar("SELECT count(*) FROM category WHERE id = %s", cat["id"]) == 1
    sql("DELETE FROM event WHERE id = %s", event_id)
    assert delete(client, admin, "interests", topic["id"]).status_code == 204
    assert delete(client, admin, "categories", cat["id"]).status_code == 204


def test_referenced_interest_and_city_are_not_deleted(client, admin, org, make_user, make_venue, make_event):
    cat = category(client, admin)
    topic = interest(client, org, cat["id"])
    sql("INSERT INTO user_interest (user_id, interest_id) VALUES (%s, %s)", make_user()["id"], topic["id"])
    r = delete(client, org, "interests", topic["id"])
    assert r.status_code == 409 and r.json()["references"] == {"users": 1} and "пользователей — 1" in r.json()["detail"]
    town = city(client, admin)
    ven = venue(client, org, city_id=town["id"])
    r = delete(client, admin, "cities", town["id"])
    assert r.status_code == 409 and r.json()["references"] == {"venues": 1}
    assert delete(client, org, "venues", ven["id"]).status_code == 204
    after = delete(client, admin, "cities", town["id"])                                       # удалённая площадка по-прежнему держит город
    assert after.status_code == 409 and after.json()["references"] == {"deleted_venues": 1} and "удалённых площадок — 1" in after.json()["detail"]


def test_venue_is_deleted_softly_and_its_name_is_freed(client, org, make_event):
    ven = venue(client, org, name=uniq("Зал "), address="ул. Мягкая, 5")
    r = delete(client, org, "venues", ven["id"])
    assert r.status_code == 204 and r.content == b""
    row = db(lambda c: c.exec_driver_sql("SELECT deleted_at, deleted_by FROM venue WHERE id = %s", (ven["id"],)).fetchone())
    assert row[0] is not None and row[1] == org["id"]
    assert client.get("/api/v1/venues/%d" % ven["id"]).status_code == 404                     # публичный каталог её уже не показывает
    assert patch(client, org, "venues", ven["id"], {"name": "Новое имя"}).status_code == 404
    assert delete(client, org, "venues", ven["id"]).status_code == 404
    again = venue(client, org, name=ven["name"], address=ven["address"])                      # то же название и адрес снова свободны
    assert again["id"] != ven["id"]
    busy = venue(client, org)
    make_event(org["id"], busy["id"])
    refused = delete(client, org, "venues", busy["id"])
    assert refused.status_code == 409 and refused.json()["references"] == {"events": 1}
    assert scalar("SELECT deleted_at IS NULL FROM venue WHERE id = %s", busy["id"]) is True


def test_venue_deletion_and_event_creation_never_both_succeed(client, org):
    """Удаление площадки и создание на ней мероприятия одновременно: площадка при создании берётся FOR SHARE, при удалении —
    FOR UPDATE, поэтому одна операция ждёт другую, а исход всегда согласован (мероприятия на удалённой площадке нет)."""
    for _ in range(5):
        ven = venue(client, org, capacity=100)
        gate = threading.Barrier(2)

        def remove():
            gate.wait()
            return delete(client, org, "venues", ven["id"])

        def plan():
            gate.wait()
            return call(client, "POST", "/organizer/events", org, json=event_body(ven["id"]))

        with ThreadPoolExecutor(2) as pool:
            removed, planned = (f.result() for f in (pool.submit(remove), pool.submit(plan)))
        events = scalar("SELECT count(*) FROM event WHERE venue_id = %s AND deleted_at IS NULL", ven["id"])
        deleted = scalar("SELECT deleted_at IS NOT NULL FROM venue WHERE id = %s", ven["id"])
        assert (removed.status_code, planned.status_code) in ((409, 201), (204, 422)), (removed.text, planned.text)
        assert (events, deleted) in ((1, False), (0, True))


def test_category_deletion_and_event_creation_never_both_succeed(client, admin, org, make_venue):
    """Здесь последнюю защиту даёт внешний ключ БД: если мероприятие успело сослаться на категорию, удаление отклоняется."""
    place = make_venue()
    for _ in range(5):
        cat = category(client, admin)
        gate = threading.Barrier(2)

        def remove():
            gate.wait()
            return delete(client, admin, "categories", cat["id"])

        def plan():
            gate.wait()
            return call(client, "POST", "/organizer/events", org, json=event_body(place["id"], category_id=cat["id"]))

        with ThreadPoolExecutor(2) as pool:
            removed, planned = (f.result() for f in (pool.submit(remove), pool.submit(plan)))
        assert not (removed.status_code == 204 and planned.status_code == 201), (removed.text, planned.text)
        exists = scalar("SELECT count(*) FROM category WHERE id = %s", cat["id"])
        events = scalar("SELECT count(*) FROM event WHERE category_id = %s", cat["id"])
        assert (exists, events) in ((1, 1), (1, 0), (0, 0)), (removed.status_code, planned.status_code)
        assert removed.status_code in (204, 409) and planned.status_code in (201, 409, 422)
