"""Выгрузка данных (методы 91, 92 и 97): каталог столбцов, четыре формата, фильтры и выделенные строки, права и маскирование,
шаблоны, фоновая задача с прогрессом и отменой, единый снимок данных, сценарии приёмки ПТ-22 и ПТ-23."""
import csv
import io
import json
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone

import openpyxl
import pytest
from pypdf import PdfReader

from app.schemas import datafields as df
from app.services import exporter, jobs, tabular
from app.services.sales import mask_email, mask_phone
from tests.conftest import call, db, scalar, uniq
from tests.helpers import errors_of

TERMINAL = ("done", "failed", "rolled_back")


# ---------------------------------------------------------------- помощники

def export(client, user, body, expect=202):
    r = call(client, "POST", "/export/jobs", user, json=body)
    assert r.status_code == expect, r.text
    return r.json()


def wait(client, user, job_id, timeout=60):
    """Ждёт конец фоновой задачи, опрашивая метод 94, как это делает клиент."""
    end = time.time() + timeout
    while True:
        r = call(client, "GET", "/jobs/%d" % job_id, user)
        assert r.status_code == 200, r.text
        if r.json()["status"] in TERMINAL:
            return r.json()
        assert time.time() < end, "задача не завершилась: %s" % r.json()
        time.sleep(0.05)


def fetch(client, user, body):
    """Запустить выгрузку, дождаться и скачать файл: (состояние задачи, ответ со скачиванием)."""
    job = wait(client, user, export(client, user, body)["id"])
    assert job["status"] == "done", job
    r = call(client, "GET", "/jobs/%d/file" % job["id"], user)
    assert r.status_code == 200, r.text
    return job, r


def csv_rows(response, delimiter=";", encoding="utf-8-sig"):
    text = response.content.decode(encoding)
    return list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))


def table(client, user, body):
    """Выгрузка CSV как таблица: (заголовки, строки-словари)."""
    _, r = fetch(client, user, dict(body, format="csv"))
    rows = csv_rows(r)
    return rows[0], [dict(zip(rows[0], row)) for row in rows[1:]]


def label(entity, key):
    return df.field_map("export", entity)[key].label


def pdf_text(content: bytes) -> str:
    if shutil.which("pdftotext"):
        return subprocess.run(["pdftotext", "-layout", "-", "-"], input=content, capture_output=True, check=True).stdout.decode("utf-8")
    # Проверяем текст и без системной утилиты, а не пропускаем приёмочный сценарий.
    return "\n".join(page.extract_text(extraction_mode="layout") for page in PdfReader(io.BytesIO(content)).pages)


# ---------------------------------------------------------------- метод 91: каталог столбцов

def test_columns_catalog_groups_defaults_filters_and_limits(client, shop):
    r = call(client, "GET", "/export/columns", shop["org"], params={"entity_type": "event"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["entity_type"] == "event" and body["title"] == "Мероприятия"
    groups = {g["name"]: [c["key"] for c in g["columns"]] for g in body["groups"]}
    assert {"Мероприятие", "Категория", "Площадка", "Город", "Интересы", "Билеты и продажи"} <= set(groups)
    assert "venue_name" in groups["Площадка"] and "city_name" in groups["Город"] and "revenue" in groups["Билеты и продажи"]
    keys = [c["key"] for g in body["groups"] for c in g["columns"]]
    assert "organizer_name" not in keys and "organizer_id" not in keys              # столбцы администратора организатору не показываются
    assert body["default_columns"] == df.default_columns("event", admin=False)
    assert {f["key"] for f in body["filters"]} == {"status", "q", "date_from", "date_to", "category_id", "venue_id"}
    assert next(f for f in body["filters"] if f["key"] == "status")["choices"] == ["draft", "published", "cancelled", "finished"]
    assert body["formats"] == ["csv", "xlsx", "json", "pdf"] and "cp1251" in body["encodings"] and "tab" in body["delimiters"]
    assert body["limits"]["pdf_max_rows"] == tabular.PDF_MAX_ROWS and body["limits"]["pdf_max_columns"] == tabular.PDF_MAX_COLUMNS
    assert body["limits"]["preview_rows"] == 3
    admin = call(client, "GET", "/export/columns", shop["admin"], params={"entity_type": "event"}).json()
    admin_keys = [c["key"] for g in admin["groups"] for c in g["columns"]]
    assert "organizer_name" in admin_keys and "organizer_id" in {f["key"] for f in admin["filters"]}


def test_columns_sources_and_access(client, shop, make_user):
    for entity in ("event", "ticket_type", "order"):
        assert call(client, "GET", "/export/columns", shop["org"], params={"entity_type": entity}).status_code == 200
    ticket = call(client, "GET", "/export/columns", shop["org"], params={"entity_type": "ticket_type"}).json()
    assert [f["key"] for f in ticket["filters"] if f["required"]] == ["event_id"]
    for entity in ("audit_log", "user"):                                              # ЭКС-04: журнал и пользователи — администратору
        assert call(client, "GET", "/export/columns", shop["org"], params={"entity_type": entity}).status_code == 403
        assert call(client, "GET", "/export/columns", shop["admin"], params={"entity_type": entity}).status_code == 200
    assert call(client, "GET", "/export/columns", shop["org"], params={"entity_type": "nonsense"}).status_code == 422
    assert call(client, "GET", "/export/columns", shop["org"]).status_code == 422
    assert call(client, "GET", "/export/columns", None, params={"entity_type": "event"}).status_code == 401
    plain = make_user("user")
    assert call(client, "GET", "/export/columns", plain, params={"entity_type": "event"}).status_code == 403


def test_catalog_keys_match_sql_expressions():
    """Каталог столбцов (datafields) и SQL (exporter) описывают один и тот же набор: нового столбца без SQL не бывает и наоборот."""
    assert set(exporter.SOURCES) == set(df.EXPORT_ENTITIES)
    for entity in df.EXPORT_ENTITIES:
        assert [f.key for f in df.EXPORT_FIELDS[entity]] and {f.key for f in df.EXPORT_FIELDS[entity]} == set(exporter.SOURCES[entity].columns), entity
        for key, (expression, join) in exporter.SOURCES[entity].columns.items():
            assert join == "" or join in exporter.SOURCES[entity].joins, (entity, key)


def test_enum_labels_cover_every_database_value():
    """Для каждого значения перечисления БД есть подпись: в файле для людей не останется сырого кода вроде «wallet»."""
    for enum, labels in (("event_status", df.EVENT_STATUS_LABELS), ("order_status", df.ORDER_STATUS_LABELS)):
        values = db(lambda c: [r[0] for r in c.exec_driver_sql("SELECT unnest(enum_range(NULL::%s))::text" % enum).fetchall()])
        assert set(values) == set(labels), enum
    assert set(df.PAYMENT_LABELS) == {"card", "sbp", "wallet"}
    assert set(df.SEVERITY_LABELS) == {"info", "warning", "error", "security"}
    roles = db(lambda c: [r[0] for r in c.exec_driver_sql("SELECT code FROM user_role").fetchall()])
    assert {"user", "organizer", "moderator", "admin"} <= set(roles) and set(df.ROLE_LABELS) <= set(roles)


@pytest.mark.parametrize("entity", df.EXPORT_ENTITIES)
def test_every_column_of_every_source_runs(client, shop, entity):
    """Все выражения SQL выполняются на реальной БД: предпросмотр со всеми столбцами источника не падает."""
    body = {"entity_type": entity, "columns": [f.key for f in df.EXPORT_FIELDS[entity]], "preview": True}
    if entity == "ticket_type":
        body["filters"] = {"event_id": shop["e1"]}
    r = call(client, "POST", "/export/jobs", shop["admin"], json=body)
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["headers"]) == len(data["columns"]) == len(df.EXPORT_FIELDS[entity])
    assert all(len(row) == len(data["columns"]) for row in data["rows"]) and len(data["rows"]) <= 3
    assert data["rows_total"] >= len(data["rows"]) >= 1


# ---------------------------------------------------------------- ПТ-22: мероприятия в четырёх форматах

FIVE = ["title", "status", "start_at", "venue_name", "tickets_sold"]


def local(event_id: int, tz: str) -> str:
    return scalar("SELECT to_char(start_at AT TIME ZONE %s, 'YYYY-MM-DD HH24:MI') FROM event WHERE id = %s", tz, event_id)


def test_pt22_events_csv_filter_and_five_columns(client, shop):
    job, r = fetch(client, shop["org"], {"entity_type": "event", "format": "csv", "columns": FIVE, "filters": {"status": "published"}})
    assert job["rows_total"] == 1 and job["rows_ok"] == 1 and job["progress_percent"] == 100 and job["has_file"] is True
    assert job["job_type"] == "export" and job["entity_title"] == "Мероприятия" and job["status_label"] == "Завершена"
    assert r.headers["content-type"] == "text/csv; charset=utf-8" and r.headers["cache-control"] == "no-store"
    assert r.content.startswith(b"\xef\xbb\xbf")                       # UTF-8 с BOM: Excel открывает кириллицу без «кракозябр»
    rows = csv_rows(r)
    assert rows[0] == [label("event", k) for k in FIVE]               # только выбранные столбцы, в порядке запроса
    assert len(rows) == 2                                             # только строки фильтра: черновик, отменённое и чужое не попали
    title, status, start, venue, sold = rows[1]
    assert title == "Джаз-вечер " + shop["tag"] and status == "Опубликовано" and venue == shop["msk"]["name"] and sold == "3"
    assert start == local(shop["e1"], "Europe/Moscow")


def test_pt22_events_xlsx(client, shop):
    job, r = fetch(client, shop["org"], {"entity_type": "event", "format": "xlsx", "columns": FIVE + ["revenue"], "filters": {"status": "published"}})
    assert r.headers["content-type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
    rows = list(ws.iter_rows(values_only=True))
    assert ws.title == "Мероприятия" and rows[0] == tuple(label("event", k) for k in FIVE + ["revenue"]) and len(rows) == 2
    title, status, start, venue, sold, revenue = rows[1]
    assert title == "Джаз-вечер " + shop["tag"] and status == "Опубликовано" and venue == shop["msk"]["name"]
    assert sold == 3 and revenue == 3800                              # числа остаются числами: их можно суммировать
    assert isinstance(start, datetime) and start.strftime("%Y-%m-%d %H:%M") == local(shop["e1"], "Europe/Moscow")


def test_pt22_events_json(client, shop):
    job, r = fetch(client, shop["org"], {"entity_type": "event", "format": "json", "columns": FIVE + ["revenue", "interests", "is_external"],
                                         "filters": {"status": ["published", "cancelled"]}})
    assert r.headers["content-type"] == "application/json; charset=utf-8"
    items = {i["title"]: i for i in json.loads(r.content)}
    assert set(items) == {"Джаз-вечер " + shop["tag"], "Отменённый " + shop["tag"]}
    jazz, off = items["Джаз-вечер " + shop["tag"]], items["Отменённый " + shop["tag"]]
    assert list(jazz) == FIVE + ["revenue", "interests", "is_external"]                       # ключи — машинные имена полей
    assert jazz["status"] == "published" and jazz["tickets_sold"] == 3 and jazz["revenue"] == "3800.00" and jazz["is_external"] is False
    assert jazz["interests"] == [scalar("SELECT name FROM interest WHERE id = 1")]
    assert jazz["start_at"].endswith("+03:00") and off["start_at"].endswith("+05:00")        # время местное по городу площадки
    assert off["status"] == "cancelled" and off["tickets_sold"] == 0 and off["revenue"] == "0.00" and off["interests"] == []


def test_pt22_events_pdf(client, shop):
    job, r = fetch(client, shop["org"], {"entity_type": "event", "format": "pdf", "columns": FIVE, "filters": {"status": "published"}})
    assert r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF")
    text = pdf_text(r.content)
    assert "Мероприятия" in text and "Джаз-вечер " + shop["tag"] in text and "Опубликовано" in text and "Условия — Статус: Опубликовано" in text


def test_time_is_local_for_each_city(client, shop):
    head, rows = table(client, shop["org"], {"entity_type": "event", "columns": ["title", "start_at", "city_name"]})
    by = {r["Название"].split(" ")[0]: r for r in rows}
    assert by["Джаз-вечер"]["Начало"] == local(shop["e1"], "Europe/Moscow") and by["Джаз-вечер"]["Город"] == "Москва"
    assert by["Отменённый"]["Начало"] == local(shop["e3"], "Asia/Yekaterinburg") and by["Отменённый"]["Город"] == "Екатеринбург"
    assert by["Отменённый"]["Начало"] != local(shop["e3"], "Europe/Moscow")


def test_default_columns_and_order_follow_the_catalog(client, shop):
    head, rows = table(client, shop["org"], {"entity_type": "event"})
    assert head == [label("event", k) for k in df.default_columns("event", admin=False)]
    assert len(rows) == 3
    # по умолчанию — хронологически; три мероприятия начинаются одновременно, поэтому порядок задаёт номер
    assert [r["Номер"] for r in rows] == [str(i) for i in sorted((shop["e1"], shop["e2"], shop["e3"]))]


def test_event_aggregates_and_related_entities(client, shop):
    keys = ["id", "ticket_types_count", "tickets_total", "tickets_available", "tickets_sold", "tickets_reserved", "revenue", "price_min",
            "price_max", "interests", "is_external", "category_name", "city_name", "venue_address", "venue_capacity", "age_limit", "status"]
    head, rows = table(shop and client, shop["org"], {"entity_type": "event", "columns": keys, "filters": {"status": ["published", "draft"]}})
    by = {r["Номер"]: r for r in rows}
    e1, e2 = by[str(shop["e1"])], by[str(shop["e2"])]
    assert e1["Типов билетов"] == "3" and e1["Билетов в продаже"] == "15" and e1["Осталось билетов"] == "11"      # «Архивный» не продаётся
    assert e1["Продано"] == "3" and e1["В резерве"] == "1" and e1["Выручка, руб."] == "3800,00"                    # возврат и ожидание не в выручке
    assert e1["Цена от, руб."] == "800,00" and e1["Цена до, руб."] == "1500,00"
    assert e1["Интересы"] == scalar("SELECT name FROM interest WHERE id = 1") and e1["Из внешнего источника"] == "Нет"
    assert e1["Категория"] == scalar("SELECT name FROM category WHERE id = 1") and e1["Город"] == "Москва"
    assert e1["Адрес площадки"] == "ул. Арбат, 1" and e1["Вместимость площадки"] == "300" and e1["Возраст"] == "0"
    assert e2["Типов билетов"] == "0" and e2["Продано"] == "0" and e2["Выручка, руб."] == "0,00" and e2["Цена от, руб."] == ""
    assert e2["Статус"] == "Черновик" and e2["Интересы"] == ""


def test_event_filters(client, shop, make_event):
    org, tag = shop["org"], shop["tag"]
    far = make_event(org["id"], shop["msk"]["id"], title="Далёкий " + tag, start_in_hours=24 * 60, category_id=3)
    today = datetime.now(timezone.utc).date()
    cases = [
        ({"status": "draft"}, {"e2"}),
        ({"status": ["draft", "cancelled"]}, {"e2", "e3"}),
        ({"status": "draft,cancelled"}, {"e2", "e3"}),
        ({"q": "Джаз-вечер " + tag}, {"e1"}),
        ({"q": shop["ekb"]["name"]}, {"e3"}),                      # поиск и по названию площадки
        ({"category_id": 2}, {"e2"}),
        ({"category_id": "3"}, {"far"}),                           # число строкой тоже принимается
        ({"venue_id": shop["ekb"]["id"]}, {"e3"}),
        ({"date_from": (today + timedelta(days=50)).isoformat()}, {"far"}),
        ({"date_to": (today + timedelta(days=20)).isoformat()}, {"e1", "e2", "e3"}),
        ({"date_from": (today + timedelta(days=5)).isoformat(), "date_to": (today + timedelta(days=9)).isoformat()}, {"e1", "e2", "e3"}),
        ({"date_from": (today + timedelta(days=10)).isoformat(), "date_to": (today + timedelta(days=30)).isoformat()}, set()),
        ({"status": "published", "category_id": 2}, set()),
        ({"status": "", "q": None}, {"e1", "e2", "e3", "far"}),       # пустое значение — фильтр не задан
        ({}, {"e1", "e2", "e3", "far"}),
    ]
    ids = {"e1": shop["e1"], "e2": shop["e2"], "e3": shop["e3"], "far": far}
    for flt, expected in cases:
        head, rows = table(client, org, {"entity_type": "event", "columns": ["id"], "filters": flt})
        assert {int(r["Номер"]) for r in rows} == {ids[k] for k in expected}, flt


def test_selected_rows_are_intersected_with_filters_and_rights(client, shop):
    org = shop["org"]
    head, rows = table(client, org, {"entity_type": "event", "columns": ["id"], "ids": [shop["e1"], shop["e3"], shop["e4"]]})
    assert {int(r["Номер"]) for r in rows} == {shop["e1"], shop["e3"]}                   # чужое мероприятие молча отсекается правами
    head, rows = table(client, org, {"entity_type": "event", "columns": ["id"], "ids": [shop["e1"], shop["e3"]], "filters": {"status": "cancelled"}})
    assert {int(r["Номер"]) for r in rows} == {shop["e3"]}
    job, _ = fetch(client, org, {"entity_type": "event", "columns": ["id"], "ids": [shop["e1"], shop["e2"]]})
    assert job["options"]["selected"] == 2 and "ids" not in job["options"]


def test_organizer_never_sees_other_organizers_events_admin_does(client, shop):
    head, rows = table(client, shop["org"], {"entity_type": "event", "columns": ["title"]})
    assert shop["tag"] and not any(r["Название"].startswith("Чужой") for r in rows)
    head, rows = table(client, shop["admin"], {"entity_type": "event", "columns": ["id", "organizer_id", "organizer_name"],
                                               "filters": {"organizer_id": shop["other"]["id"], "status": "published"}})
    assert {int(r["Номер"]) for r in rows} == {shop["e4"]} and rows[0]["Номер организатора"] == str(shop["other"]["id"])
    assert rows[0]["Организатор"] == "Тест Пользователь"
    # организатору администраторский столбец недоступен, чужой номер организатора в фильтре — тоже
    r = call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "event", "columns": ["title", "organizer_name"]})
    assert r.status_code == 422 and "доступен только администратору" in errors_of(r)["columns"]
    r = call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "event", "filters": {"organizer_id": shop["other"]["id"]}})
    assert r.status_code == 403
    head, rows = table(client, shop["org"], {"entity_type": "event", "columns": ["id"], "filters": {"organizer_id": shop["org"]["id"]}})
    assert len(rows) == 3                                                                 # свой номер указать можно


def test_validation_returns_all_field_errors_at_once(client, shop):
    r = call(client, "POST", "/export/jobs", shop["org"], json={
        "entity_type": "event", "columns": ["title", "nope", "title"],
        "filters": {"status": "zzz", "date_from": "31.12.2026", "category_id": "abc", "bogus": 1, "q": 5}})
    assert r.status_code == 422
    errors = errors_of(r)
    assert set(errors) == {"columns", "filters.status", "filters.date_from", "filters.category_id", "filters.bogus", "filters.q"}
    assert "Неизвестный фильтр" in errors["filters.bogus"] and "допустимо" in errors["filters.status"]
    for body, field in (({"columns": []}, "columns"), ({"columns": "title"}, "columns"), ({"format": "docx"}, "format"),
                        ({"encoding": "koi8"}, "encoding"), ({"delimiter": "ab"}, "delimiter"), ({"ids": [0]}, "ids"), ({"ids": []}, "ids"),
                        ({"ids": list(range(1, 10_002))}, "ids"), ({"filters": []}, "filters"), ({"entity_type": "bogus"}, "entity_type"),
                        ({"template_id": 0}, "template_id")):
        r = call(client, "POST", "/export/jobs", shop["org"], json=dict({"entity_type": "event"}, **body))
        assert r.status_code == 422 and field in errors_of(r), (body, r.text)
    r = call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "event", "unknown_field": 1})
    assert r.status_code == 422
    r = call(client, "POST", "/export/jobs", shop["org"], json={})
    assert r.status_code == 422 and "Укажите источник" in errors_of(r)["entity_type"]


def test_encodings_and_delimiters_of_csv(client, shop, make_event):
    emoji = make_event(shop["org"]["id"], shop["msk"]["id"], title="Саксофон 🎷 №1 «ёлка» " + shop["tag"], status="draft")
    base = {"entity_type": "event", "columns": ["title", "venue_address", "revenue"], "filters": {"status": ["published", "draft"]}}
    job, r = fetch(client, shop["org"], dict(base, format="csv", encoding="cp1251"))
    assert r.headers["content-type"] == "text/csv; charset=windows-1251" and not r.content.startswith(b"\xef\xbb\xbf")
    text = r.content.decode("cp1251")
    assert "Джаз-вечер " + shop["tag"] in text and "№1 «ёлка»" in text
    assert "Саксофон ? №1" in text and "Windows-1251" in job["message"]                  # нет в кодировке — «?», и пользователь предупреждён
    job, r = fetch(client, shop["org"], dict(base, format="csv", encoding="utf-8"))
    assert not r.content.startswith(b"\xef\xbb\xbf") and "🎷" in r.content.decode("utf-8")
    job, r = fetch(client, shop["org"], dict(base, format="csv", delimiter="tab"))
    rows = csv_rows(r, "\t")
    assert rows[0] == [label("event", k) for k in base["columns"]] and any(row[1] == "ул. Арбат, 1" and row[2] == "3800,00" for row in rows[1:])
    job, r = fetch(client, shop["org"], dict(base, format="csv", delimiter=","))
    rows = csv_rows(r, ",")
    assert any(row[1] == "ул. Арбат, 1" and row[2] == "3800.00" for row in rows[1:])      # запятая — разделитель, поэтому дробная часть через точку
    job, r = fetch(client, shop["org"], dict(base, format="json", encoding="cp1251"))
    assert r.headers["content-type"] == "application/json; charset=utf-8" and "🎷" in r.content.decode("utf-8")   # JSON всегда UTF-8
    assert emoji


def test_empty_result_is_header_only_file(client, shop):
    job, r = fetch(client, shop["org"], {"entity_type": "event", "columns": ["id", "title"], "filters": {"q": uniq("нет-таких-")}})
    assert job["rows_total"] == 0 and job["rows_ok"] == 0 and job["has_file"] is True and "строк нет" in job["message"]
    assert csv_rows(r) == [["Номер", "Название"]]


def test_preview_returns_three_rows_and_total_without_creating_a_job(client, shop, make_event):
    for _ in range(3):
        make_event(shop["org"]["id"], shop["msk"]["id"], title="Лишнее " + shop["tag"])
    before = scalar("SELECT count(*) FROM import_job WHERE user_id = %s", shop["org"]["id"])
    r = call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "event", "columns": ["title", "status", "start_at", "tickets_sold", "is_external"],
                                                                 "filters": {"q": shop["tag"]}, "preview": True})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["rows_total"] == 6 and len(data["rows"]) == 3 and data["columns"] == ["title", "status", "start_at", "tickets_sold", "is_external"]
    assert data["headers"] == ["Название", "Статус", "Начало", "Продано", "Из внешнего источника"]
    assert data["format"] == "csv" and data["encoding"] == "utf-8-sig" and data["delimiter"] == ";" and data["file_name"].endswith(".csv")
    assert all(row[1] in ("Опубликовано", "Черновик", "Отменено") and row[4] == "Нет" for row in data["rows"])
    assert scalar("SELECT count(*) FROM import_job WHERE user_id = %s", shop["org"]["id"]) == before          # задача не создаётся
    bad = call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "event", "columns": ["nope"], "preview": True})
    assert bad.status_code == 422                                                                              # те же проверки, что и при запуске
    assert call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "audit_log", "preview": True}).status_code == 403


def test_pdf_limits(client, shop, monkeypatch):
    many = [f.key for f in df.EXPORT_FIELDS["event"]][: tabular.PDF_MAX_COLUMNS + 1]
    r = call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "event", "format": "pdf", "columns": many})
    assert r.status_code == 422 and "не более %d столбцов" % tabular.PDF_MAX_COLUMNS in errors_of(r)["columns"]
    assert call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "event", "format": "csv", "columns": many}).status_code == 202
    monkeypatch.setattr(exporter, "PDF_MAX_ROWS", 2)                                      # трёх мероприятий организатора больше предела
    r = call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "event", "format": "pdf", "columns": ["title"]})
    assert r.status_code == 422 and "не более 2 строк" in errors_of(r)["format"] and "по вашим условиям их 3" in errors_of(r)["format"]
    assert call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "event", "format": "pdf", "columns": ["title"],
                                                                    "filters": {"status": "draft"}}).status_code == 202


# ---------------------------------------------------------------- ПТ-22: заказы с билетами и маскирование покупателя

ORDER_COLUMNS = ["order_number", "status", "total_amount", "payment_method", "tickets_count", "items", "ticket_codes", "event_title",
                 "venue_name", "buyer_name", "buyer_email", "buyer_phone"]


def test_pt22_orders_with_tickets_and_event_buyer_masked_for_organizer(client, shop):
    L = lambda key: label("order", key)                                                    # noqa: E731
    head, rows = table(client, shop["org"], {"entity_type": "order", "columns": ORDER_COLUMNS})
    by = {r[L("order_number")]: r for r in rows}
    assert set(by) == {shop["paid"]["number"], shop["new"]["number"], shop["cancelled"]["number"]}     # заказ на чужое мероприятие не виден
    paid = by[shop["paid"]["number"]]
    assert paid[L("status")] == df.ORDER_STATUS_LABELS["paid"] and paid[L("total_amount")] == "3800,00"
    assert paid[L("payment_method")] == df.PAYMENT_LABELS["wallet"] and paid[L("tickets_count")] == "3"
    assert paid[L("items")] == "Партер × 2; Балкон × 1"
    assert sorted(paid[L("ticket_codes")].split("; ")) == sorted(shop["paid"]["codes"]) and len(shop["paid"]["codes"]) == 3
    assert paid[L("event_title")] == "Джаз-вечер " + shop["tag"] and paid[L("venue_name")] == shop["msk"]["name"]
    # контакты покупателя в маске: организатор может узнать покупателя при обращении, но не получить адреса для рассылки
    assert paid[L("buyer_name")] == "Иван П." and "Петров" not in paid[L("buyer_name")]
    assert paid[L("buyer_email")] == mask_email(shop["ivan"]["email"]) and shop["ivan"]["email"] not in paid[L("buyer_email")]
    assert paid[L("buyer_phone")] == mask_phone("+79991234567") and paid[L("buyer_phone")].endswith("67") and "999" not in paid[L("buyer_phone")]
    new = by[shop["new"]["number"]]
    assert new[L("status")] == df.ORDER_STATUS_LABELS["new"] and new[L("ticket_codes")] == "" and new[L("tickets_count")] == "1"
    assert new[L("buyer_phone")] == ""                                                        # у второго покупателя телефона нет
    cancelled = by[shop["cancelled"]["number"]]
    assert cancelled[L("status")] == df.ORDER_STATUS_LABELS["cancelled"] and cancelled[L("items")] == "Балкон × 1"


def test_orders_are_unmasked_for_admin_and_isolated_between_organizers(client, shop):
    L = lambda key: label("order", key)                                                    # noqa: E731
    head, rows = table(client, shop["admin"], {"entity_type": "order", "columns": ORDER_COLUMNS, "filters": {"event_id": shop["e1"]}})
    paid = next(r for r in rows if r[L("order_number")] == shop["paid"]["number"])
    assert len(rows) == 3 and paid[L("buyer_name")] == "Иван Петров" and paid[L("buyer_email")] == shop["ivan"]["email"]
    assert paid[L("buyer_phone")] == "+79991234567"
    # другой организатор видит только заказы на своё мероприятие
    head, rows = table(client, shop["other"], {"entity_type": "order", "columns": ["order_number", "event_title"]})
    assert [r[L("order_number")] for r in rows] == [shop["foreign_order"]["number"]]
    assert call(client, "POST", "/export/jobs", shop["other"], json={"entity_type": "order", "filters": {"event_id": shop["e1"]}}).status_code == 404
    assert call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "order", "filters": {"event_id": 2_000_000_000}}).status_code == 404
    head, rows = table(client, shop["org"], {"entity_type": "order", "columns": ["order_number"]})
    assert shop["foreign_order"]["number"] not in {r[L("order_number")] for r in rows}


def test_order_filters(client, shop):
    org = shop["org"]
    numbers = lambda flt: {r["Номер заказа"] for r in table(client, org, {"entity_type": "order", "columns": ["order_number"], "filters": flt})[1]}   # noqa: E731
    paid, new, cancelled = shop["paid"]["number"], shop["new"]["number"], shop["cancelled"]["number"]
    # Фиксированные моменты по обе стороны полуночи Москвы; последний момент дня
    # содержит микросекунды и должен включаться в date_to.
    db(lambda c: c.exec_driver_sql("""
        UPDATE order_header SET created_at = '2026-11-28 20:59:59.999999+00',
               paid_at = CASE WHEN id = %s THEN '2026-11-28 20:59:59.999999+00'::timestamptz ELSE paid_at END
        WHERE id = ANY(%s)
    """, (shop["paid"]["id"], [shop["paid"]["id"], shop["new"]["id"]])))
    db(lambda c: c.exec_driver_sql("UPDATE order_header SET created_at = '2026-11-28 21:00:00+00' WHERE id = %s", (shop["cancelled"]["id"],)))
    first, last = datetime(2026, 11, 28).date(), datetime(2026, 11, 29).date()
    assert numbers({"status": "paid"}) == {paid}
    assert numbers({"status": ["new", "cancelled"]}) == {new, cancelled}
    assert numbers({"number": paid[-7:]}) == {paid}
    assert numbers({"event_id": shop["e1"], "status": "new"}) == {new}
    assert numbers({"date_from": first.isoformat()}) == {paid, new, cancelled}
    assert numbers({"date_to": last.isoformat()}) == {paid, new, cancelled}
    assert numbers({"date_to": first.isoformat()}) == {paid, new}
    assert numbers({"date_from": last.isoformat()}) == {cancelled}
    assert numbers({"date_from": (last + timedelta(days=1)).isoformat()}) == set()
    assert numbers({"date_to": (first - timedelta(days=1)).isoformat()}) == set()
    assert numbers({"status": "refunded"}) == set()


# ---------------------------------------------------------------- продажи по типам билетов

def test_ticket_type_sales_by_event(client, shop):
    columns = ["name", "price", "quantity_total", "quantity_available", "is_active", "sold", "reserved", "revenue", "sold_percent", "event_title"]
    head, rows = table(client, shop["org"], {"entity_type": "ticket_type", "columns": columns, "filters": {"event_id": shop["e1"]}})
    L = lambda key: label("ticket_type", key)                                              # noqa: E731
    assert [r[L("name")] for r in rows] == ["Партер", "Балкон", "Архивный"]
    parter, balkon, archive = rows
    assert (parter[L("price")], parter[L("quantity_total")], parter[L("quantity_available")], parter[L("is_active")]) == ("1500,00", "10", "7", "Да")
    assert (parter[L("sold")], parter[L("reserved")], parter[L("revenue")], parter[L("sold_percent")]) == ("2", "1", "3000,00", "20")
    assert (balkon[L("sold")], balkon[L("reserved")], balkon[L("revenue")], balkon[L("sold_percent")]) == ("1", "0", "800,00", "20")
    assert (archive[L("is_active")], archive[L("sold")], archive[L("revenue")], archive[L("sold_percent")]) == ("Нет", "0", "0,00", "0")
    assert parter[L("event_title")] == "Джаз-вечер " + shop["tag"]
    head, rows = table(client, shop["org"], {"entity_type": "ticket_type", "columns": ["name"], "filters": {"event_id": shop["e1"]}, "ids": [shop["balkon"]]})
    assert [r[L("name")] for r in rows] == ["Балкон"]


def test_ticket_type_needs_own_event(client, shop):
    r = call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "ticket_type"})
    assert r.status_code == 422 and "Укажите условие" in errors_of(r)["filters.event_id"]
    assert call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "ticket_type", "filters": {"event_id": shop["e4"]}}).status_code == 404
    assert call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": "ticket_type", "filters": {"event_id": 2_000_000_000}}).status_code == 404
    head, rows = table(client, shop["admin"], {"entity_type": "ticket_type", "columns": ["name"], "filters": {"event_id": shop["e4"]}})
    assert [r["Тип билета"] for r in rows] == ["Чужой тип"]


# ---------------------------------------------------------------- журнал аудита и пользователи (только администратору)

def test_audit_export_scrubs_secrets_and_is_admin_only(client, shop):
    probe = uniq("probe")
    db(lambda c: c.exec_driver_sql("""
        INSERT INTO audit_log (user_id, action, entity_type, entity_id, severity, old_values, new_values, ip_address)
        VALUES (%s, 'update', %s, 7, 'warning', CAST(%s AS jsonb), CAST(%s AS jsonb), '10.1.2.3')""",
                                   (shop["org"]["id"], probe, json.dumps({"password_hash": "$argon2id$секрет", "title": "было"}),
                                    json.dumps({"profile": {"token": "abc123", "city": "Москва"}, "password": "p", "list": [{"api_key": "k"}]}))))
    columns = ["id", "action", "severity", "entity_type", "entity_id", "ip_address", "user_id", "user_login", "old_values", "new_values"]
    flt = {"entity_type": probe}
    job, r = fetch(client, shop["admin"], {"entity_type": "audit_log", "format": "json", "columns": columns, "filters": flt})
    [row] = json.loads(r.content)
    assert row["action"] == "update" and row["severity"] == "warning" and row["ip_address"] == "10.1.2.3" and row["entity_id"] == 7
    assert row["user_id"] == shop["org"]["id"] and row["user_login"] == shop["org"]["login"]
    assert row["old_values"] == {"password_hash": "***", "title": "было"}
    assert row["new_values"] == {"profile": {"token": "***", "city": "Москва"}, "password": "***", "list": [{"api_key": "***"}]}
    assert b"argon2id" not in r.content and b"abc123" not in r.content
    head, rows = table(client, shop["admin"], {"entity_type": "audit_log", "columns": columns, "filters": flt})
    assert rows[0][label("audit_log", "severity")] == df.SEVERITY_LABELS["warning"] and "***" in rows[0][label("audit_log", "new_values")]
    for filters in ({"severity": "warning", "entity_type": probe}, {"action": "update", "entity_type": probe}, {"user_id": shop["org"]["id"], "entity_type": probe}):
        assert len(table(client, shop["admin"], {"entity_type": "audit_log", "columns": ["id"], "filters": filters})[1]) == 1, filters
    assert not table(client, shop["admin"], {"entity_type": "audit_log", "columns": ["id"], "filters": {"severity": "error", "entity_type": probe}})[1]
    for entity in ("audit_log", "user"):
        r = call(client, "POST", "/export/jobs", shop["org"], json={"entity_type": entity})
        assert r.status_code == 403 and "только администратору" in r.json()["detail"]


def test_users_export_for_admin(client, shop):
    columns = ["id", "login", "full_name", "email", "role", "is_active", "two_factor_enabled", "deleted_at"]
    head, rows = table(client, shop["admin"], {"entity_type": "user", "columns": columns, "filters": {"role": "organizer", "q": shop["org"]["login"]}})
    L = lambda key: label("user", key)                                                     # noqa: E731
    assert len(rows) == 1 and rows[0][L("login")] == shop["org"]["login"] and rows[0][L("role")] == df.ROLE_LABELS["organizer"]
    assert rows[0][L("is_active")] == "Да" and rows[0][L("two_factor_enabled")] == "Нет" and rows[0][L("deleted_at")] == ""
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET is_active = false WHERE id = %s", (shop["anna"]["id"],)))
    head, rows = table(client, shop["admin"], {"entity_type": "user", "columns": ["login", "is_active"], "filters": {"is_active": False, "q": shop["anna"]["login"]}})
    assert [(r[L("login")], r[L("is_active")]) for r in rows] == [(shop["anna"]["login"], "Нет")]
    assert not table(client, shop["admin"], {"entity_type": "user", "columns": ["login"], "filters": {"is_active": True, "q": shop["anna"]["login"]}})[1]
    job, r = fetch(client, shop["admin"], {"entity_type": "user", "format": "json", "columns": ["login", "role"], "filters": {"q": shop["org"]["login"]}})
    assert json.loads(r.content) == [{"login": shop["org"]["login"], "role": "organizer"}]


def test_export_is_written_to_audit_log(client, shop):
    job, _ = fetch(client, shop["org"], {"entity_type": "event", "columns": ["id"]})
    rows = db(lambda c: c.exec_driver_sql("SELECT user_id, severity, new_values FROM audit_log WHERE action = 'export' AND entity_type = 'import_job' AND entity_id = %s",
                                          (job["id"],)).fetchall())
    assert len(rows) == 1 and rows[0][0] == shop["org"]["id"] and rows[0][1] == "info"
    assert rows[0][2]["entity"] == "event" and rows[0][2]["rows"] == 3 and rows[0][2]["format"] == "csv" and rows[0][2]["status"] == "done"
    job, _ = fetch(client, shop["admin"], {"entity_type": "user", "columns": ["id"], "filters": {"q": shop["org"]["login"]}})
    assert scalar("SELECT severity FROM audit_log WHERE action = 'export' AND entity_id = %s", job["id"]) == "warning"   # выгрузка персональных данных заметна


# ---------------------------------------------------------------- шаблоны экспорта

def make_template(client, user, **over):
    body = {"name": uniq("Шаблон "), "template_type": "export", "entity_type": "event", "file_format": "csv", "encoding": "utf-8", "delimiter": ";",
            "column_mapping": {"Мероприятие": "title"}}
    body.update(over)
    r = call(client, "POST", "/templates", user, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_template_supplies_format_encoding_delimiter_and_columns(client, shop):
    org = shop["org"]
    tpl = make_template(client, org, encoding="cp1251", delimiter="|", column_mapping={"Мероприятие": "title", "Выручка": "revenue", "Продано": "tickets_sold"})
    job, r = fetch(client, org, {"template_id": tpl["id"], "filters": {"status": "published"}})
    assert job["template_id"] == tpl["id"] and job["entity_type"] == "event" and job["options"]["encoding"] == "cp1251"
    assert r.headers["content-type"] == "text/csv; charset=windows-1251"
    rows = csv_rows(r, "|", "cp1251")
    assert rows[0] == ["Мероприятие", "Продано", "Выручка"]                       # заголовки — из шаблона, порядок столбцов — по каталогу
    assert rows[1] == ["Джаз-вечер " + shop["tag"], "3", "3800,00"] and len(rows) == 2
    # то, что передано в запросе, сильнее шаблона
    job, r = fetch(client, org, {"template_id": tpl["id"], "format": "json", "filters": {"status": "published"}})
    assert list(json.loads(r.content)[0]) == ["title", "tickets_sold", "revenue"]
    job, r = fetch(client, org, {"template_id": tpl["id"], "columns": ["id", "title"], "encoding": "utf-8", "delimiter": ",", "filters": {"status": "draft"}})
    assert csv_rows(r, ",", "utf-8") == [["Номер", "Мероприятие"], [str(shop["e2"]), "Черновик " + shop["tag"]]]   # у столбца без записи в шаблоне — обычная подпись
    # без сопоставления берутся столбцы по умолчанию
    bare = make_template(client, org, column_mapping={})
    job, r = fetch(client, org, {"template_id": bare["id"]})
    assert csv_rows(r)[0] == [label("event", k) for k in df.default_columns("event", admin=False)]


def test_template_problems(client, shop, make_user):
    org, other, admin = shop["org"], shop["other"], shop["admin"]
    tpl = make_template(client, org)
    r = call(client, "POST", "/export/jobs", org, json={"template_id": tpl["id"], "entity_type": "order"})
    assert r.status_code == 422 and "относится к источнику" in errors_of(r)["entity_type"]
    imp = make_template(client, org, template_type="import", column_mapping={"Название": "title", "Начало": "start_at", "Площадка": "venue_id"})
    r = call(client, "POST", "/export/jobs", org, json={"template_id": imp["id"]})
    assert r.status_code == 422 and "нужен шаблон экспорта" in errors_of(r)["template_id"]
    off = make_template(client, org, is_active=False)
    r = call(client, "POST", "/export/jobs", org, json={"template_id": off["id"]})
    assert r.status_code == 422 and "отключён" in errors_of(r)["template_id"]
    assert call(client, "POST", "/export/jobs", other, json={"template_id": tpl["id"]}).status_code == 404         # чужой шаблон
    assert call(client, "POST", "/export/jobs", org, json={"template_id": 2_000_000_000}).status_code == 404
    audit_tpl = make_template(client, admin, entity_type="audit_log", column_mapping={"Номер": "id"}, shared=True)
    assert call(client, "POST", "/export/jobs", org, json={"template_id": audit_tpl["id"]}).status_code == 403     # общий шаблон, но источник только для администратора
    assert call(client, "POST", "/export/jobs", admin, json={"template_id": audit_tpl["id"]}).status_code == 202
    admin_cols = make_template(client, admin, column_mapping={"Мероприятие": "title", "Организатор": "organizer_name"}, shared=True)
    job, r = fetch(client, org, {"template_id": admin_cols["id"], "filters": {"status": "draft"}})
    assert csv_rows(r)[0] == ["Мероприятие"]                  # столбец, недоступный организатору, из общего шаблона молча пропускается
    only_admin = make_template(client, admin, column_mapping={"Организатор": "organizer_name"}, shared=True)
    r = call(client, "POST", "/export/jobs", org, json={"template_id": only_admin["id"]})
    assert r.status_code == 422 and "нет столбцов, доступных вам" in errors_of(r)["template_id"]


# ---------------------------------------------------------------- задача, скачивание, права на файл

def queued_job(user_id, job_type="export", fmt="csv", entity="event") -> int:
    """Задача в очереди напрямую в БД (никто её не берёт): проверки состояний, лимита и отмены."""
    plan = exporter.Plan(entity, fmt, "utf-8-sig", ";", ["id"], {"id": "Номер"}, {}, [])
    return db(lambda c: jobs.create(c, user_id, job_type, entity, "Файл.%s" % fmt, fmt, None, plan.options(), limit=False))


def test_job_lifecycle_headers_and_listing(client, shop):
    org = shop["org"]
    r = call(client, "POST", "/export/jobs", org, json={"entity_type": "event", "columns": ["id", "title"]})
    assert r.status_code == 202
    started = r.json()
    assert r.headers["location"] == "/api/v1/jobs/%d" % started["id"] and started["status"] == "queued" and started["progress_percent"] == 0
    assert started["file_name"].startswith("Мероприятия_") and started["file_name"].endswith(".csv")
    job = wait(client, org, started["id"])
    assert job["status"] == "done" and job["file_name"] == started["file_name"] and job["rows_total"] == job["rows_ok"] == 3 and job["rows_failed"] == 0
    assert job["can_cancel"] is False and job["has_file"] is True and job["message"].startswith("Выгружено строк: 3")
    assert set(job["options"]) >= {"format", "encoding", "delimiter", "columns", "filters", "selected", "scheduled"}
    assert job["options"]["columns"] == ["id", "title"] and job["options"]["scheduled"] is False
    assert not ({"ids", "headers", "ip"} & set(job["options"]))                          # служебное наружу не отдаётся
    r = call(client, "GET", "/jobs/%d/file" % job["id"], org)
    assert r.status_code == 200 and r.headers["content-disposition"] == exporter.content_disposition(job["file_name"])
    assert "filename*=UTF-8''%D0%9C%D0%B5%D1%80%D0%BE" in r.headers["content-disposition"] and 'filename="' in r.headers["content-disposition"]
    listed = call(client, "GET", "/jobs", org, params={"job_type": "export", "status": "done", "entity_type": "event"}).json()
    assert job["id"] in [i["id"] for i in listed["items"]]
    assert call(client, "GET", "/jobs", org, params={"job_type": "import"}).json()["total"] == 0


def test_download_rules(client, shop, make_user):
    org, other, admin = shop["org"], shop["other"], shop["admin"]
    job, _ = fetch(client, org, {"entity_type": "event", "columns": ["id"]})
    path = "/jobs/%d/file" % job["id"]
    assert call(client, "GET", path, other).status_code == 404                           # чужая задача неотличима от несуществующей
    assert call(client, "GET", path, admin).status_code == 200                           # администратору доступна любая
    assert call(client, "GET", path, None).status_code == 401
    assert call(client, "GET", path, make_user("user")).status_code == 403
    assert call(client, "GET", "/jobs/2000000000/file", org).status_code == 404
    # у задачи импорта файла результата нет
    imp = queued_job(org["id"], "import")
    assert jobs.claim(imp) is not None and jobs.finish(imp, "done", rows_total=1, rows_ok=1)
    r = call(client, "GET", "/jobs/%d/file" % imp, org)
    assert r.status_code == 404 and "импорта" in r.json()["detail"]
    # ещё не готова
    waiting = queued_job(org["id"])
    r = call(client, "GET", "/jobs/%d/file" % waiting, org)
    assert r.status_code == 409 and r.json()["code"] == "job_not_ready"
    # отменённая в очереди — «ошибочная», файла нет
    assert call(client, "POST", "/jobs/%d/cancel" % waiting, org).json()["status"] == "failed"
    r = call(client, "GET", "/jobs/%d/file" % waiting, org)
    assert r.status_code == 404 and "Файла нет" in r.json()["detail"]
    # срок хранения истёк: файл удалён, задача осталась
    jobs.result_path(job["id"], "csv").unlink()
    r = call(client, "GET", path, org)
    assert r.status_code == 404 and r.json()["code"] == "file_expired"
    assert call(client, "GET", "/jobs/%d" % job["id"], org).json()["has_file"] is False


def test_at_most_three_active_jobs_per_user(client, shop):
    org = shop["org"]
    waiting = [queued_job(org["id"]) for _ in range(3)]
    r = call(client, "POST", "/export/jobs", org, json={"entity_type": "event"})
    assert r.status_code == 409 and r.json()["code"] == "too_many_jobs"
    assert call(client, "POST", "/export/jobs", shop["other"], json={"entity_type": "event"}).status_code == 202      # у другого пользователя свои три
    for job_id in waiting:
        assert call(client, "POST", "/jobs/%d/cancel" % job_id, org).status_code == 200
    assert call(client, "POST", "/export/jobs", org, json={"entity_type": "event"}).status_code == 202


def test_plain_user_and_anonymous_cannot_export(client, shop, make_user):
    for who in (make_user("user"), None):
        r = call(client, "POST", "/export/jobs", who, json={"entity_type": "event"})
        assert r.status_code == (403 if who else 401)


# ---------------------------------------------------------------- ПТ-23: прогресс, отмена, повторный запуск, единый снимок

def bulk_events(org_id, venue_id, count, prefix="Массовое "):
    db(lambda c: c.exec_driver_sql("""
        INSERT INTO event (organizer_id, venue_id, category_id, title, description, start_at, end_at, status, published_at)
        SELECT %s, %s, 1, CAST(%s AS text) || g, 'Подробное описание мероприятия ' || g, now() + make_interval(hours => g), now() + make_interval(hours => g + 2),
               'published', now()
          FROM generate_series(1, %s) g""", (org_id, venue_id, prefix, count)))


@pytest.fixture()
def slow(monkeypatch):
    """Пакеты по 100 строк и пауза после каждого: за это время задачу можно наблюдать, отменить и изменить данные."""
    real = jobs.progress

    def slow_progress(*args, **kwargs):
        time.sleep(0.03)
        return real(*args, **kwargs)
    monkeypatch.setattr(jobs, "progress", slow_progress)
    monkeypatch.setattr(exporter, "BATCH_SIZE", 100)


def watch(client, user, job_id, until, timeout=20):
    """Опрашивает задачу, пока не выполнится условие until(job); возвращает все наблюдения."""
    seen, end = [], time.time() + timeout
    while time.time() < end:
        job = call(client, "GET", "/jobs/%d" % job_id, user).json()
        seen.append(job)
        if until(job):
            return seen
        time.sleep(0.02)
    raise AssertionError("не дождались: %s" % seen[-1])


def test_pt23_progress_cancel_and_rerun(client, shop, slow):
    org = shop["org"]
    bulk_events(org["id"], shop["msk"]["id"], 2500)
    body = {"entity_type": "event", "columns": ["id", "title", "start_at", "venue_name", "tickets_sold"]}
    started = export(client, org, body)
    seen = watch(client, org, started["id"], lambda j: j["status"] == "running" and j["progress_percent"] >= 20)
    job = seen[-1]
    assert job["rows_total"] == 2503 and 20 <= job["progress_percent"] < 100 and job["can_cancel"] is True and job["has_file"] is False
    r = call(client, "POST", "/jobs/%d/cancel" % started["id"], org)
    assert r.status_code == 200 and r.json()["cancel_requested"] is True
    final = wait(client, org, started["id"])
    assert final["status"] == "failed" and final["has_file"] is False and final["message"] == exporter.CANCELLED_MESSAGE
    assert 0 < final["rows_ok"] < 2503
    assert not jobs.job_dir(started["id"]).exists()                                       # недописанного файла нет
    assert call(client, "GET", "/jobs/%d/file" % started["id"], org).status_code == 404
    assert scalar("SELECT new_values->>'status' FROM audit_log WHERE action = 'export' AND entity_id = %s", started["id"]) == "failed"
    # повторный запуск доходит до конца; проценты по пути только растут
    again = export(client, org, body)
    seen = watch(client, org, again["id"], lambda j: j["status"] in TERMINAL)
    percents = [j["progress_percent"] for j in seen]
    assert percents == sorted(percents) and len(set(percents)) >= 4 and seen[-1]["status"] == "done"
    done = seen[-1]
    assert done["rows_total"] == done["rows_ok"] == 2503 and done["progress_percent"] == 100 and done["has_file"] is True
    rows = csv_rows(call(client, "GET", "/jobs/%d/file" % again["id"], org))
    assert len(rows) == 2504 and len({row[0] for row in rows[1:]}) == 2503


def test_export_reads_one_snapshot_of_the_data(client, shop, slow):
    org = shop["org"]
    bulk_events(org["id"], shop["msk"]["id"], 1500)
    before = scalar("SELECT max(id) FROM event WHERE organizer_id = %s", org["id"])
    started = export(client, org, {"entity_type": "event", "columns": ["id"]})
    watch(client, org, started["id"], lambda j: j["status"] == "running" and j["progress_percent"] >= 10)
    bulk_events(org["id"], shop["msk"]["id"], 50, prefix="Добавлено ")                    # пока идёт выгрузка, появились новые мероприятия
    job = wait(client, org, started["id"])
    assert scalar("SELECT count(*) FROM event WHERE organizer_id = %s", org["id"]) == 1553
    assert job["status"] == "done" and job["rows_total"] == job["rows_ok"] == 1503      # в файле — ровно то, что было на момент начала
    ids = [int(row[0]) for row in csv_rows(call(client, "GET", "/jobs/%d/file" % started["id"], org))[1:]]
    assert len(ids) == 1503 and max(ids) <= before


def test_rights_are_checked_again_when_the_job_runs(client, shop):
    org, admin = shop["org"], shop["admin"]
    waiting = queued_job(org["id"])
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET is_active = false WHERE id = %s", (org["id"],)))     # отключили, пока задача ждала
    exporter.run_export_job(waiting)
    job = call(client, "GET", "/jobs/%d" % waiting, admin).json()
    assert job["status"] == "failed" and job["message"] == exporter.ACCOUNT_MESSAGE and job["has_file"] is False
    boss = shop["admin"]
    sensitive = queued_job(boss["id"], entity="audit_log")
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET role_id = (SELECT id FROM user_role WHERE code = 'organizer') WHERE id = %s", (boss["id"],)))
    exporter.run_export_job(sensitive)                                                     # администратора понизили, пока задача ждала
    status, message = db(lambda c: c.exec_driver_sql("SELECT status::text, options->'result'->>'message' FROM import_job WHERE id = %s", (sensitive,)).fetchone())
    assert status == "failed" and "только администратору" in message and not jobs.job_dir(sensitive).exists()


# ---------------------------------------------------------------- ПТ-24: запуск по расписанию из шаблона

def test_scheduled_run_follows_template_settings(client, shop):
    org = shop["org"]
    tpl = make_template(client, org, name=uniq("Каждые 5 минут "), file_format="csv", encoding="cp1251", delimiter="|",
                        column_mapping={"Название": "title", "Выручка": "revenue"}, schedule_cron="*/5 * * * *")
    actor = exporter.Actor(org["id"], False)
    job_id = db(lambda c: exporter.schedule(c, templates_row(c, actor, tpl["id"]), actor))
    assert scalar("SELECT status::text FROM import_job WHERE id = %s", job_id) == "queued"
    exporter.run_export_job(job_id)
    job = call(client, "GET", "/jobs/%d" % job_id, org).json()
    assert job["status"] == "done" and job["options"]["scheduled"] is True and job["template_id"] == tpl["id"] and job["has_file"] is True
    assert job["options"]["filters"] == {} and job["options"]["encoding"] == "cp1251"
    rows = csv_rows(call(client, "GET", "/jobs/%d/file" % job_id, org), "|", "cp1251")
    assert rows[0] == ["Название", "Выручка"] and len(rows) == 4                        # три мероприятия организатора: источник целиком
    assert {r[0] for r in rows[1:]} == {"Джаз-вечер " + shop["tag"], "Черновик " + shop["tag"], "Отменённый " + shop["tag"]}
    # лимит «три активные задачи» расписание не останавливает
    for _ in range(3):
        queued_job(org["id"])
    assert db(lambda c: exporter.schedule(c, templates_row(c, actor, tpl["id"]), actor))
    for item in call(client, "GET", "/jobs", org, params={"status": "queued"}).json()["items"]:
        call(client, "POST", "/jobs/%d/cancel" % item["id"], org)


def templates_row(conn, actor, template_id):
    from app.services import templates
    return templates.row_of(conn, actor, template_id)


# ---------------------------------------------------------------- вспомогательные функции

def test_content_disposition_keeps_russian_name_and_blocks_header_injection():
    header = exporter.content_disposition("Мероприятия_2026-12-01_15-30.csv")
    assert header == 'attachment; filename="2026-12-01_15-30.csv"; filename*=UTF-8\'\'%D0%9C%D0%B5%D1%80%D0%BE%D0%BF%D1%80%D0%B8%D1%8F%D1%82%D0%B8%D1%8F_2026-12-01_15-30.csv'
    evil = exporter.content_disposition('a"b\r\nX-Evil: 1.csv')
    assert "\r" not in evil and "\n" not in evil and evil.count('"') == 2           # перевод строки не вырывается из заголовка
    assert re.fullmatch(r'attachment; filename="[A-Za-z0-9._-]+"; filename\*=UTF-8\'\'[A-Za-z0-9._%-]+', evil)
    assert exporter.content_disposition("Отчёт.xlsx").startswith('attachment; filename="export.xlsx"')


def test_human_size_description_of_filters_and_nested_json_values():
    assert exporter.human_size(512) == "512 Б" and exporter.human_size(2048) == "2,0 КБ" and exporter.human_size(5 * 1024 * 1024) == "5,0 МБ"
    text = exporter.describe_filters("event", {"status": ["published", "draft"], "date_from": "2026-12-01", "category_id": 2}, 2)
    assert text == "Статус: Опубликовано, Черновик; Начало не раньше: 2026-12-01; Категория: 2; выделенных строк: 2"
    assert exporter.describe_filters("user", {"is_active": False}) == "Активные: нет" and exporter.describe_filters("event", {}) == ""
    assert tabular.to_json_value({"a": 1, "b": {"c": ["x", None, True]}}, "text") == {"a": 1, "b": {"c": ["x", None, True]}}
