"""Загрузка данных из KudaGo (ВНЕ-07, ПТ-25, ПТ-26) на подменённом сервере: сеть не используется.

Подмена отвечает так же, как KudaGo: постраничные списки {"count", "next", "results"}, площадка внутри события (expand=place), даты в
секундах Unix. Тесты проверяют не только «загрузилось», но и то, ради чего сделан сервис: нет дубликатов при повторной загрузке,
ручные правки не затираются, одна плохая запись не роняет загрузку, сбой источника виден администратору.
"""
import json
import random
from datetime import datetime, timedelta, timezone

import pytest

from app.core.errors import ApiError
from app.integrations import http, kudago
from app.integrations.http import TransportError, TransportResponse
from app.jobs import runner
from app.services import external_sync as sync
from tests.conftest import call, db, scalar, uniq


# ---------------------------------------------------------------- подмена KudaGo

def _ok(data):
    return TransportResponse(200, json.dumps(data).encode("utf-8"), {})


class FakeKudago:
    """Транспорт без сети: отдаёт заготовленные площадки и мероприятия постранично, запоминает запросы."""

    def __init__(self):
        self.places, self.events, self.calls, self.failure = {}, {}, [], None
        self.categories = [{"id": 1, "slug": "concert", "name": "Концерты"}, {"id": 2, "slug": "theater", "name": "Театр"},
                           {"id": 99, "slug": "stand-up", "name": "Стендап"}]

    def __call__(self, url, params, headers, timeout):
        self.calls.append((url.split("/public-api/v1.4", 1)[1], dict(params)))
        if self.failure is not None:
            raise self.failure
        path = self.calls[-1][0]
        if path == "/event-categories/":
            return _ok(self.categories)
        items = (self.places if path == "/places/" else self.events).get(params["location"], [])
        size, page = int(params.get("page_size", 100)), int(params.get("page", 1))
        return _ok({"count": len(items), "next": "https://kudago.com/next" if page * size < len(items) else None, "previous": None,
                    "results": items[(page - 1) * size: page * size]})

    def paths(self, path):
        return [p for name, p in self.calls if name == path]


def ext_id():
    return str(random.randint(10 ** 8, 10 ** 9 - 1))


def ts(days=0, hours=0):
    return int((datetime.now(timezone.utc) + timedelta(days=days, hours=hours)).timestamp())


def place(name=None, address=None, pid=None, lat=55.75, lon=37.62):
    return {"id": int(pid or ext_id()), "title": name or uniq("клуб "), "address": address or uniq("ул. Тестовая, "),
            "coords": {"lat": lat, "lon": lon}, "phone": "+7 495 000-00-00", "site_url": "https://example.test/place"}


def event(venue, title=None, eid=None, days=5, categories=("concert",), age="16+", **extra):
    raw = {"id": int(eid or ext_id()), "title": title or uniq("концерт "), "description": "<p>Описание&nbsp;события</p>",
           "dates": [{"start": ts(days), "end": ts(days, 2)}], "place": venue, "location": "msk", "categories": list(categories),
           "age_restriction": age, "images": [{"image": "https://media.example.test/x.jpg"}], "site_url": "https://kudago.com/msk/event/1/"}
    raw.update(extra)
    return raw


@pytest.fixture()
def world(client):
    """Сеть подменена, частота запросов не ограничена, история запусков чистая; после теста всё возвращается."""
    fake = FakeKudago()
    saved = db(lambda c: c.exec_driver_sql(
        "SELECT rate_limit_per_sec, is_enabled, auto_sync_enabled, last_sync_at, last_status, retry_count FROM api_source WHERE code = 'kudago'").fetchone())
    db(lambda c: c.exec_driver_sql("UPDATE api_source SET rate_limit_per_sec = 500, retry_count = 1, is_enabled = true WHERE code = 'kudago'"))
    db(lambda c: c.exec_driver_sql("DELETE FROM api_cache WHERE api_source_id = 1"))        # чистый кеш: ответы прошлых запусков не мешают
    http.reset()
    sync.reset()
    slept = []
    http.configure(transport=fake, sleep=slept.append)
    fake.slept = slept
    page_size = kudago.PAGE_SIZE
    yield fake
    kudago.PAGE_SIZE = page_size
    db(lambda c: c.exec_driver_sql("""UPDATE api_source SET rate_limit_per_sec = %s, is_enabled = %s, auto_sync_enabled = %s,
                                      last_sync_at = %s, last_status = %s, retry_count = %s WHERE code = 'kudago'""", tuple(saved)))
    http.reset()
    sync.reset()


def load(mode="full", cities=("msk",), user_id=None, **kw):
    run = sync.start("kudago", mode=mode, cities=list(cities), user_id=user_id, background=False, **kw)
    sync.execute(run.id)
    return sync.get(run.id)


def venue_row(external):
    return db(lambda c: c.exec_driver_sql("""
        SELECT id, city_id, name, address, latitude, longitude, phone, website_url, deleted_at, api_source_id FROM venue
         WHERE api_source_id = 1 AND external_id = %s""", (str(external),)).fetchone())


def event_row(external):
    return db(lambda c: c.exec_driver_sql("""
        SELECT id, title, description, status::text, organizer_id, venue_id, category_id, age_limit, image_url, source_url, start_at, end_at,
               deleted_at FROM event WHERE api_source_id = 1 AND external_id = %s""", (str(external),)).fetchone())


def count(table, external):
    return scalar("SELECT count(*) FROM %s WHERE api_source_id = 1 AND external_id = %%s" % table, str(external))


# ---------------------------------------------------------------- ПТ-25: загрузка и следы в кеше и журнале

def test_pt25_load_creates_venues_and_events_and_leaves_traces(world, make_user):
    admin = make_user("admin")
    club, hall = place(), place()
    first, second = event(club, categories=("theater",), age="6+"), event(hall, age="")
    world.places["msk"], world.events["msk"] = [club, hall], [first, second]
    before_audit = scalar("SELECT count(*) FROM audit_log WHERE action = 'sync'")

    run = load(user_id=admin["id"])

    assert run.status == "done" and not run.errors
    pub = run.public()
    assert pub["venues"] == {"created": 2, "updated": 0, "unchanged": 0} and pub["events"]["created"] == 2
    v = venue_row(club["id"])
    assert (v[1], v[2], float(v[4]), float(v[5]), v[6]) == (1, club["title"][:1].upper() + club["title"][1:], 55.75, 37.62, "+7 495 000-00-00")
    e = event_row(first["id"])
    assert e[1] == first["title"][:1].upper() + first["title"][1:] and e[2] == "Описание события"
    assert (e[3], e[4], e[5], e[6], e[7]) == ("published", None, v[0], 2, 6)          # от имени источника, категория «Театр», возраст 6+
    assert e[8] == "https://media.example.test/x.jpg" and e[9].startswith("https://kudago.com/")
    assert event_row(second["id"])[7] == 0                                            # пустое ограничение — 0+
    assert abs((e[10] - datetime.fromtimestamp(first["dates"][0]["start"], timezone.utc)).total_seconds()) < 1

    # следы ПТ-25: журнал запросов, кеш с TTL, итог в api_source и в аудите
    paths = {p for p, _ in world.calls}
    assert {"/places/", "/events/", "/event-categories/"} <= paths
    assert world.paths("/events/")[0]["expand"] == "place" and world.paths("/events/")[0]["location"] == "msk"
    logged = scalar("SELECT count(*) FROM api_request_log WHERE api_source_id = 1 AND request_url LIKE '%%/events/%%' AND created_at > now() - interval '1 minute'")
    assert logged >= 1
    ttl_ok = scalar("SELECT count(*) FROM api_cache WHERE api_source_id = 1 AND request_url LIKE '%%/places/%%' AND expires_at > fetched_at")
    assert ttl_ok >= 1
    last = db(lambda c: c.exec_driver_sql("SELECT last_sync_at, last_status FROM api_source WHERE code = 'kudago'").fetchone())
    assert last[1] == "ok" and last[0] > datetime.now(timezone.utc) - timedelta(minutes=1)
    assert scalar("SELECT count(*) FROM audit_log WHERE action = 'sync'") == before_audit + 1


def test_loaded_events_are_visible_in_the_public_catalog(world, client, make_user):
    user = make_user()
    club = place()
    one = event(club, title=uniq("уникальный фестиваль "))
    world.places["msk"], world.events["msk"] = [club], [one]
    load()
    r = call(client, "GET", "/events", user, params={"q": one["title"].split()[-1], "city_id": 1})
    assert r.status_code == 200 and one["title"][:1].upper() + one["title"][1:] in [i["title"] for i in r.json()["items"]]


# ---------------------------------------------------------------- повторная загрузка: без дубликатов, с обновлением

def test_repeat_load_does_not_duplicate_and_updates_changes(world):
    club = place()
    ev = event(club)
    world.places["msk"], world.events["msk"] = [club], [ev]
    load()
    again = load().public()
    assert again["venues"] == {"created": 0, "updated": 0, "unchanged": 1} and again["events"]["created"] == 0 and again["events"]["unchanged"] == 1
    assert count("venue", club["id"]) == 1 and count("event", ev["id"]) == 1

    ev["title"], ev["dates"] = "концерт перенесён", [{"start": ts(9), "end": ts(9, 3)}]
    club["address"] = "новый адрес, 1"
    changed = load().public()
    assert changed["events"]["updated"] == 1 and changed["venues"]["updated"] == 1
    assert count("venue", club["id"]) == 1 and count("event", ev["id"]) == 1
    e = event_row(ev["id"])
    assert e[1] == "Концерт перенесён" and abs((e[10] - datetime.fromtimestamp(ev["dates"][0]["start"], timezone.utc)).total_seconds()) < 1
    assert venue_row(club["id"])[3] == "новый адрес, 1"


def test_manual_changes_survive_reload(world):
    club = place()
    cancelled, trashed = event(club), event(club)
    world.places["msk"], world.events["msk"] = [club], [cancelled, trashed]
    load()
    db(lambda c: c.exec_driver_sql("UPDATE event SET status = 'cancelled' WHERE api_source_id = 1 AND external_id = %s", (str(cancelled["id"]),)))
    db(lambda c: c.exec_driver_sql("UPDATE event SET deleted_at = now() WHERE api_source_id = 1 AND external_id = %s", (str(trashed["id"]),)))
    cancelled["title"], trashed["title"] = "новое название отменённого", "новое название удалённого"
    run = load()
    assert event_row(cancelled["id"])[3] == "cancelled" and event_row(cancelled["id"])[1] == "Новое название отменённого"    # статус не тронут
    gone = event_row(trashed["id"])
    assert gone[12] is not None and gone[1] != "Новое название удалённого"                                                  # в корзине — не обновляется
    assert run.skipped["мероприятие в корзине"] == 1 and count("event", trashed["id"]) == 1                                  # и не создаётся заново


def test_venue_in_trash_is_not_resurrected_and_its_events_are_skipped(world):
    club = place()
    ev = event(club)
    world.places["msk"], world.events["msk"] = [club], [ev]
    load()
    db(lambda c: c.exec_driver_sql("UPDATE venue SET deleted_at = now() WHERE api_source_id = 1 AND external_id = %s", (str(club["id"]),)))
    ev["title"] = "после удаления площадки"
    run = load()
    assert venue_row(club["id"])[8] is not None and run.skipped["площадка: площадка в корзине"] == 1
    assert event_row(ev["id"])[1] != "После удаления площадки"                    # событие не перепривязано к удалённой площадке


def test_existing_venue_with_same_name_and_address_is_reused(world, make_user):
    mine = db(lambda c: c.exec_driver_sql("""
        INSERT INTO venue (city_id, name, address) VALUES (1, %s, %s) RETURNING id""", (uniq("Мой клуб "), uniq("ул. Ручная, "))).fetchone()[0])
    name, address = db(lambda c: c.exec_driver_sql("SELECT name, address FROM venue WHERE id = %s", (mine,)).fetchone())
    twin = place(name=name.lower(), address=address.upper())                   # те же название и адрес, иной регистр
    ev = event(twin)
    world.places["msk"], world.events["msk"] = [twin], [ev]
    run = load()
    assert run.status == "done" and count("venue", twin["id"]) == 0            # новую площадку не создавали
    assert event_row(ev["id"])[5] == mine                                      # событие привязано к существующей
    assert db(lambda c: c.exec_driver_sql("SELECT name, api_source_id FROM venue WHERE id = %s", (mine,)).fetchone()) == (name, None)   # её не меняли


# ---------------------------------------------------------------- плохие записи и сбои

def test_bad_records_are_skipped_with_reasons_and_good_ones_loaded(world):
    club = place()
    good = event(club)
    world.places["msk"] = [club, {"id": 5, "title": "", "address": "x"}, {"title": "без номера"}, "мусор"]
    world.events["msk"] = [
        good,
        event(club, title=" "),                                            # нет названия
        event(club, dates=[]),                                             # нет дат
        event(club, dates=[{"start": -62135433000, "end": -62135433000}]),  # «даты нет» — отрицательные числа
        event(club, dates=[{"start": ts(-9), "end": ts(-8)}]),             # уже прошло
        event(None),                                                       # нет площадки
        {"id": ext_id()},                                                  # пустая запись
        "не объект",
    ]
    run = load()
    assert run.status == "done"
    skipped = dict(run.skipped)
    assert skipped["у события нет названия"] == 2 and skipped["нет дат"] == 2 and skipped["событие уже закончилось"] == 1
    assert skipped["нет площадки"] == 1 and skipped["запись не является объектом"] == 1
    assert skipped["площадка: у площадки нет названия"] == 1 and skipped["площадка: у площадки нет номера"] == 1
    assert skipped["площадка: нет данных площадки"] == 1
    assert run.public()["events"]["created"] == 1 and event_row(good["id"]) is not None


def test_database_error_on_one_record_rolls_back_only_that_record(world):
    a, b = place(name=uniq("площадка А "), address="адрес А"), place(name=uniq("площадка Б "), address="адрес Б")
    ev_a, ev_b = event(a), event(b)
    world.places["msk"], world.events["msk"] = [a, b], [ev_a, ev_b]
    load()
    a["title"], a["address"] = b["title"], b["address"]                         # переименование в уже занятое название и адрес
    ev_b["title"] = "изменено после сбоя"
    run = load()
    assert run.status == "done" and run.skipped["не записано: ошибка БД"] >= 1 and run.errors
    assert venue_row(a["id"])[2] != b["title"][:1].upper() + b["title"][1:]     # конфликтная запись откатилась…
    assert event_row(ev_b["id"])[1] == "Изменено после сбоя"                    # …а остальные записались


def test_unknown_categories_fall_back_to_other_and_are_reported(world):
    club = place()
    ev = event(club, categories=("stand-up",))
    world.places["msk"], world.events["msk"] = [club], [ev]
    run = load()
    assert event_row(ev["id"])[6] == scalar("SELECT id FROM category WHERE slug = 'other'")
    assert "stand-up" in run.public()["unknown_categories"]


def test_pagination_follows_next_and_respects_page_limit(world):
    kudago.PAGE_SIZE = 2
    club = place()
    events = [event(club) for _ in range(5)]
    world.places["msk"], world.events["msk"] = [club], events
    limited = load(max_pages=2)
    assert limited.public()["events"]["created"] == 4 and len(world.paths("/events/")) == 2
    full = load(max_pages=5)
    assert full.public()["events"]["created"] == 1 and full.public()["events"]["unchanged"] == 4
    assert all(count("event", e["id"]) == 1 for e in events)


def test_source_failure_gives_failed_run_and_error_status(world):
    world.failure = TransportError("нет соединения")
    run = load()
    assert run.status == "failed" and run.errors and "категории" in " ".join(run.errors)
    assert scalar("SELECT last_status FROM api_source WHERE code = 'kudago'") == "error"
    assert scalar("SELECT count(*) FROM audit_log WHERE action = 'sync' AND severity = 'warning' AND entity_id = 1") >= 1
    assert world.slept                                                                    # перед отказом были повторы с паузой


def test_sync_fails_without_applying_stale_cache_when_source_is_down(world, monkeypatch):
    fixed = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(kudago, "floor_hour", lambda moment: fixed)                       # адрес запроса не зависит от времени теста
    club = place()
    ev = event(club)
    world.places["msk"], world.events["msk"] = [club], [ev]
    load(mode="incremental")
    db(lambda c: c.exec_driver_sql("UPDATE api_cache SET fetched_at = now() - interval '2 hours', expires_at = now() - interval '1 hour' WHERE api_source_id = 1"))   # кеш устарел
    world.failure = TransportError("источник недоступен")
    run = load(mode="incremental")
    assert run.status == "failed" and run.errors
    assert run.public()["events"]["unchanged"] == 0
    assert scalar("SELECT last_status FROM api_source WHERE code = 'kudago'") == "error"


def test_incremental_mode_uses_cache_and_full_mode_ignores_it(world, monkeypatch):
    monkeypatch.setattr(kudago, "floor_hour", lambda moment: datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc))
    club = place()
    world.places["msk"], world.events["msk"] = [club], [event(club)]
    load(mode="full")
    sent = len(world.calls)
    cached = load(mode="incremental")
    assert len(world.calls) == sent and cached.public()["pages_from_cache"] >= 2           # свежий кеш — в сеть не ходили
    load(mode="full")
    assert len(world.calls) > sent                                                         # полная загрузка запрашивает заново


# ---------------------------------------------------------------- запрос на запуск

def test_start_validates_the_request(world):
    def problem(**kw):
        with pytest.raises(ApiError) as caught:
            sync.start("kudago", background=False, **kw)
        return caught.value

    assert problem(mode="сразу").status == 422
    assert problem(days=0).status == 422 and problem(days=181).status == 422
    assert problem(max_pages=0).status == 422 and problem(max_pages=21).status == 422
    err = problem(cities=["msk", "atlantis"])
    assert err.status == 422 and "atlantis" in str(err.errors)
    with pytest.raises(ApiError) as caught:
        sync.start("ticketmaster", background=False)
    assert caught.value.status == 422 and "kudago" in str(caught.value.errors)

    db(lambda c: c.exec_driver_sql("UPDATE api_source SET is_enabled = false WHERE code = 'kudago'"))
    assert problem().code == "source_disabled" and problem().status == 409
    db(lambda c: c.exec_driver_sql("UPDATE api_source SET is_enabled = true WHERE code = 'kudago'"))


def test_only_one_run_per_source_at_a_time(world, monkeypatch):
    monkeypatch.setattr(runner, "submit", lambda fn, *a, **k: None)                       # первый запуск «зависает» в очереди
    first = sync.start("kudago", cities=["msk"])
    assert first.status == "running" and sync.running("kudago").id == first.id
    with pytest.raises(ApiError) as caught:
        sync.start("kudago", cities=["msk"], background=False)
    assert caught.value.status == 409 and caught.value.code == "sync_running"
    sync.execute(first.id)                                                                  # закончился — можно запускать снова
    assert sync.running("kudago") is None and sync.start("kudago", cities=["msk"], background=False).status == "running"


def test_history_keeps_the_latest_runs_only(world):
    for _ in range(sync.HISTORY + 3):
        load(cities=["msk"], max_pages=1)
    items = sync.runs()
    assert len(items) == sync.HISTORY and items[0].id > items[-1].id


# ---------------------------------------------------------------- автозагрузка

def test_auto_tick_starts_only_due_sources(world, monkeypatch):
    started = []
    monkeypatch.setattr(runner, "submit", lambda fn, *a, **k: started.append(a))
    db(lambda c: c.exec_driver_sql("UPDATE api_source SET auto_sync_enabled = false WHERE code = 'kudago'"))
    assert sync.auto_tick() == []                                                           # автозагрузка выключена
    db(lambda c: c.exec_driver_sql("UPDATE api_source SET auto_sync_enabled = true, last_sync_at = now() - interval '10 minutes', sync_interval_min = 360 WHERE code = 'kudago'"))
    assert sync.auto_tick() == []                                                           # интервал ещё не прошёл
    db(lambda c: c.exec_driver_sql("UPDATE api_source SET last_sync_at = now() - interval '7 hours' WHERE code = 'kudago'"))
    ids = sync.auto_tick()
    assert len(ids) == 1 and sync.get(ids[0]).automatic is True and sync.get(ids[0]).requested_by is None
    assert sync.auto_tick() == [] and len(started) == 1                                     # уже выполняется — второй запуск не создаётся
    db(lambda c: c.exec_driver_sql("UPDATE api_source SET is_enabled = false WHERE code = 'kudago'"))
    sync.get(ids[0]).status = "done"
    assert sync.auto_tick() == []                                                           # отключённый источник не загружается


# ---------------------------------------------------------------- приведение значений адаптером

def test_adapter_value_conversions():
    now = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
    assert [kudago.age_limit(v) for v in ("0+", "3+", "6+", "7+", "12+", "14+", "16+", "18+", "21+", "", None, 16, 7.5, True)] == \
        [0, 6, 6, 12, 12, 16, 16, 18, 18, 0, 0, 16, 12, 0]
    assert kudago.timestamp(-62135433000) is None and kudago.timestamp(0) is None and kudago.timestamp("1") is None and kudago.timestamp(True) is None
    assert kudago.timestamp(10 ** 12) is None and kudago.timestamp(1_700_000_000) == datetime.fromtimestamp(1_700_000_000, timezone.utc)
    assert kudago.coordinates({"lat": "55.7", "lon": 37.6}) == (55.7, 37.6) and kudago.coordinates({"lat": 91, "lon": 0}) == (None, None)
    assert kudago.coordinates({"lat": 0, "lon": 0}) == (None, None) and kudago.coordinates(None) == (None, None)
    assert kudago.http_url("https://a.b/c") and kudago.http_url("javascript:alert(1)") is None and kudago.http_url("https://a.b/" + "x" * 600) is None
    assert kudago.clean_text("<p>Один&nbsp;два</p>\n\n\n\nтри  ") == "Один два\n\nтри"
    assert kudago.clean_text("<b>Жирный</b> &amp; <i>курсив</i>") == "Жирный & курсив" and kudago.clean_text("   ") is None and kudago.clean_text(5) is None
    assert kudago.title_case("концерт") == "Концерт" and kudago.title_case("") == ""
    assert kudago.external_id(7) == "7" and kudago.external_id(True) is None and kudago.external_id([1]) is None and kudago.external_id("x" * 80) == "x" * 64

    start, end = int(datetime(2026, 12, 1, 18, tzinfo=timezone.utc).timestamp()), int(datetime(2026, 12, 1, 20, tzinfo=timezone.utc).timestamp())
    begin, finish, why = kudago.pick_dates([{"start": start, "end": None}], now)                 # нет конца — три часа
    assert why is None and finish - begin == timedelta(hours=kudago.DEFAULT_EVENT_HOURS)
    begin, finish, why = kudago.pick_dates([{"start": -1, "end": end}], now)                     # нет начала — с начала суток
    assert begin == datetime(2026, 11, 23, tzinfo=timezone.utc) and finish == datetime.fromtimestamp(end, timezone.utc)
    begin, _, _ = kudago.pick_dates([{"start": start + 86400, "end": end + 86400}, {"start": start, "end": end}], now)
    assert begin == datetime.fromtimestamp(start, timezone.utc)                                  # из нескольких дат — ближайшая
    assert kudago.pick_dates("x", now)[2] == "нет дат" and kudago.pick_dates([{"start": 1, "end": 2}], now)[2] == "событие уже закончилось"


def test_external_source_can_publish_short_title_and_missing_description(world):
    club = place()
    ev = event(club, title='Да', description='')
    world.places['msk'], world.events['msk'] = [club], [ev]
    run = load()
    assert run.status == 'done' and not run.errors
    row = event_row(ev['id'])
    assert row[1] == 'Да' and row[2] is None and row[3] == 'published' and row[4] is None


def test_external_title_raw_limit_is_checked_without_truncation(world):
    club = place()
    valid = event(club, title='я' * 120 + ' ' * 80)
    too_long = event(club, title='я' * 120 + ' ' * 81)
    expands = event(club, title='ß' + 'a' * 199)
    world.places['msk'], world.events['msk'] = [club], [valid, too_long, expands]
    run = load()
    assert run.status == 'done' and not run.errors
    assert event_row(valid['id'])[1] == 'Я' + 'я' * 119
    assert event_row(too_long['id']) is None and event_row(expands['id']) is None
    assert run.skipped['название события длиннее 200 символов'] == 2
