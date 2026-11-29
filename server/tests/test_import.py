"""Импорт мероприятий (методы 89, 90 и 93–96): предпросмотр без записи, разбор каждого поля, режимы ошибок, пакетная запись,
откат, отмена, повторный запуск, права и сценарии приёмки ПТ-18, ПТ-19, ПТ-21."""
import csv
import io
import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import openpyxl
import pytest

from app.jobs import runner
from app.services import importer, jobs, tabular
from tests.conftest import API, call, db, scalar, uniq
from tests.helpers import errors_of

MOSCOW = ZoneInfo("Europe/Moscow")
HEAD = ["Название", "Начало", "Площадка", "Окончание", "Категория", "Описание", "Возраст", "Афиша", "Интересы"]
TERMINAL = ("done", "failed", "rolled_back")


# ---------------------------------------------------------------- помощники

def when(days: float = 10, hour: int = 19, tz=MOSCOW) -> str:
    """Начало в будущем в виде «2026-12-20 19:00» (местное время площадки)."""
    return "%s %02d:00" % ((datetime.now(tz) + timedelta(days=days)).date().isoformat(), hour)


def make_csv(rows, headers=HEAD, delimiter=";", encoding="utf-8") -> bytes:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\r\n")
    writer.writerow(headers)
    writer.writerows(rows)
    return buf.getvalue().encode(encoding)


def make_json(rows, headers=HEAD) -> bytes:
    return json.dumps([dict(zip(headers, r)) for r in rows], ensure_ascii=False).encode("utf-8")


def make_xlsx(rows, headers=HEAD, path=None) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(list(headers))
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def line(venue, title=None, start=None, **over):
    """Строка файла: допустимые значения, любое поле можно заменить по названию колонки."""
    values = {"Название": uniq("Концерт ") if title is None else title, "Начало": when() if start is None else start,
              "Площадка": venue["id"], "Окончание": "", "Категория": "",
              "Описание": "", "Возраст": "", "Афиша": "", "Интересы": ""}
    assert set(over) <= set(HEAD), "в line() нет колонки: %s" % sorted(set(over) - set(HEAD))
    values.update(over)
    return [values[h] for h in HEAD]


def upload(client, user, path, content, name="events.csv", options=None):
    return client.post(API + path, headers=user["h"], files={"file": (name, content, "application/octet-stream")},
                       data={"options": json.dumps(options or {}, ensure_ascii=False)})


def preview(client, user, content, name="events.csv", options=None):
    r = upload(client, user, "/import/preview", content, name, options)
    assert r.status_code == 200, r.text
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


def start(client, user, content, name="events.csv", options=None, expect=202):
    r = upload(client, user, "/import/jobs", content, name, options)
    assert r.status_code == expect, r.text
    return r.json()


def run(client, user, content, name="events.csv", options=None):
    """Запустить импорт и дождаться результата: итоговое состояние задачи."""
    return wait(client, user, start(client, user, content, name, options)["id"])


def events_of(user):
    return db(lambda c: c.exec_driver_sql(
        """SELECT title, status::text, venue_id, category_id, age_limit, start_at, end_at, description, image_url, id
             FROM event WHERE organizer_id = %s ORDER BY id""", (user["id"],)).fetchall())


def count_events(user) -> int:
    return scalar("SELECT count(*) FROM event WHERE organizer_id = %s", user["id"])


@pytest.fixture()
def org(make_user):
    return make_user("organizer")


@pytest.fixture()
def venue(make_venue):
    return make_venue(name=uniq("Зал "))


# ---------------------------------------------------------------- предпросмотр

def test_preview_shows_headers_sample_mapping_and_errors(client, org, venue):
    good = [line(venue) for _ in range(3)]
    bad = [line(venue, title=""), line(venue, start="2020-01-01 10:00"), line(venue, title="Нет")]
    data = preview(client, org, make_csv(good + bad))
    assert data["format"] == "csv" and data["encoding"] == "utf-8" and data["delimiter"] == ";"
    assert data["headers"] == HEAD
    assert data["rows_total"] == 6 and data["rows_ok"] == 3 and data["rows_failed"] == 3
    assert data["auto_mapped"] is True and data["can_continue"] is True and data["checked"] is True
    assert data["mapping"]["Название"] == "title" and data["mapping"]["Площадка"] == "venue_id" and data["mapping"]["Афиша"] == "image_url"
    assert data["missing_required"] == []
    # у каждой ошибки есть строка, колонка, поле, значение и причина; нумерация — как в файле (заголовок — строка 1)
    by_row = {e["row"]: e for e in data["errors"]}
    assert sorted(by_row) == [5, 6, 7]
    assert by_row[5]["field"] == "title" and by_row[5]["column"] == "Название" and "не указано" in by_row[5]["message"]
    assert by_row[6]["field"] == "start_at" and by_row[6]["value"] == "2020-01-01 10:00" and by_row[6]["message"] == "Начало должно быть в будущем"
    assert by_row[7]["message"] == "Название — от 5 до 120 символов" and by_row[7]["value"] == "Нет"
    assert [r["row"] for r in data["sample"]] == [2, 3, 4, 5, 6, 7]
    assert data["sample"][0]["cells"][0] == good[0][0] and data["sample"][0]["errors"] == []
    assert data["sample"][3]["errors"][0]["field"] == "title"
    assert any(f["key"] == "venue_id" and f["required"] for f in data["fields"])


def test_preview_writes_nothing(client, org, venue):
    before = scalar("SELECT count(*) FROM import_job WHERE user_id = %s", org["id"])
    preview(client, org, make_csv([line(venue), line(venue)]))
    assert count_events(org) == 0
    assert scalar("SELECT count(*) FROM import_job WHERE user_id = %s", org["id"]) == before


def test_preview_without_required_column_blocks_the_wizard_and_default_venue_unblocks_it(client, org, venue):
    """ПТ-18, первая часть: без колонки «Площадка» мастер не пускает дальше; значение по умолчанию это исправляет."""
    headers = [h for h in HEAD if h != "Площадка"]
    rows = [[v for h, v in zip(HEAD, line(venue)) if h != "Площадка"] for _ in range(4)]
    data = preview(client, org, make_csv(rows, headers))
    assert data["can_continue"] is False and data["missing_required"] == ["venue_id"] and data["checked"] is False
    assert data["errors"] == [] and data["rows_total"] == 4
    data = preview(client, org, make_csv(rows, headers), options={"defaults": {"venue_id": venue["id"]}})
    assert data["can_continue"] is True and data["checked"] is True and data["rows_ok"] == 4


def test_preview_full_report_is_a_csv_with_every_error(client, org, venue):
    rows = [line(venue, title="") for _ in range(250)] + [line(venue)]
    content = make_csv(rows)
    data = preview(client, org, content)
    assert data["errors_total"] == 250 and len(data["errors"]) == 200 and data["truncated"] is True and data["rows_failed"] == 250
    r = upload(client, org, "/import/preview?report=true", content)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    text = r.content.decode("utf-8-sig")
    lines = text.strip().split("\r\n")
    assert lines[0] == "Строка;Колонка;Поле;Значение;Причина" and len(lines) == 251
    assert r.content.startswith(b"\xef\xbb\xbf")


def test_preview_explicit_mapping_and_its_errors(client, org, venue):
    content = make_csv([["Оркестр на закате", when(), venue["id"]]], ["Что", "Когда", "Где"])
    data = preview(client, org, content, options={"mapping": {"Что": "title", "Когда": "start_at", "Где": "venue_id"}})
    assert data["auto_mapped"] is False and data["mapping"] == {"Что": "title", "Когда": "start_at", "Где": "venue_id"}
    assert data["rows_ok"] == 1
    r = upload(client, org, "/import/preview", content, options={"mapping": {"Что": "title", "Когда": "start_at", "Где": "nope", "Нет такой": "end_at"}})
    errors = errors_of(r)
    assert "Неизвестное поле" in errors["options.mapping.Где"]
    assert errors["options.mapping.Нет такой"] == "В файле нет колонки «Нет такой»"
    r = upload(client, org, "/import/preview", content, options={"mapping": {"Что": "title", "Когда": "title"}})
    assert "уже сопоставлено" in errors_of(r)["options.mapping.Когда"]


def test_preview_unmapped_columns_are_reported_as_warning(client, org, venue):
    content = make_csv([["Оркестр на закате", when(), venue["id"], "лишнее"]], ["Название", "Начало", "Площадка", "Заметка"])
    data = preview(client, org, content)
    assert data["mapping"]["Заметка"] is None
    assert any("Заметка" in w for w in data["warnings"])


def test_preview_formats_give_the_same_result(client, org, venue):
    """ПТ-21, подготовка: те же данные в CSV, JSON и XLSX проверяются одинаково. Нумерация: в CSV и XLSX заголовок — строка 1,
    в JSON записи нумеруются с 1, поэтому одна и та же ошибка в JSON на единицу меньше."""
    rows = [line(venue, **{"Интересы": "Джаз; Рок"}), line(venue, title=""), line(venue, start="2020-05-05 10:00"), line(venue, **{"Возраст": "12+"})]
    results, numbers = [], {}
    for content, name in ((make_csv(rows), "e.csv"), (make_json(rows), "e.json"), (make_xlsx(rows), "e.xlsx")):
        data = preview(client, org, content, name)
        errors = sorted(data["errors"], key=lambda e: e["row"])
        results.append((data["format"], data["rows_total"], data["rows_ok"], data["rows_failed"], [e["field"] for e in errors]))
        numbers[data["format"]] = [e["row"] for e in errors]
    assert [r[0] for r in results] == ["csv", "json", "xlsx"]
    assert len({r[1:] and (r[1], r[2], r[3], tuple(r[4])) for r in results}) == 1
    assert results[0][1:] == (4, 2, 2, ["title", "start_at"])
    assert numbers == {"csv": [3, 4], "xlsx": [3, 4], "json": [2, 3]}


def test_preview_encodings_and_delimiters(client, org, venue):
    rows = [line(venue, title="Вечер романсов"), line(venue, title="Ночь джаза")]
    for encoding, option in (("cp1251", "cp1251"), ("utf-8-sig", "utf-8-sig"), ("utf-8", "utf-8")):
        data = preview(client, org, make_csv(rows, encoding=encoding), options={"encoding": option})
        assert data["rows_ok"] == 2 and data["encoding"] == option
        assert data["sample"][0]["cells"][0] == "Вечер романсов"
    data = preview(client, org, make_csv(rows, delimiter=","), options={"delimiter": ","})
    assert data["rows_ok"] == 2 and data["delimiter"] == ","
    data = preview(client, org, make_csv(rows, delimiter="\t"), options={"delimiter": "tab"})
    assert data["rows_ok"] == 2
    # неверный разделитель: файл читается как одна колонка, сервер подсказывает вероятный разделитель
    data = preview(client, org, make_csv(rows, delimiter=","))
    assert len(data["headers"]) == 1 and data["suggested_delimiter"] == "," and data["can_continue"] is False
    assert any("разделитель" in w for w in data["warnings"])


def test_preview_wrong_encoding_is_a_clear_error(client, org, venue):
    rows = [line(venue, title="Вечер романсов номер %d" % i, **{"Описание": "Описание мероприятия номер %d, длинное описание" % i}) for i in range(400)]
    r = upload(client, org, "/import/preview", make_csv(rows, encoding="cp1251"))     # а читаем как utf-8
    assert r.status_code == 422
    assert any(e["field"] == "file" and "кодировк" in e["message"] for e in r.json()["errors"])


def test_preview_rejects_bad_files(client, org, venue):
    for content, name, text in ((b"", "a.csv", "пустой"), (make_csv([]), "a.csv", "нет строк"), (b"PK\x03\x04garbage", "a.xlsx", "XLSX"),
                                (b"{oops", "a.json", "JSON"), (b"a;b\n\x00\x01\x02;3", "a.csv", "двоичные")):
        r = upload(client, org, "/import/preview", content, name)
        assert r.status_code == 422, (name, r.text)
        assert any(e["field"] == "file" and text in e["message"] for e in r.json()["errors"]), (name, r.json())
    r = upload(client, org, "/import/preview", make_csv([line(venue)]), "data.bin")
    assert "options.format" in errors_of(r)
    assert preview(client, org, make_csv([line(venue)]), "data.bin", {"format": "csv"})["rows_total"] == 1


def test_bad_options_are_reported_by_field(client, org, venue):
    content = make_csv([line(venue)])
    r = client.post(API + "/import/preview", headers=org["h"], files={"file": ("a.csv", content)}, data={"options": "{не json"})
    assert r.status_code == 422 and errors_of(r)["options"].startswith("Параметры импорта")
    r = client.post(API + "/import/preview", headers=org["h"], files={"file": ("a.csv", content)}, data={"options": "[1, 2]"})
    assert r.status_code == 422
    errors = errors_of(upload(client, org, "/import/preview", content, options={"mode": "x", "format": "pdf", "encoding": "koi8", "delimiter": "ab",
                                                                                   "defaults": {"age_limit": 5}, "лишнее": 1}))
    assert {"options.mode", "options.format", "options.encoding", "options.delimiter", "options.defaults.age_limit", "options.лишнее"} <= set(errors)
    errors = errors_of(upload(client, org, "/import/preview", content, options={"defaults": {"venue_id": 999999999, "category_id": 999999999}}))
    assert errors["options.defaults.venue_id"] == "Площадка не найдена" and errors["options.defaults.category_id"] == "Категория не найдена"


def test_upload_size_limit(client, org):
    big = b"a;b\n" + b"1;2\n" * (13 * 1024 * 1024)                       # около 52 МБ — отклоняет сам сервер до разбора
    r = upload(client, org, "/import/preview", big)
    assert r.status_code == 413 and r.json()["code"] == "payload_too_large"
    middle = b"a;b\n" + b"1;2\n" * int(12.6 * 1024 * 1024)               # около 50,4 МБ — проходит ограничение запроса, но не лимит файла
    r = upload(client, org, "/import/preview", middle)
    assert r.status_code == 413 and "50 МБ" in r.json()["detail"]


# ---------------------------------------------------------------- права

def test_import_methods_need_login_and_role(client, make_user, org, venue):
    content = make_csv([line(venue)])
    for path in ("/import/preview", "/import/jobs"):
        r = client.post(API + path, files={"file": ("a.csv", content)}, data={"options": "{}"})
        assert r.status_code == 401, path
    for role in ("user", "moderator"):
        person = make_user(role)
        for path in ("/import/preview", "/import/jobs"):
            assert upload(client, person, path, content).status_code == 403, (role, path)
        for method, path in (("GET", "/jobs"), ("GET", "/jobs/1"), ("POST", "/jobs/1/cancel"), ("GET", "/jobs/1/report")):
            assert call(client, method, path, person).status_code == 403, (role, path)
    admin = make_user("admin")
    assert upload(client, admin, "/import/preview", content).status_code == 200


# ---------------------------------------------------------------- запуск и результат

def test_import_creates_drafts_and_reports_bad_rows(client, org, venue):
    """Режим по умолчанию — «только корректные»: хорошие строки записаны черновиками, плохие — в отчёте."""
    good_titles = [uniq("Джем-сейшн ") for _ in range(5)]
    rows = [line(venue, title=t) for t in good_titles] + [line(venue, title=""), line(venue, start="2019-01-01 10:00")]
    queued = start(client, org, make_csv(rows))
    assert queued["status"] == "queued" and queued["progress_percent"] == 0 and queued["rows_total"] == 0
    job = wait(client, org, queued["id"])
    assert job["status"] == "done" and job["progress_percent"] == 100
    assert (job["rows_total"], job["rows_ok"], job["rows_failed"]) == (7, 5, 2)
    assert job["job_type"] == "import" and job["entity_type"] == "event" and job["file_name"] == "events.csv"
    assert job["has_report"] is True and job["errors_total"] == 2 and "Создано мероприятий: 5" in job["message"]
    assert job["options"]["mode"] == "valid_only" and job["options"]["mapping"]["Название"] == "title"
    assert "ip" not in job["options"] and job["can_cancel"] is False and job["duration_seconds"] is not None
    stored = events_of(org)
    assert sorted(e[0] for e in stored) == sorted(good_titles)
    assert {e[1] for e in stored} == {"draft"}                                              # ИМП-08: черновики
    assert not Path(jobs.job_dir(job["id"])).exists()                                        # исходный файл удалён
    r = call(client, "GET", "/jobs/%d/report" % job["id"], org)
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    rows_out = list(csv.reader(r.content.decode("utf-8-sig").splitlines(), delimiter=";"))
    assert rows_out[0] == ["Строка", "Колонка", "Поле", "Значение", "Причина"]
    assert sorted((x[0], x[2]) for x in rows_out[1:]) == [("7", "title"), ("8", "start_at")]


def test_imported_fields_are_stored_as_in_the_file(client, org, make_venue):
    yekat = make_venue(name=uniq("Урал "), city_id=4)                                          # Екатеринбург, UTC+5
    other = make_venue(name=uniq("Невский "))
    start_local = when(20, 19, ZoneInfo("Asia/Yekaterinburg"))
    title = uniq("Фестиваль ")
    jazz_id = scalar("SELECT id FROM interest WHERE slug = 'jazz'")
    rock_id = scalar("SELECT id FROM interest WHERE slug = 'rock'")
    rows = [
        [title, start_local, yekat["name"], "", "Театр", "Подробное описание мероприятия для афиши", "16+", "https://example.org/a.jpg", "Джаз; %d" % rock_id],
        [uniq("Вечеринка "), "20.12.2031 21:30", other["id"], "21.12.2031 02:00", "7", "", 12, "", ""],
        [uniq("Лекция "), "2031-12-20T10:00:00+03:00", other["id"], "2031-12-20T12:30:00+03:00", "", "", "", "", ""],
    ]
    job = run(client, org, make_csv(rows))
    assert job["status"] == "done" and job["rows_ok"] == 3, job
    by_title = {e[0]: e for e in events_of(org)}
    first = by_title[title]
    assert first[2] == yekat["id"] and first[3] == 2 and first[4] == 16 and first[7].startswith("Подробное описание")
    assert first[8] == "https://example.org/a.jpg"
    assert first[5].astimezone(ZoneInfo("Asia/Yekaterinburg")).strftime("%Y-%m-%d %H:%M") == start_local    # местное время города площадки
    assert first[6] - first[5] == timedelta(hours=2)                                                       # окончание не указано — два часа
    interests = [r[0] for r in db(lambda c: c.exec_driver_sql("SELECT interest_id FROM event_interest WHERE event_id = %s ORDER BY 1", (first[9],)).fetchall())]
    assert interests == sorted([jazz_id, rock_id])
    second = next(e for e in by_title.values() if e[0].startswith("Вечеринка"))
    assert second[3] == 7 and second[4] == 12 and second[5].astimezone(MOSCOW).strftime("%Y-%m-%d %H:%M") == "2031-12-20 21:30"
    assert second[6] - second[5] == timedelta(hours=4, minutes=30)
    third = next(e for e in by_title.values() if e[0].startswith("Лекция"))
    assert third[3] == scalar("SELECT id FROM category WHERE slug = 'other'") and third[4] == 0 and third[7] is None  # «Другое», возраст 0
    assert third[5].astimezone(MOSCOW).strftime("%H:%M") == "10:00"


def test_defaults_fill_empty_cells(client, org, make_venue):
    venue_a = make_venue(name=uniq("Склад "))
    headers = ["Название", "Начало"]
    job = run(client, org, make_csv([[uniq("Ночной рынок "), when()], [uniq("Утренний рынок "), when(11)]], headers),
              options={"defaults": {"venue_id": venue_a["id"], "category_id": 3, "age_limit": 6}})
    assert job["status"] == "done" and job["rows_ok"] == 2, job
    assert job["options"]["defaults"] == {"venue_id": venue_a["id"], "category_id": 3, "age_limit": 6}
    assert {(e[2], e[3], e[4]) for e in events_of(org)} == {(venue_a["id"], 3, 6)}


def test_pt18_two_hundred_rows_with_errors_and_missing_venue_column(client, org, venue):
    """ПТ-18: 200 строк, у 6 нет названия, у 3 дата в прошлом, колонки «Площадка» нет."""
    headers = [h for h in HEAD if h != "Площадка"]

    def make(i):
        return [v for h, v in zip(HEAD, line(venue, title="" if i < 6 else uniq("Мероприятие "),
                                           start="2019-03-04 12:00" if 6 <= i < 9 else None)) if h != "Площадка"]

    content = make_csv([make(i) for i in range(200)], headers)
    wizard = preview(client, org, content)
    assert wizard["can_continue"] is False and wizard["missing_required"] == ["venue_id"]
    refused = upload(client, org, "/import/jobs", content)                                    # без площадки запуск отклонён
    assert refused.status_code == 422 and "options.mapping.venue_id" in errors_of(refused)
    assert count_events(org) == 0
    options = {"defaults": {"venue_id": venue["id"]}}
    checked = preview(client, org, content, options=options)
    assert (checked["rows_total"], checked["rows_ok"], checked["rows_failed"]) == (200, 191, 9)
    job = run(client, org, content, options=options)
    assert job["status"] == "done" and (job["rows_total"], job["rows_ok"], job["rows_failed"]) == (200, 191, 9)
    assert count_events(org) == 191 and {e[1] for e in events_of(org)} == {"draft"}
    report = call(client, "GET", "/jobs/%d/report" % job["id"], org).content.decode("utf-8-sig")
    entries = list(csv.reader(report.splitlines(), delimiter=";"))[1:]
    assert len(entries) == 9 and sorted({e[2] for e in entries}) == ["start_at", "title"]
    assert sorted(int(e[0]) for e in entries) == list(range(2, 11))


def test_pt19_all_or_nothing_rolls_everything_back_on_one_error(client, org, venue):
    """ПТ-19: одна ошибка в строке 57 — в режиме «всё или ничего» не записывается ничего, задача rolled_back, отчёт называет строку 57."""
    rows = [line(venue) for _ in range(100)]
    rows[55] = line(venue, title="")                    # строка файла 57: заголовок — строка 1, первая запись — строка 2
    job = run(client, org, make_csv(rows), options={"mode": "all_or_nothing"})
    assert job["status"] == "rolled_back" and job["rows_ok"] == 0 and job["rows_failed"] == 1 and job["rows_total"] == 100
    assert "ничего не записано" in job["message"]
    assert count_events(org) == 0
    entries = list(csv.reader(call(client, "GET", "/jobs/%d/report" % job["id"], org).content.decode("utf-8-sig").splitlines(), delimiter=";"))
    assert entries[1][0] == "57" and entries[1][2] == "title"
    clean = run(client, org, make_csv([line(venue) for _ in range(30)]), options={"mode": "all_or_nothing"})
    assert clean["status"] == "done" and clean["rows_ok"] == 30 and count_events(org) == 30


def test_pt21_csv_json_and_xlsx_give_the_same_outcome(client, make_user, venue):
    """ПТ-21: те же данные в трёх форматах — одно и то же число созданных и пропущенных строк, одни и те же мероприятия."""
    titles = ["Ночной джаз %d" % i for i in range(1, 9)]
    outcomes = []
    for content, name in ((None, "e.csv"), (None, "e.json"), (None, "e.xlsx")):
        person = make_user("organizer")
        rows = [line(venue, title=titles[i], start=when(10 + i), **{"Интересы": "Джаз|Рок"}) for i in range(8)]
        rows[2] = line(venue, title="", start=when(13))
        rows[5] = line(venue, title=titles[5], start="2018-01-01 10:00")
        body = {"e.csv": make_csv, "e.json": make_json, "e.xlsx": make_xlsx}[name](rows)
        job = run(client, person, body, name)
        assert job["status"] == "done", job
        outcomes.append(((job["rows_total"], job["rows_ok"], job["rows_failed"]),
                         sorted(e[0] for e in events_of(person)), sorted((e[3], e[4]) for e in events_of(person))))
    assert outcomes[0][0] == (8, 6, 2)
    assert outcomes[0] == outcomes[1] == outcomes[2]


def test_rerunning_the_same_file_does_not_create_duplicates(client, org, venue):
    rows = [line(venue, title="Вечер камерной музыки", start=when(12)), line(venue, title="Вечер органной музыки", start=when(12))]
    assert run(client, org, make_csv(rows))["rows_ok"] == 2
    again = run(client, org, make_csv(rows))
    assert again["status"] == "done" and again["rows_ok"] == 0 and again["rows_failed"] == 2 and "Ничего не загружено" in again["message"]
    report = call(client, "GET", "/jobs/%d/report" % again["id"], org).content.decode("utf-8-sig")
    assert "уже есть" in report and count_events(org) == 2
    # повтор внутри файла: вторая копия — ошибка, первая записана
    twin = line(venue, title="Вечер баянной музыки", start=when(15))
    job = run(client, org, make_csv([twin, twin]))
    assert (job["rows_ok"], job["rows_failed"]) == (1, 1)
    assert "Повтор строки 2" in call(client, "GET", "/jobs/%d/report" % job["id"], org).content.decode("utf-8-sig")
    # у другого организатора такое же мероприятие допустимо
    assert count_events(org) == 3


# ---------------------------------------------------------------- правила полей (приложение И) по строкам файла

def test_every_field_rule_is_reported_on_the_right_row(client, org, make_venue):
    """Одна строка файла — один случай; ошибка должна попасть именно в свою строку, с нужным полем и причиной."""
    venue = make_venue(name=uniq("Зал "))
    twin = uniq("Двойник ")
    make_venue(name=twin, city_id=1)
    make_venue(name=twin, city_id=2)
    interest = uniq("Тема ")
    db(lambda c: [c.exec_driver_sql("INSERT INTO interest (category_id, name, slug) VALUES (%s, %s, %s)", (cid, interest, uniq("s-"))) for cid in (1, 2)])
    cases = [
        ({}, None, None),
        ({"Название": ""}, "title", "не указано"),
        ({"Название": "   "}, "title", "не указано"),
        ({"Название": "Abcd"}, "title", "от 5 до 120"),
        ({"Название": "я" * 121}, "title", "от 5 до 120"),
        ({"Название": "я" * 120}, None, None),
        ({"Начало": ""}, "start_at", "не указано"),
        ({"Начало": "скоро"}, "start_at", "Дата и время"),
        ({"Начало": "31.02.2031 10:00"}, "start_at", "Дата и время"),
        ({"Начало": "2031/12/20 19:30"}, "start_at", "Дата и время"),
        ({"Начало": "2031-12-20"}, "start_at", "не только дату"),
        ({"Начало": "20.12.2031"}, "start_at", "не только дату"),
        ({"Начало": "2020-01-01 10:00"}, "start_at", "в будущем"),
        ({"Начало": "20.12.2031 19:30"}, None, None),
        ({"Начало": "2031-12-20T19:30:15Z"}, None, None),
        ({"Окончание": "2020-01-01 10:00"}, "end_at", "позже начала"),
        ({"Окончание": "не знаю"}, "end_at", "Дата и время"),
        ({"Начало": "2031-12-20 10:00", "Окончание": "2031-12-20 10:00"}, "end_at", "позже начала"),
        ({"Начало": "2031-12-20 10:00", "Окончание": "2032-01-20 10:00"}, "end_at", "14 дней"),
        ({"Начало": "2031-12-20 10:00", "Окончание": "2031-12-30 10:00"}, None, None),
        ({"Площадка": ""}, "venue_id", "не указана"),
        ({"Площадка": 999999999}, "venue_id", "не найдена"),
        ({"Площадка": "Площадки с таким названием нет"}, "venue_id", "не найдена"),
        ({"Площадка": twin}, "venue_id", "несколько"),
        ({"Площадка": venue["name"].upper()}, None, None),
        ({"Категория": "Театр"}, None, None),
        ({"Категория": " театр "}, None, None),
        ({"Категория": 3}, None, None),
        ({"Категория": "Несуществующая"}, "category_id", "не найдена"),
        ({"Категория": 9999999}, "category_id", "не найдена"),
        ({"Возраст": "12+"}, None, None),
        ({"Возраст": 18}, None, None),
        ({"Возраст": "7"}, "age_limit", "0, 6, 12, 16 или 18"),
        ({"Возраст": "много"}, "age_limit", "0, 6, 12, 16 или 18"),
        ({"Описание": "коротко"}, "description", "от 20 символов"),
        ({"Описание": "я" * 5001}, "description", "5000"),
        ({"Описание": "Достаточно подробное описание вечера"}, None, None),
        ({"Афиша": "ftp://example.org/a.jpg"}, "image_url", "http"),
        ({"Афиша": "https://example.org/a b.jpg"}, "image_url", "http"),
        ({"Афиша": "https://example.org/a.jpg"}, None, None),
        ({"Интересы": "Джаз; Рок | 3"}, None, None),
        ({"Интересы": "джаз"}, None, None),
        ({"Интересы": "Джаз; Нет такого интереса"}, "interests", "не найден"),
        ({"Интересы": "99999999"}, "interests", "не найден"),
        ({"Интересы": interest}, "interests", "несколько"),
        ({"Интересы": "1,2,3,4,5,6,7,8,9,10,11"}, "interests", "не больше 10"),
    ]
    rows = [line(venue, **over) for over, _, _ in cases]
    data = preview(client, org, make_csv(rows))
    assert data["rows_total"] == len(cases)
    by_row = {}
    for e in data["errors"]:
        by_row.setdefault(e["row"], []).append(e)
    for index, (over, field, part) in enumerate(cases):
        found = by_row.get(index + 2, [])
        if field is None:
            assert found == [], (over, found)
        else:
            assert [e["field"] for e in found] == [field], (over, found)
            assert part in found[0]["message"], (over, found[0]["message"])
    # несколько ошибок в одной строке — одна проблемная строка и несколько записей отчёта
    data = preview(client, org, make_csv([line(venue, title="", start="давно", **{"Возраст": "7"})]))
    assert data["rows_failed"] == 1 and data["errors_total"] == 3 and {e["field"] for e in data["errors"]} == {"title", "age_limit", "start_at"}


def test_ragged_and_blank_lines_are_tolerated(client, org, venue):
    content = ("Название;Начало;Площадка\r\n"
               "Короткая строка без площадки;%s\r\n"
               "\r\n"
               "Длинная строка;%s;%d;лишняя ячейка;ещё одна\r\n" % (when(), when(11), venue["id"])).encode()
    data = preview(client, org, content)
    assert data["rows_total"] == 2 and data["rows_ok"] == 1
    assert [e["field"] for e in data["errors"]] == ["venue_id"] and data["errors"][0]["row"] == 2
    assert data["sample"][0]["cells"] == ["Короткая строка без площадки", when(), None]


def test_report_cells_are_protected_from_spreadsheet_formulas(client, org, venue):
    job = run(client, org, make_csv([line(venue, **{"Возраст": "=1+1"}), line(venue, title="=A1")]))
    assert job["rows_ok"] == 0 and job["rows_failed"] == 2
    text = call(client, "GET", "/jobs/%d/report" % job["id"], org).content.decode("utf-8-sig")
    cells = [c for r in csv.reader(text.splitlines(), delimiter=";") for c in r]
    assert not any(c.startswith("=") for c in cells)
    assert any("=1+1" in c for c in cells)


# ---------------------------------------------------------------- ход выполнения, пакеты, откат и отмена

def test_batches_progress_and_visibility_before_commit(client, org, venue, monkeypatch):
    """ИМП-06, ИМП-09: запись пакетами, прогресс растёт и виден другим подключениям ещё до фиксации транзакции."""
    monkeypatch.setattr(importer, "BATCH_SIZE", 7)
    monkeypatch.setattr(importer, "PROGRESS_EVERY", 5)
    calls, seen_outside = [], []
    real = jobs.progress

    def spy(job_id, ok, failed, percent, total=None):
        cancel = real(job_id, ok, failed, percent, total)
        calls.append((ok, failed, percent, total))
        row = db(lambda c: c.exec_driver_sql("SELECT status::text, rows_ok, progress_percent FROM import_job WHERE id = %s", (job_id,)).fetchone())
        seen_outside.append((row, count_events(org)))
        return cancel

    monkeypatch.setattr(jobs, "progress", spy)
    rows = [line(venue) for _ in range(30)] + [line(venue, title="") for _ in range(4)]
    job = run(client, org, make_csv(rows))
    assert job["status"] == "done" and (job["rows_total"], job["rows_ok"], job["rows_failed"]) == (34, 30, 4)
    writes = [c for c in calls if c[3] == 34 and c[0] > 0]
    assert [c[0] for c in writes] == [7, 14, 21, 28, 30]                        # пакеты по 7 строк
    assert [c[2] for c in writes] == sorted(c[2] for c in writes) and all(c[2] <= 99 for c in calls)
    assert any(c[2] >= 30 for c in writes) and job["progress_percent"] == 100
    checks = [c for c in calls if c[0] == 0]                                     # при проверке записано 0: растёт только число проверенных
    assert [c[3] for c in checks] == [5, 10, 15, 20, 25, 30] and all(c[2] <= 30 for c in checks)
    # прогресс записи виден снаружи, а мероприятий в БД до фиксации ещё нет
    outside_writes = [s for s in seen_outside if s[0][1] > 0]
    assert outside_writes and all(s[0][0] == "running" and s[1] == 0 for s in outside_writes[:-0 or None])
    assert count_events(org) == 30


def test_import_over_one_thousand_rows_uses_real_batches(client, org, venue):
    rows = [line(venue, title="Серия концертов №%d" % i, start=when(10 + i % 300)) for i in range(2500)]
    job = run(client, org, make_csv(rows))
    assert job["status"] == "done" and job["rows_ok"] == 2500 and count_events(org) == 2500
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'event' AND action = 'insert' AND user_id = %s", org["id"]) == 2500


def test_unexpected_error_in_a_later_batch_rolls_back_every_batch(client, org, venue, monkeypatch):
    """ИМП-06: при непредвиденной ошибке откатываются все пакеты, задача получает статус rolled_back."""
    monkeypatch.setattr(importer, "BATCH_SIZE", 4)
    real, calls = importer.insert_batch, []

    def broken(conn, user_id, events):
        calls.append(len(events))
        if len(calls) == 3:
            raise RuntimeError("сбой на третьем пакете")
        return real(conn, user_id, events)

    monkeypatch.setattr(importer, "insert_batch", broken)
    job = run(client, org, make_csv([line(venue) for _ in range(14)]))
    assert calls == [4, 4, 4]
    assert job["status"] == "rolled_back" and job["rows_ok"] == 0 and job["rows_total"] == 14 and "Непредвиденная ошибка" in job["message"]
    assert count_events(org) == 0
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'event' AND user_id = %s", org["id"]) == 0


def test_database_constraint_failure_after_check_rolls_everything_back(client, org, venue, monkeypatch):
    """Площадку удалили между проверкой и записью: внешний ключ срабатывает в последнем пакете, предыдущие пакеты откатываются."""
    monkeypatch.setattr(importer, "BATCH_SIZE", 3)
    real = importer.Lookups.load.__func__

    def with_ghost(cls, conn, user_id):
        lookups = real(cls, conn, user_id)
        ghost = importer.Venue(987654321, "Призрак", "Москва", MOSCOW)
        lookups.venues[ghost.id] = ghost
        lookups.venues_by_name["призрак"] = [ghost]
        return lookups

    monkeypatch.setattr(importer.Lookups, "load", classmethod(with_ghost))
    rows = [line(venue) for _ in range(9)] + [line(venue, **{"Площадка": "Призрак"})]
    job = run(client, org, make_csv(rows))
    assert job["status"] == "rolled_back" and job["rows_ok"] == 0 and count_events(org) == 0


def test_cancel_running_import_rolls_back_and_leaves_no_events(client, org, venue, monkeypatch):
    monkeypatch.setattr(importer, "BATCH_SIZE", 5)
    reached, gate, calls = threading.Event(), threading.Event(), []
    real = importer.insert_batch

    def slow(conn, user_id, events):
        written = real(conn, user_id, events)
        calls.append(written)
        if len(calls) == 2:
            reached.set()
            assert gate.wait(30)
        return written

    monkeypatch.setattr(importer, "insert_batch", slow)
    queued = start(client, org, make_csv([line(venue) for _ in range(20)]))
    assert reached.wait(30)
    mid = call(client, "GET", "/jobs/%d" % queued["id"], org).json()
    assert mid["status"] == "running" and mid["can_cancel"] is True and mid["cancel_requested"] is False and mid["rows_ok"] == 5
    r = call(client, "POST", "/jobs/%d/cancel" % queued["id"], org)
    assert r.status_code == 200 and r.json()["cancel_requested"] is True and r.json()["status"] == "running"
    gate.set()
    job = wait(client, org, queued["id"])
    assert job["status"] == "rolled_back" and "Отменено" in job["message"] and job["rows_ok"] == 0 and job["can_cancel"] is False
    assert count_events(org) == 0 and len(calls) == 2
    assert call(client, "POST", "/jobs/%d/cancel" % queued["id"], org).status_code == 409


def test_cancel_during_validation(client, org, venue, monkeypatch):
    monkeypatch.setattr(importer, "PROGRESS_EVERY", 3)
    real = jobs.progress
    first = []

    def cancel_on_first(job_id, ok, failed, percent, total=None):
        if not first:
            first.append(job_id)
            db(lambda c: c.exec_driver_sql("""UPDATE import_job SET options = options || '{"cancel_requested": true}'::jsonb WHERE id = %s""", (job_id,)))
        return real(job_id, ok, failed, percent, total)

    monkeypatch.setattr(jobs, "progress", cancel_on_first)
    job = run(client, org, make_csv([line(venue) for _ in range(12)]))
    assert job["status"] == "rolled_back" and "Отменено" in job["message"] and count_events(org) == 0
    assert job["rows_total"] == 3 and job["rows_ok"] == 0


def test_cancel_queued_job_is_immediate(client, org, venue, monkeypatch):
    monkeypatch.setattr(runner, "submit", lambda fn, *a, **k: None)          # задача остаётся в очереди
    queued = start(client, org, make_csv([line(venue)]))
    state = call(client, "GET", "/jobs/%d" % queued["id"], org).json()
    assert state["status"] == "queued" and state["can_cancel"] is True and jobs.source_path(queued["id"], "csv").is_file()
    r = call(client, "POST", "/jobs/%d/cancel" % queued["id"], org)
    assert r.status_code == 200 and r.json()["status"] == "failed" and "до начала" in r.json()["message"]
    assert not jobs.job_dir(queued["id"]).exists()
    again = call(client, "POST", "/jobs/%d/cancel" % queued["id"], org)
    assert again.status_code == 409 and again.json()["code"] == "job_finished"
    importer.run_import_job(queued["id"])                                    # отменённую задачу рабочий поток не берёт
    assert call(client, "GET", "/jobs/%d" % queued["id"], org).json()["status"] == "failed" and count_events(org) == 0


def test_cancel_finished_job_is_a_conflict(client, org, venue):
    job = run(client, org, make_csv([line(venue)]))
    r = call(client, "POST", "/jobs/%d/cancel" % job["id"], org)
    assert r.status_code == 409 and r.json()["code"] == "job_finished"


def test_unreadable_file_discovered_during_the_job_fails_it_without_writing(client, org, venue):
    """Плохие байты — глубоко в файле: при запуске читается только начало, а ошибка кодировки находится при проверке в задаче."""
    rows = [line(venue, title="Вечер романсов номер %d" % i, **{"Описание": "Описание мероприятия номер %d, подробное" % i}) for i in range(300)]
    content = make_csv(rows) + b"\xff\xfe;;\r\n"
    job = run(client, org, content)
    assert job["status"] == "failed" and "кодировк" in job["message"] and count_events(org) == 0


def test_file_with_too_many_rows_fails_the_job(client, org, venue, monkeypatch):
    monkeypatch.setattr(tabular, "MAX_ROWS", 20)
    job = run(client, org, make_csv([line(venue) for _ in range(30)]))
    assert job["status"] == "failed" and "больше 20 строк" in job["message"] and count_events(org) == 0


def test_missing_source_file_fails_the_job(client, org):
    job_id = db(lambda c: jobs.create(c, org["id"], "import", "event", "gone.csv", "csv", None, {"mode": "valid_only"}))
    importer.run_import_job(job_id)
    job = call(client, "GET", "/jobs/%d" % job_id, org).json()
    assert job["status"] == "failed" and "не найден" in job["message"]


def test_two_imports_run_side_by_side(client, make_user, venue):
    people = [make_user("organizer") for _ in range(2)]
    ids = [start(client, p, make_csv([line(venue) for _ in range(40)]))["id"] for p in people]
    for person, job_id in zip(people, ids):
        job = wait(client, person, job_id)
        assert job["status"] == "done" and job["rows_ok"] == 40 and count_events(person) == 40


def test_active_jobs_per_user_are_limited(client, org, venue, monkeypatch):
    monkeypatch.setattr(runner, "submit", lambda fn, *a, **k: None)
    ids = [start(client, org, make_csv([line(venue)]))["id"] for _ in range(3)]
    r = upload(client, org, "/import/jobs", make_csv([line(venue)]))
    assert r.status_code == 409 and r.json()["code"] == "too_many_jobs"
    assert call(client, "POST", "/jobs/%d/cancel" % ids[0], org).status_code == 200
    start(client, org, make_csv([line(venue)]))


def test_recovery_after_restart(client, org, venue, monkeypatch):
    """Сервер перезапустили: «выполняется» — работа оборвана, импорт откачен, выгрузка ошибочна; «в очереди» — запускается заново."""
    monkeypatch.setattr(runner, "submit", lambda fn, *a, **k: None)
    queued = start(client, org, make_csv([line(venue), line(venue)]))

    def insert(job_type):
        return db(lambda c: c.exec_driver_sql("""INSERT INTO import_job (user_id, job_type, entity_type, file_format, status, started_at)
                                                 VALUES (%s, %s, 'event', 'csv', 'running', now()) RETURNING id""", (org["id"], job_type)).fetchone()[0])

    running_import, running_export = insert("import"), insert("export")
    resubmitted = []
    outcome = jobs.recover(lambda job_id, job_type: resubmitted.append((job_id, job_type)))
    assert outcome["stopped"] >= 2 and (queued["id"], "import") in resubmitted
    state = {i: call(client, "GET", "/jobs/%d" % i, org).json() for i in (running_import, running_export)}
    assert state[running_import]["status"] == "rolled_back" and "перезапущен" in state[running_import]["message"]
    assert state[running_export]["status"] == "failed"
    importer.run_import_job(queued["id"])                                    # повторный запуск доводит задачу до конца
    assert call(client, "GET", "/jobs/%d" % queued["id"], org).json()["status"] == "done" and count_events(org) == 2


# ---------------------------------------------------------------- список, состояние и доступ к чужим задачам

def test_jobs_belong_to_their_owner_and_admin_sees_all(client, make_user, venue, monkeypatch):
    owner, stranger, admin = make_user("organizer"), make_user("organizer"), make_user("admin")
    job = run(client, owner, make_csv([line(venue, title=""), line(venue)]))
    for method, path in (("GET", "/jobs/%d" % job["id"]), ("POST", "/jobs/%d/cancel" % job["id"]), ("GET", "/jobs/%d/report" % job["id"])):
        assert call(client, method, path, stranger).status_code == 404, path
    assert call(client, "GET", "/jobs/%d" % job["id"], admin).status_code == 200
    assert call(client, "GET", "/jobs/%d/report" % job["id"], admin).status_code == 200
    assert call(client, "GET", "/jobs", stranger).json()["total"] == 0
    assert [j["id"] for j in call(client, "GET", "/jobs", owner).json()["items"]] == [job["id"]]
    listed = call(client, "GET", "/jobs?user_id=%d" % owner["id"], admin).json()
    assert [j["id"] for j in listed["items"]] == [job["id"]] and listed["items"][0]["user_login"] == owner["login"]
    assert call(client, "GET", "/jobs?user_id=%d" % owner["id"], stranger).json()["total"] == 0       # чужой user_id не работает не-администратору
    monkeypatch.setattr(runner, "submit", lambda fn, *a, **k: None)
    queued = start(client, owner, make_csv([line(venue)]))
    r = call(client, "POST", "/jobs/%d/cancel" % queued["id"], admin)                 # администратор может отменить чужую задачу
    assert r.status_code == 200 and r.json()["status"] == "failed"
    assert call(client, "GET", "/jobs/999999999", owner).status_code == 404


def test_job_list_filters_sorting_and_validation(client, org, venue, monkeypatch):
    done = run(client, org, make_csv([line(venue)]))
    bad = run(client, org, make_csv([line(venue, title="")]))
    monkeypatch.setattr(runner, "submit", lambda fn, *a, **k: None)
    queued = start(client, org, make_csv([line(venue)]))

    def ids(query):
        r = call(client, "GET", "/jobs" + query, org)
        assert r.status_code == 200, r.text
        return [j["id"] for j in r.json()["items"]]

    assert ids("") == [queued["id"], bad["id"], done["id"]]                         # сначала новые
    assert ids("?sort=id") == [done["id"], bad["id"], queued["id"]]
    assert ids("?status=queued") == [queued["id"]] and ids("?status=done") == [bad["id"], done["id"]]
    assert ids("?job_type=export") == [] and len(ids("?job_type=import&entity_type=event")) == 3
    assert ids("?page_size=1&page=2") == [bad["id"]]
    assert call(client, "GET", "/jobs?status=bogus", org).status_code == 422
    assert call(client, "GET", "/jobs?job_type=bogus", org).status_code == 422
    assert call(client, "GET", "/jobs?sort=nonsense", org).status_code == 422
    assert call(client, "GET", "/jobs/%d/report" % queued["id"], org).status_code == 404                  # отчёта у задачи ещё нет


def test_job_without_errors_has_no_report(client, org, venue):
    job = run(client, org, make_csv([line(venue)]))
    assert job["has_report"] is False and job["errors_total"] == 0
    assert call(client, "GET", "/jobs/%d/report" % job["id"], org).status_code == 404


def test_job_start_requires_a_file(client, org):
    r = client.post(API + "/import/jobs", headers=org["h"], data={"options": "{}"})
    assert r.status_code == 422 and "file" in errors_of(r)


# ---------------------------------------------------------------- шаблон импорта

def test_template_supplies_format_encoding_delimiter_and_mapping(client, org, make_user, venue):
    mapping = {"Что": "title", "Когда": "start_at", "Где": "venue_id"}
    r = call(client, "POST", "/templates", org, json={"name": uniq("Из таблицы "), "template_type": "import", "entity_type": "event", "file_format": "csv",
                                                      "delimiter": ",", "encoding": "cp1251", "column_mapping": mapping})
    assert r.status_code == 201, r.text
    template = r.json()
    content = make_csv([["Концерт под открытым небом", when(), venue["id"]], ["Ночной марафон", when(12), venue["id"]]], ["Что", "Когда", "Где"], ",", "cp1251")
    data = preview(client, org, content, options={"template_id": template["id"]})
    assert data["auto_mapped"] is False and data["template_id"] == template["id"] and data["mapping"] == mapping
    assert data["delimiter"] == "," and data["encoding"] == "cp1251" and data["rows_ok"] == 2
    job = run(client, org, content, options={"template_id": template["id"]})
    assert job["status"] == "done" and job["rows_ok"] == 2 and job["template_id"] == template["id"] and job["template_name"] == template["name"]
    assert [j["id"] for j in call(client, "GET", "/jobs?template_id=%d" % template["id"], org).json()["items"]] == [job["id"]]
    # явные параметры запроса сильнее шаблона
    partial = make_csv([["Что-то интересное", when(13)]], ["Что", "Когда"], ",", "cp1251")
    assert preview(client, org, partial, options={"template_id": template["id"]})["missing_required"] == ["venue_id"]
    # чужой, отключённый и неподходящий шаблоны
    other = make_user("organizer")
    assert upload(client, other, "/import/preview", content, options={"template_id": template["id"]}).status_code == 404
    export = call(client, "POST", "/templates", org, json={"name": uniq("Выгрузка "), "template_type": "export", "entity_type": "event"}).json()
    assert "template_id" in errors_of(upload(client, org, "/import/preview", content, options={"template_id": export["id"]}))
    off = call(client, "POST", "/templates", org, json={"name": uniq("Отключён "), "template_type": "import", "entity_type": "event", "is_active": False}).json()
    assert "template_id" in errors_of(upload(client, org, "/import/preview", content, options={"template_id": off["id"]}))


# ---------------------------------------------------------------- журнал аудита

def test_audit_records_the_import_and_its_events(client, org, venue):
    job = run(client, org, make_csv([line(venue), line(venue), line(venue, title="")]))
    row = db(lambda c: c.exec_driver_sql("""SELECT severity, new_values FROM audit_log
                                              WHERE action = 'import' AND entity_type = 'import_job' AND entity_id = %s AND user_id = %s""",
                                         (job["id"], org["id"])).fetchall())
    assert len(row) == 1 and row[0][0] == "info"
    assert row[0][1]["status"] == "done" and row[0][1]["rows_ok"] == 2 and row[0][1]["rows_failed"] == 1 and row[0][1]["file_name"] == "events.csv"
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'event' AND action = 'insert' AND user_id = %s", org["id"]) == 2
    failed = run(client, org, make_csv([line(venue, title="")]), options={"mode": "all_or_nothing"})
    warn = scalar("SELECT severity FROM audit_log WHERE action = 'import' AND entity_id = %s", failed["id"])
    assert warn == "warning"


# ---------------------------------------------------------------- вспомогательные функции разбора (без БД)

def test_cell_and_number_helpers():
    assert importer.cell_text(None) is None and importer.cell_text("  ") is None and importer.cell_text(" a ") == "a"
    assert importer.cell_text(12.0) == "12" and importer.cell_text(12.5) == "12.5" and importer.cell_text(float("nan")) is None
    assert importer.cell_text(datetime(2031, 5, 6, 7, 8)) == "2031-05-06 07:08" and importer.cell_text(["Джаз", None, "Рок"]) == "Джаз, Рок"
    assert importer.cell_text("﻿A") == "A" and importer.cell_text(True) == "да"
    assert [importer.parse_int(v) for v in ("7", 7, 7.0, "7,0", " 1 000 ", "+5", "7.5", "abc", "", None, True)] == [7, 7, 7, 7, 1000, 5, None, None, None, None, None]
    assert importer.parse_int("9" * 20) is None
    assert importer.tokens_of("Джаз; Рок | 3, , ") == ["Джаз", "Рок", "3"] and importer.tokens_of(["Джаз", 2, None]) == ["Джаз", "2"] and importer.tokens_of(None) == []
    assert importer.norm_name("  ЁЖ   Йога ") == "еж йога" and importer.shorten("а" * 300, 10) == "а" * 9 + "…"


def test_datetime_helper():
    tz = ZoneInfo("Asia/Yekaterinburg")
    ok = {"2031-12-20 19:00": (2031, 12, 20, 19, 0), "2031-12-20T19:00": (2031, 12, 20, 19, 0), "20.12.2031 19:00": (2031, 12, 20, 19, 0),
          "5.1.2032 9:05": (2032, 1, 5, 9, 5), "20-12-2031 19:00:30": (2031, 12, 20, 19, 0), "20/12/2031, 19:00": (2031, 12, 20, 19, 0)}
    for text, expected in ok.items():
        moment, problem = importer.parse_datetime(text, tz)
        assert problem is None and moment.tzinfo is tz and (moment.year, moment.month, moment.day, moment.hour, moment.minute) == expected, text
    moment, _ = importer.parse_datetime("2031-12-20T19:00:00+03:00", tz)
    assert moment.utcoffset() == timedelta(hours=3)
    moment, _ = importer.parse_datetime(datetime(2031, 12, 20, 19, 0), tz)                     # ячейка XLSX без пояса — местное время
    assert moment.tzinfo is tz
    for text, message in (("2031-12-20", importer.TIME_REQUIRED), ("20.12.2031", importer.TIME_REQUIRED), ("20311220", importer.TIME_REQUIRED),
                          ("31.02.2031 10:00", importer.DATETIME_MESSAGE), ("в пятницу", importer.DATETIME_MESSAGE), ("19:00", importer.DATETIME_MESSAGE),
                          ("46375.79", importer.DATETIME_MESSAGE), ("", importer.DATETIME_MESSAGE)):
        assert importer.parse_datetime(text, tz) == (None, message), text
    assert importer.parse_datetime(datetime(2031, 12, 20).date(), tz) == (None, importer.TIME_REQUIRED)


def test_column_resolution_is_exact_then_loose():
    headers = ["Название", "Начало мероприятия", "Площадка"]
    columns, problems = importer.resolve_columns(headers, {"Название": "title", "начало  Мероприятия": "start_at", "Где": "venue_id"}, strict=False)
    assert columns == {"title": 0, "start_at": 1} and problems == []
    columns, problems = importer.resolve_columns(headers, {"Название": "title", "Где": "venue_id"}, strict=True)
    assert columns == {"title": 0} and problems == [{"field": "options.mapping.Где", "message": "В файле нет колонки «Где»"}]


def test_report_bytes_notes_truncation():
    entries = [{"row": 5, "column": "Название", "field": "title", "value": "=BAD()", "message": "Ошибка"}, {"row": None, "message": "Файл"}]
    text = jobs.report_bytes(entries, total=7).decode("utf-8-sig")
    rows = list(csv.reader(text.splitlines(), delimiter=";"))
    assert rows[0] == ["Строка", "Колонка", "Поле", "Значение", "Причина"] and rows[1][0] == "5" and not rows[1][3].startswith("=")
    assert rows[2][0] == "" and rows[3][4] == "Показаны первые 2 ошибок из 7"
