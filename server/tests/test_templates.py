"""Шаблоны импорта и экспорта (методы 84–88): права, видимость «свои / общие / все», проверка каждого поля, связи между полями,
повтор названия, If-Match, расписание cron, журнал аудита, гонки; плюс обычные тесты словаря полей и разбора cron."""
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.core import cron
from app.schemas import datafields as df
from tests.conftest import call, db, scalar, uniq
from tests.helpers import errors_of

MOSCOW = ZoneInfo("Europe/Moscow")


@pytest.fixture()
def org(make_user):
    return make_user("organizer")


@pytest.fixture()
def org2(make_user):
    return make_user("organizer")


@pytest.fixture()
def admin(make_user):
    return make_user("admin")


def body(**over):
    data = {"name": uniq("Шаблон "), "template_type": "export", "entity_type": "event", "file_format": "csv"}
    data.update(over)
    return data


def create(client, user, **over):
    r = call(client, "POST", "/templates", user, json=body(**over))
    assert r.status_code == 201, r.text
    return r.json()


def sql(query, *params):
    return db(lambda c: c.exec_driver_sql(query, params))


# ---------------------------------------------------------------- доступ

def test_every_method_requires_login_and_role(client, make_user, org):
    t = create(client, org)
    calls = [("GET", "/templates"), ("POST", "/templates"), ("GET", "/templates/%d" % t["id"]),
             ("PUT", "/templates/%d" % t["id"]), ("DELETE", "/templates/%d" % t["id"])]
    for method, path in calls:
        assert call(client, method, path, None, json=body()).status_code == 401, (method, path)
    for role in ("user", "moderator"):
        person = make_user(role)
        for method, path in calls:
            r = call(client, method, path, person, json=body())
            assert r.status_code == 403, (role, method, path, r.text)
            assert r.json()["code"] == "forbidden"


def test_denied_access_is_written_to_audit(client, make_user):
    person = make_user()
    assert call(client, "GET", "/templates", person).status_code == 403
    n = scalar("SELECT count(*) FROM audit_log WHERE user_id = %s AND action = 'access_denied'", person["id"])
    assert n >= 1


# ---------------------------------------------------------------- создание

def test_create_with_defaults(client, org):
    r = call(client, "POST", "/templates", org, json={"name": " Афиша недели ", "template_type": "import", "entity_type": "event"})
    assert r.status_code == 201, r.text
    t = r.json()
    assert t["name"] == "Афиша недели"                 # пробелы по краям отброшены
    assert (t["file_format"], t["delimiter"], t["encoding"]) == ("csv", ";", "utf-8")
    assert t["column_mapping"] == {} and t["schedule_cron"] is None and t["is_active"] is True
    assert t["owner_id"] == org["id"] and t["is_shared"] is False and t["can_edit"] is True
    assert t["entity_title"] == "Мероприятия" and t["next_run_at"] is None
    assert r.headers["ETag"] == t["etag"] and r.headers["Location"].endswith("/templates/%d" % t["id"])


def test_create_full_export_template(client, org):
    mapping = {"Название": "title", "Начало": "start_at", "Продано": "tickets_sold"}
    t = create(client, org, file_format="xlsx", delimiter=",", encoding="cp1251", column_mapping=mapping, schedule_cron="0 3 * * 1")
    assert (t["file_format"], t["delimiter"], t["encoding"], t["column_mapping"]) == ("xlsx", ",", "cp1251", mapping)
    assert t["schedule_cron"] == "0 3 * * 1"
    nxt = datetime.fromisoformat(t["next_run_at"])
    assert nxt > datetime.now(MOSCOW) and nxt.astimezone(MOSCOW).weekday() == 0 and nxt.astimezone(MOSCOW).hour == 3


def test_aliases_are_normalized(client, org):
    t = create(client, org, encoding="Windows-1251", delimiter="tab", file_format="CSV")
    assert (t["encoding"], t["delimiter"], t["file_format"]) == ("cp1251", "\t", "csv")
    assert create(client, org, encoding="UTF-8 BOM")["encoding"] == "utf-8-sig"
    assert create(client, org, delimiter="|")["delimiter"] == "|"
    assert create(client, org, delimiter=" ")["delimiter"] == " "


def test_field_errors_use_texts_from_the_spec_and_come_together(client, org):
    r = call(client, "POST", "/templates", org, json={"name": "ab", "template_type": "x", "entity_type": "zzz", "file_format": "doc",
                                                      "encoding": "koi8", "delimiter": "ab", "column_mapping": [1], "schedule_cron": "каждый день"})
    errors = errors_of(r)
    assert errors["name"] == "Название — от 3 символов"
    assert errors["template_type"].startswith("Тип шаблона")
    assert errors["entity_type"].startswith("Источник данных")
    assert errors["file_format"].startswith("Формат файла")
    assert errors["encoding"].startswith("Кодировка")
    assert errors["delimiter"].startswith("Разделитель")
    assert errors["column_mapping"].startswith("Сопоставление")
    assert errors["schedule_cron"].startswith("Расписание — cron из пяти полей")


@pytest.mark.parametrize("payload, field, text", [
    ({"name": "а" * 101}, "name", "Название — не длиннее 100 символов"),
    ({"name": 123}, "name", "Название — от 3 символов"),
    ({"name": None}, "name", "Название — от 3 символов"),
    ({"delimiter": '"'}, "delimiter", "Разделитель — один символ"),
    ({"delimiter": "a"}, "delimiter", "Разделитель — один символ"),
    ({"delimiter": "1"}, "delimiter", "Разделитель — один символ"),
    ({"delimiter": ""}, "delimiter", "Разделитель — один символ"),
    ({"schedule_cron": "* * * * *"}, "schedule_cron", "Запускать выгрузку можно не чаще, чем раз в 5 минут"),
    ({"schedule_cron": "0 3 1 * 1"}, "schedule_cron", "Укажите либо день месяца, либо день недели"),
    ({"schedule_cron": "0 3 31 2 *"}, "schedule_cron", "запусков не будет"),
    ({"schedule_cron": "0 25 * * *"}, "schedule_cron", "Расписание не разобрано"),
    ({"schedule_cron": "0 3 * * 9"}, "schedule_cron", "День недели"),
    ({"schedule_cron": "x" * 60}, "schedule_cron", "не длиннее 50 символов"),
    ({"is_active": "perhaps"}, "is_active", "Ожидается значение true или false"),
    ({"surprise": 1}, "surprise", "Неизвестное поле"),
])
def test_single_field_validation(client, org, payload, field, text):
    r = call(client, "POST", "/templates", org, json=body(**payload))
    assert text in errors_of(r)[field]


def test_missing_required_fields(client, org):
    errors = errors_of(call(client, "POST", "/templates", org, json={}))
    assert set(errors) == {"name", "template_type", "entity_type"}
    assert all(m == "Поле обязательно" for m in errors.values())


def test_blank_cron_means_no_schedule(client, org):
    assert create(client, org, schedule_cron="   ")["schedule_cron"] is None
    assert create(client, org, schedule_cron=None)["schedule_cron"] is None


def test_cron_whitespace_is_collapsed(client, org):
    assert create(client, org, schedule_cron="  0   3  *  *  1 ")["schedule_cron"] == "0 3 * * 1"


# ---------------------------------------------------------------- связи между полями

def test_import_templates_are_limited_to_events_and_readable_formats(client, org):
    errors = errors_of(call(client, "POST", "/templates", org, json=body(template_type="import", entity_type="order")))
    assert errors["entity_type"] == "Импортировать можно только мероприятия (event)"
    errors = errors_of(call(client, "POST", "/templates", org, json=body(template_type="import", file_format="pdf")))
    assert errors["file_format"] == "Импортировать можно из csv, xlsx и json"
    for fmt in ("csv", "xlsx", "json"):
        assert create(client, org, template_type="import", file_format=fmt)["file_format"] == fmt


def test_schedule_is_only_for_exports_of_whole_sources(client, org):
    errors = errors_of(call(client, "POST", "/templates", org, json=body(template_type="import", schedule_cron="0 3 * * *")))
    assert errors["schedule_cron"] == "Расписание есть только у шаблонов экспорта"
    errors = errors_of(call(client, "POST", "/templates", org, json=body(entity_type="ticket_type", schedule_cron="0 3 * * *")))
    assert "по выбранному мероприятию" in errors["schedule_cron"]
    assert create(client, org, entity_type="ticket_type")["schedule_cron"] is None


def test_audit_and_user_sources_are_for_admin_only(client, org, admin):
    for entity in ("audit_log", "user"):
        r = call(client, "POST", "/templates", org, json=body(entity_type=entity))
        assert r.status_code == 403, r.text
        assert create(client, admin, entity_type=entity)["entity_type"] == entity


def test_mapping_must_contain_known_fields_used_once(client, org):
    errors = errors_of(call(client, "POST", "/templates", org, json=body(
        template_type="import", column_mapping={"Название": "title", "Заголовок": "title", "Цвет": "color", "Начало": 5, "": "start_at"})))
    assert "уже сопоставлено колонке «Название»" in errors["column_mapping.Заголовок"]
    assert errors["column_mapping.Цвет"].startswith("Неизвестное поле «color»; допустимо: title, start_at")
    assert errors["column_mapping.Начало"].startswith("Поле указывается строкой")
    assert errors["column_mapping"] == "Название колонки не может быть пустым"


def test_export_mapping_uses_export_columns(client, org, admin):
    ok = create(client, org, column_mapping={"Продано билетов": "tickets_sold", "Выручка": "revenue"})
    assert ok["column_mapping"]["Выручка"] == "revenue"
    # столбец «только администратору» организатору неизвестен, администратору — известен
    mapping = {"Организатор": "organizer_name"}
    assert "column_mapping.Организатор" in errors_of(call(client, "POST", "/templates", org, json=body(column_mapping=mapping)))
    assert create(client, admin, column_mapping=mapping)["column_mapping"] == mapping
    # поле импорта в шаблоне экспорта недопустимо
    assert "column_mapping.Площадка" in errors_of(call(client, "POST", "/templates", org, json=body(column_mapping={"Площадка": "venue_id"})))


def test_import_mapping_may_be_incomplete(client, org):
    t = create(client, org, template_type="import", column_mapping={"Название": "title"})
    assert t["column_mapping"] == {"Название": "title"}


# ---------------------------------------------------------------- повторы названий

def test_duplicate_names_are_rejected_per_owner_and_type(client, org, org2, admin):
    name = uniq("Дубль ")
    create(client, org, name=name)
    for variant in (name, name.upper(), "  " + name.lower() + " "):
        r = call(client, "POST", "/templates", org, json=body(name=variant))
        assert errors_of(r)["name"] == "Шаблон с таким названием уже есть", variant
    create(client, org, name=name, template_type="import")     # другой тип — можно
    create(client, org2, name=name)                            # другой владелец — можно
    shared = create(client, admin, name=name, shared=True)     # общий шаблон — отдельное пространство имён
    assert shared["is_shared"] is True
    assert errors_of(call(client, "POST", "/templates", admin, json=body(name=name.upper(), shared=True)))["name"].startswith("Шаблон с таким")


def test_parallel_creation_of_one_name_gives_one_template(client, org):
    name = uniq("Гонка ")
    barrier = threading.Barrier(4)

    def attempt(_):
        barrier.wait()
        return call(client, "POST", "/templates", org, json=body(name=name)).status_code

    with ThreadPoolExecutor(4) as pool:
        codes = sorted(pool.map(attempt, range(4)))
    assert codes.count(201) == 1 and set(codes) <= {201, 409, 422}, codes
    assert scalar("SELECT count(*) FROM data_template WHERE owner_id = %s AND name = %s", org["id"], name) == 1


# ---------------------------------------------------------------- видимость

def test_personal_templates_are_invisible_to_others(client, org, org2, admin):
    t = create(client, org)
    path = "/templates/%d" % t["id"]
    for method in ("GET", "PUT", "DELETE"):
        r = call(client, method, path, org2, json=body())
        assert r.status_code == 404 and r.json()["detail"] == "Шаблон не найден", (method, r.text)
    mine = call(client, "GET", "/templates", org2, params={"q": t["name"]}).json()
    assert mine["total"] == 0
    seen = call(client, "GET", "/templates", admin, params={"q": t["name"]}).json()
    assert [i["id"] for i in seen["items"]] == [t["id"]] and seen["items"][0]["owner_login"] == org["login"]
    assert call(client, "GET", path, admin).status_code == 200


def test_admin_edits_and_deletes_any_template(client, org, admin):
    t = create(client, org)
    path = "/templates/%d" % t["id"]
    r = call(client, "PUT", path, admin, json=body(name=t["name"], template_type="export", entity_type="event", is_active=False))
    assert r.status_code == 200 and r.json()["is_active"] is False and r.json()["owner_id"] == org["id"]
    assert call(client, "DELETE", path, admin).status_code == 204
    assert call(client, "GET", path, org).status_code == 404


def test_shared_templates_are_readable_but_not_editable_by_organizers(client, org, admin):
    t = create(client, admin, shared=True)
    assert t["owner_id"] is None and t["is_shared"] is True and t["can_edit"] is True
    path = "/templates/%d" % t["id"]
    seen = call(client, "GET", "/templates", org, params={"q": t["name"]}).json()["items"]
    assert [i["id"] for i in seen] == [t["id"]] and seen[0]["can_edit"] is False
    assert call(client, "GET", path, org).json()["is_shared"] is True
    for method in ("PUT", "DELETE"):
        r = call(client, method, path, org, json=body(name=t["name"]))
        assert r.status_code == 403 and r.json()["code"] == "shared_template", (method, r.text)
    assert call(client, "PUT", path, admin, json=body(name=t["name"] + " 2")).status_code == 200


def test_organizer_cannot_create_shared(client, org):
    r = call(client, "POST", "/templates", org, json=body(shared=True))
    assert r.status_code == 403 and "администратор" in r.json()["detail"]


# ---------------------------------------------------------------- список

def test_list_filters_sorting_and_paging(client, org, org2):
    tag = uniq("Л")
    names = ["%s Б" % tag, "%s А" % tag, "%s В" % tag]
    ids = [create(client, org, name=names[0], template_type="import", entity_type="event")["id"],
           create(client, org, name=names[1], entity_type="order")["id"],
           create(client, org, name=names[2], entity_type="event", is_active=False)["id"]]

    def listing(**params):
        r = call(client, "GET", "/templates", org, params=dict(q=tag, **params))
        assert r.status_code == 200, r.text
        return r.json()

    assert [i["name"] for i in listing()["items"]] == sorted(names)                       # по названию
    assert [i["name"] for i in listing(sort="-name")["items"]] == sorted(names, reverse=True)
    assert [i["id"] for i in listing(template_type="import")["items"]] == [ids[0]]
    assert [i["id"] for i in listing(entity_type="order")["items"]] == [ids[1]]
    assert [i["id"] for i in listing(active="false")["items"]] == [ids[2]]
    assert listing(active="true")["total"] == 2
    page = listing(page_size=2, page=2)
    assert (page["total"], page["pages"], len(page["items"])) == (3, 2, 1)
    assert call(client, "GET", "/templates", org, params={"sort": "color"}).status_code == 422
    assert call(client, "GET", "/templates", org, params={"template_type": "both"}).status_code == 422
    assert org2["id"] != org["id"]
    assert call(client, "GET", "/templates", org, params={"owner_id": org2["id"]}).status_code == 403
    mine = call(client, "GET", "/templates", org, params={"q": tag, "owner_id": org["id"]}).json()
    assert mine["total"] == 3


def test_admin_owner_filter(client, org, org2, admin):
    a, b = create(client, org), create(client, org2)
    for person, expected in ((org, a), (org2, b)):
        r = call(client, "GET", "/templates", admin, params={"owner_id": person["id"], "page_size": 100}).json()
        assert expected["id"] in [i["id"] for i in r["items"]]
        assert {i["owner_id"] for i in r["items"]} == {person["id"]}


# ---------------------------------------------------------------- чтение и ETag

def test_get_returns_etag_and_supports_304(client, org):
    t = create(client, org)
    path = "/templates/%d" % t["id"]
    r = call(client, "GET", path, org)
    assert r.status_code == 200 and r.headers["ETag"] == t["etag"]
    again = call(client, "GET", path, org, headers={**org["h"], "If-None-Match": t["etag"]})
    assert again.status_code == 304 and not again.content
    assert call(client, "GET", "/templates/999999999", org).status_code == 404
    assert call(client, "GET", "/templates/abc", org).status_code == 422


# ---------------------------------------------------------------- изменение

def test_put_replaces_the_settings_as_a_whole(client, org):
    t = create(client, org, file_format="xlsx", delimiter=",", encoding="cp1251", schedule_cron="0 3 * * *",
               column_mapping={"Название": "title"}, is_active=False)
    r = call(client, "PUT", "/templates/%d" % t["id"], org, json={"name": t["name"]})
    assert r.status_code == 200, r.text
    new = r.json()
    assert (new["file_format"], new["delimiter"], new["encoding"]) == ("csv", ";", "utf-8")
    assert new["schedule_cron"] is None and new["column_mapping"] == {} and new["is_active"] is True
    assert (new["template_type"], new["entity_type"], new["owner_id"]) == ("export", "event", org["id"])
    assert new["etag"] != t["etag"] and r.headers["ETag"] == new["etag"]


def test_put_with_same_values_changes_nothing(client, org):
    t = create(client, org, column_mapping={"Название": "title"})
    before = scalar("SELECT updated_at FROM data_template WHERE id = %s", t["id"])
    audit_before = scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'data_template' AND entity_id = %s", t["id"])
    r = call(client, "PUT", "/templates/%d" % t["id"], org, json={"name": t["name"], "template_type": "export", "entity_type": "event",
                                                                    "column_mapping": {"Название": "title"}})
    assert r.status_code == 200 and r.json()["etag"] == t["etag"]
    assert scalar("SELECT updated_at FROM data_template WHERE id = %s", t["id"]) == before
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'data_template' AND entity_id = %s", t["id"]) == audit_before


def test_put_cannot_change_type_source_or_sharing(client, org, admin):
    t = create(client, org)
    path = "/templates/%d" % t["id"]
    errors = errors_of(call(client, "PUT", path, org, json={"name": t["name"], "template_type": "import", "entity_type": "order", "shared": True}))
    assert set(errors) == {"template_type", "entity_type", "shared"}
    assert all("создайте новый шаблон" in m for m in errors.values())
    shared = create(client, admin, shared=True)
    errors = errors_of(call(client, "PUT", "/templates/%d" % shared["id"], admin, json={"name": shared["name"], "shared": False}))
    assert "shared" in errors


def test_put_validates_like_post(client, org):
    t = create(client, org)
    path = "/templates/%d" % t["id"]
    assert errors_of(call(client, "PUT", path, org, json={"name": "ab"}))["name"] == "Название — от 3 символов"
    assert "schedule_cron" in errors_of(call(client, "PUT", path, org, json={"name": t["name"], "schedule_cron": "* * * * *"}))
    assert "column_mapping.Цвет" in errors_of(call(client, "PUT", path, org, json={"name": t["name"], "column_mapping": {"Цвет": "color"}}))
    other = create(client, org)
    assert errors_of(call(client, "PUT", path, org, json={"name": other["name"].upper()}))["name"] == "Шаблон с таким названием уже есть"
    assert call(client, "PUT", "/templates/999999999", org, json={"name": "Нет такого"}).status_code == 404


def test_if_match_protects_against_lost_updates(client, org):
    t = create(client, org)
    path = "/templates/%d" % t["id"]
    first = call(client, "PUT", path, org, json={"name": t["name"], "delimiter": ","}, headers={**org["h"], "If-Match": t["etag"]})
    assert first.status_code == 200, first.text
    stale = call(client, "PUT", path, org, json={"name": t["name"], "delimiter": "|"}, headers={**org["h"], "If-Match": t["etag"]})
    assert stale.status_code == 412 and stale.headers["ETag"] == first.json()["etag"]
    assert scalar("SELECT delimiter FROM data_template WHERE id = %s", t["id"]) == ","
    stale_delete = call(client, "DELETE", path, org, headers={**org["h"], "If-Match": t["etag"]})
    assert stale_delete.status_code == 412
    ok = call(client, "PUT", path, org, json={"name": t["name"], "delimiter": "|"}, headers={**org["h"], "If-Match": first.json()["etag"]})
    assert ok.status_code == 200 and ok.json()["delimiter"] == "|"
    assert call(client, "PUT", path, org, json={"name": t["name"]}, headers={**org["h"], "If-Match": "*"}).status_code == 200


def test_parallel_edits_with_one_version_apply_once(client, org):
    t = create(client, org)
    path = "/templates/%d" % t["id"]
    barrier = threading.Barrier(3)

    def edit(delimiter):
        barrier.wait()
        return call(client, "PUT", path, org, json={"name": t["name"], "delimiter": delimiter}, headers={**org["h"], "If-Match": t["etag"]}).status_code

    with ThreadPoolExecutor(3) as pool:
        codes = sorted(pool.map(edit, [",", "|", ":"]))
    assert codes == [200, 412, 412], codes


# ---------------------------------------------------------------- удаление

def test_delete_keeps_job_history(client, org):
    t = create(client, org, template_type="import")
    job_id = db(lambda c: c.exec_driver_sql("""INSERT INTO import_job (user_id, template_id, job_type, entity_type, file_name, file_format)
                                               VALUES (%s, %s, 'import', 'event', 'a.csv', 'csv') RETURNING id""", (org["id"], t["id"])).fetchone()[0])
    r = call(client, "DELETE", "/templates/%d" % t["id"], org)
    assert r.status_code == 204 and not r.content
    assert scalar("SELECT template_id FROM import_job WHERE id = %s", job_id) is None
    assert call(client, "DELETE", "/templates/%d" % t["id"], org).status_code == 404


# ---------------------------------------------------------------- журнал аудита и расписание

def test_changes_are_audited_with_the_author(client, org):
    t = create(client, org)
    call(client, "PUT", "/templates/%d" % t["id"], org, json={"name": t["name"], "delimiter": ","})
    call(client, "DELETE", "/templates/%d" % t["id"], org)
    rows = sql("SELECT action, user_id FROM audit_log WHERE entity_type = 'data_template' AND entity_id = %s ORDER BY id", t["id"]).fetchall()
    assert [r[0] for r in rows] == ["insert", "update", "delete"]
    assert {r[1] for r in rows} == {org["id"]}


def test_next_run_only_for_active_scheduled_templates(client, org):
    active = create(client, org, schedule_cron="*/10 * * * *")
    assert datetime.fromisoformat(active["next_run_at"]) > datetime.now(MOSCOW)
    off = create(client, org, schedule_cron="*/10 * * * *", is_active=False)
    assert off["schedule_cron"] == "*/10 * * * *" and off["next_run_at"] is None


# ---------------------------------------------------------------- словарь полей и cron (без БД)

def test_cron_weekdays_follow_the_usual_cron_numbering():
    base = datetime(2026, 11, 17, 15, 45, tzinfo=MOSCOW)            # вторник
    expected = {"0 3 * * 1": 0, "0 3 * * mon": 0, "0 3 * * 0": 6, "0 3 * * 7": 6, "0 3 * * sun": 6, "0 3 * * 5": 4}
    for expression, weekday in expected.items():
        moment = cron.next_run(expression, MOSCOW, base)
        assert moment.weekday() == weekday and (moment.hour, moment.minute) == (3, 0), expression
    assert cron.weekdays("1-5") == "mon,tue,wed,thu,fri"
    assert cron.weekdays("*/2") == "sun,tue,thu,sat"
    assert cron.weekdays("1,3,5") == "mon,wed,fri"
    assert cron.weekdays("6-7") == "sun,sat"       # перечень отсортирован по номерам: воскресенье — 0
    assert cron.weekdays("*") == "*"


@pytest.mark.parametrize("expression", ["", "* * *", "0 3 * * * *", "@daily", "0 3 * * 8", "0 3 * * 5-1", "0 3 1 * 1", "*/2 * * * *",
                                        "0,1 * * * *", "0 3 31 2 *", "a b c d e", "0 3 * * */0"])
def test_cron_rejects_bad_expressions(expression):
    with pytest.raises(cron.CronError):
        cron.validate(expression, MOSCOW, datetime(2026, 11, 17, tzinfo=MOSCOW))


@pytest.mark.parametrize("expression", ["*/5 * * * *", "0 3 * * *", "30 8 1 * *", "0 */6 * * *", "15 10 * * mon-fri", "0 0 1 jan *"])
def test_cron_accepts_good_expressions(expression):
    assert cron.validate(expression, MOSCOW, datetime(2026, 11, 17, tzinfo=MOSCOW)) is not None


def test_encoding_and_delimiter_normalization():
    assert [df.normalize_encoding(v) for v in ("utf-8", " UTF8 ", "utf-8-sig", "Windows-1251", "cp1251", "koi8-r", None, 5)] == \
        ["utf-8", "utf-8", "utf-8-sig", "cp1251", "cp1251", None, None, None]
    assert [df.normalize_delimiter(v) for v in (";", ",", "\t", "tab", "\\t", "|", ":", " ", "ab", "", "a", "7", '"', "'", "\n", None)] == \
        [";", ",", "\t", "\t", "\t", "|", ":", " ", None, None, None, None, None, None, None, None]


def test_auto_mapping_by_names_synonyms_and_typos():
    m = df.auto_mapping(["Название", "Дата начала", "Место проведения", "Описание", "Категория", "Цвет"])
    assert m == {"Название": "title", "Дата начала": "start_at", "Место проведения": "venue_id", "Описание": "description",
                 "Категория": "category_id", "Цвет": None}
    assert df.auto_mapping(["title", "start", "venue", "end", "age", "image url", "tags"]) == {
        "title": "title", "start": "start_at", "venue": "venue_id", "end": "end_at", "age": "age_limit", "image url": "image_url", "tags": "interests"}
    assert df.auto_mapping(["START_AT", "Venue_ID", "Event Name"]) == {"START_AT": "start_at", "Venue_ID": "venue_id", "Event Name": "title"}
    assert df.auto_mapping(["Названиe"])["Названиe"] == "title"                     # опечатка: латинская «e» в конце
    assert df.auto_mapping(["Дата начала мероприятия"])["Дата начала мероприятия"] == "start_at"
    assert df.auto_mapping(["Название мероприятия (полное)"])["Название мероприятия (полное)"] == "title"
    assert df.auto_mapping(["﻿Название"])["﻿Название"] == "title"            # BOM в начале первой колонки
    assert df.auto_mapping(["Ёлка", "Конец"])["Конец"] == "end_at"


def test_auto_mapping_gives_each_field_to_one_column():
    m = df.auto_mapping(["Название", "Название", "Дата", "Дата начала"])
    assert list(m.values()).count("title") == 1 and list(m.values()).count("start_at") == 1
    assert df.auto_mapping([None, 5, ""]) == {"": None, "5": None}
    assert df.auto_mapping([]) == {}


def test_missing_required_import_fields_in_mapping():
    assert df.missing_required({}) == ["title", "start_at", "venue_id"]
    assert df.missing_required({"A": "title", "B": "start_at"}) == ["venue_id"]
    assert df.missing_required({"A": "title", "B": "start_at", "C": "venue_id", "D": None}) == []


def test_export_catalog_is_consistent():
    for entity, fields in df.EXPORT_FIELDS.items():
        keys = [f.key for f in fields]
        assert len(keys) == len(set(keys)), entity
        assert entity in df.ENTITY_TITLES and df.default_columns(entity, admin=True)
    for entity in df.ADMIN_ENTITIES:
        assert entity in df.EXPORT_ENTITIES
    assert [f.key for f in df.fields_for("export", "event", admin=False) if f.admin_only] == []
    assert {"organizer_id", "organizer_name"} <= {f.key for f in df.fields_for("export", "event", admin=True)}
    assert df.required_import_fields() == ["title", "start_at", "venue_id"]
    described = df.columns_description("event", admin=False)
    assert {c["key"] for g in described["groups"] for c in g["columns"]}.isdisjoint({"organizer_name", "organizer_id"})
    assert described["default_columns"] == df.default_columns("event", admin=False)
    assert df.columns_description("ticket_type")["filters"] == [{"key": "event_id", "label": "Мероприятие", "kind": "integer",
                                                                "required": True, "choices": None}]


def test_export_headers_follow_template_or_defaults():
    headers = df.export_headers(["title", "revenue", "nope"], {"Событие": "title"}, "event")
    assert headers == {"title": "Событие", "revenue": "Выручка, руб."}        # без «₽»: его нет ни в cp1251, ни в стандартном шрифте PDF
