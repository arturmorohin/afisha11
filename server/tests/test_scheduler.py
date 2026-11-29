"""Планировщик: выгрузка по расписанию шаблона (ПТ-24), служебный проход (АДМ-10, ПТ-28) и восстановление задач после перезапуска.

Время расписания в тестах не ждётся: проходам передаётся «сейчас» (параметр now), а слоты расписания вычисляются от момента создания
шаблона, поэтому проверки детерминированы и не зависят от того, в какую секунду запущены.
"""
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core import cron
from app.core.context import get_settings
from app.jobs import recovery, runner
from app.services import autoexport, exporter, jobs, maintenance, templates
from tests.conftest import call, db, make_order, scalar, uniq
from tests.helpers import errors_of, setting
from tests.test_export import csv_rows, make_template, wait

EVERY_5 = "*/5 * * * *"


# ---------------------------------------------------------------- помощники

def reference(template_id: int) -> datetime:
    return scalar("SELECT greatest(created_at, updated_at) FROM data_template WHERE id = %s", template_id)


def first_slot(template_id: int, expression: str = EVERY_5) -> datetime:
    """Ближайший момент расписания после создания шаблона."""
    return cron.next_run(expression, after=reference(template_id))


def start(template_id: int, now: datetime):
    """Один «проход» по шаблону без запуска рабочего потока: номер созданной задачи или None."""
    return db(lambda c: autoexport.start_one(c, template_id, now))


def scheduled_jobs(template_id: int):
    return db(lambda c: c.exec_driver_sql("""
        SELECT id, status::text, options->>'scheduled_for', options->'result'->>'message' FROM import_job
         WHERE template_id = %s AND job_type = 'export' ORDER BY id""", (template_id,)).fetchall())


def to_utc(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc)


# ---------------------------------------------------------------- расписание: слот и «лавина» после простоя

def test_last_fire_picks_last_slot_in_window_only():
    trigger = cron.parse(EVERY_5)
    t = lambda h, m, s=0: datetime(2026, 12, 1, h, m, s, tzinfo=timezone.utc)                        # noqa: E731
    assert to_utc(cron.last_fire(trigger, t(10, 0), t(10, 12))) == t(10, 10)                          # пропущено два слота — берётся последний
    assert cron.last_fire(trigger, t(10, 10), t(10, 12)) is None                                      # слот 10:10 уже отработан, следующий 10:15
    assert to_utc(cron.last_fire(trigger, t(10, 9, 59), t(10, 10))) == t(10, 10)                      # граница включается
    assert to_utc(cron.last_fire(trigger, t(10, 10) - timedelta(microseconds=1), t(10, 10))) == t(10, 10)
    assert cron.last_fire(trigger, t(10, 10), t(10, 10)) is None                                     # левая граница открыта
    weekly = cron.parse("0 3 * * 1")                                                                  # по понедельникам, 03:00 по Москве
    slot = cron.last_fire(weekly, t(0, 0) - timedelta(days=20), t(0, 0))
    assert slot.weekday() == 0 and slot.hour == 3 and slot.tzinfo is not None
    assert cron.last_fire(trigger, t(0, 0) - timedelta(days=400), t(10, 12)) is not None              # давний простой не зацикливает поиск


# ---------------------------------------------------------------- ПТ-24: шаблон с расписанием → задача → файл

def test_pt24_scheduler_creates_job_and_file_follows_template(client, shop):
    org = shop["org"]
    tpl = make_template(client, org, name=uniq("Каждые 5 минут "), file_format="csv", encoding="cp1251", delimiter="|",
                        column_mapping={"Название": "title", "Выручка": "revenue"}, schedule_cron=EVERY_5)
    slot = first_slot(tpl["id"])
    autoexport.run_due(slot - timedelta(seconds=2))                                                   # время ещё не подошло
    assert scheduled_jobs(tpl["id"]) == []

    started = autoexport.run_due(slot + timedelta(seconds=2))                                         # подошло: планировщик создаёт задачу
    [(job_id, _, scheduled_for, _)] = scheduled_jobs(tpl["id"])
    assert job_id in started and to_utc(slot) == datetime.fromisoformat(scheduled_for)

    job = wait(client, org, job_id)                                                                   # задачу взял рабочий поток
    assert job["status"] == "done" and job["options"]["scheduled"] is True and job["template_id"] == tpl["id"]
    assert job["options"]["scheduled_for"] == scheduled_for and job["has_file"] is True
    assert job["id"] in [i["id"] for i in call(client, "GET", "/jobs", org, params={"job_type": "export"}).json()["items"]]   # файл виден в списке задач
    r = call(client, "GET", "/jobs/%d/file" % job_id, org)
    assert r.headers["content-type"] == "text/csv; charset=windows-1251"
    rows = csv_rows(r, "|", "cp1251")                                                                 # кодировка и разделитель — из шаблона
    assert rows[0] == ["Название", "Выручка"] and len(rows) == 4

    autoexport.run_due(slot + timedelta(seconds=30))                                                  # повторный проход в ту же минуту
    assert len(scheduled_jobs(tpl["id"])) == 1                                                        # дубля нет


def test_one_job_per_slot_and_next_slot_runs_again(client, shop):
    org = shop["org"]
    tpl = make_template(client, org, schedule_cron=EVERY_5)
    slot = first_slot(tpl["id"])
    now = slot + timedelta(seconds=3)
    first = start(tpl["id"], now)
    assert first and start(tpl["id"], now) is None                                                    # тот же слот: повтор ничего не создаёт
    exporter.run_export_job(first)
    assert start(tpl["id"], now) is None and start(tpl["id"], slot + timedelta(minutes=4)) is None     # слот отработан, следующий ещё не наступил
    second = start(tpl["id"], slot + timedelta(minutes=5, seconds=3))
    assert second and second != first
    assert [r[2] for r in scheduled_jobs(tpl["id"])] == [to_utc(slot).isoformat(), to_utc(slot + timedelta(minutes=5)).isoformat()]


def test_new_slot_waits_while_previous_run_is_not_finished(client, shop):
    org = shop["org"]
    tpl = make_template(client, org, schedule_cron=EVERY_5)
    slot = first_slot(tpl["id"])
    first = start(tpl["id"], slot + timedelta(seconds=1))                                             # задача в очереди (её никто не берёт)
    later = slot + timedelta(minutes=10, seconds=1)
    assert start(tpl["id"], later) is None                                                            # предыдущая не закончена — очередь не копится
    exporter.run_export_job(first)
    caught_up = start(tpl["id"], later)                                                               # закончилась — запускается последний слот
    assert caught_up and scheduled_jobs(tpl["id"])[-1][2] == to_utc(slot + timedelta(minutes=10)).isoformat()


def test_downtime_gives_one_run_not_an_avalanche(client, shop):
    org = shop["org"]
    tpl = make_template(client, org, schedule_cron=EVERY_5)
    after_day = reference(tpl["id"]) + timedelta(days=1)                                              # сервер простоял сутки: 288 пропущенных слотов
    job_id = start(tpl["id"], after_day)
    assert job_id
    exporter.run_export_job(job_id)
    assert start(tpl["id"], after_day) is None and len(scheduled_jobs(tpl["id"])) == 1
    slot = datetime.fromisoformat(scheduled_jobs(tpl["id"])[0][2])
    assert after_day - timedelta(minutes=5) < slot <= to_utc(after_day)                               # слот — последний перед «сейчас»


def test_schedule_starts_from_saving_and_does_not_catch_up_the_past(client, shop):
    org = shop["org"]
    tpl = make_template(client, org, schedule_cron=EVERY_5, is_active=False)
    db(lambda c: c.exec_driver_sql("UPDATE data_template SET created_at = now() - interval '3 days' WHERE id = %s", (tpl["id"],)))
    assert start(tpl["id"], datetime.now(timezone.utc) + timedelta(days=1)) is None                   # отключённый шаблон не запускается
    r = call(client, "GET", "/templates/%d" % tpl["id"], org)
    full = {k: r.json()[k] for k in ("name", "template_type", "entity_type", "file_format", "encoding", "delimiter", "column_mapping", "schedule_cron")}
    assert call(client, "PUT", "/templates/%d" % tpl["id"], org, json=dict(full, is_active=True)).status_code == 200
    enabled = reference(tpl["id"])
    assert enabled > datetime.now(timezone.utc) - timedelta(minutes=1)                                # сохранение сдвинуло точку отсчёта
    slot = cron.next_run(EVERY_5, after=enabled)
    assert start(tpl["id"], slot - timedelta(seconds=1)) is None                                      # трое суток пропущенных слотов не «догоняются»
    assert start(tpl["id"], slot + timedelta(seconds=1)) and datetime.fromisoformat(scheduled_jobs(tpl["id"])[0][2]) == to_utc(slot)


def test_templates_that_must_not_run(client, shop, make_user):
    org, admin = shop["org"], shop["admin"]
    later = datetime.now(timezone.utc) + timedelta(days=1)
    # отключённая учётная запись владельца
    tpl = make_template(client, org, schedule_cron=EVERY_5)
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET is_active = false WHERE id = %s", (org["id"],)))
    assert start(tpl["id"], later) is None and scheduled_jobs(tpl["id"]) == []
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET is_active = true WHERE id = %s", (org["id"],)))
    # шаблон без расписания и несуществующий номер
    plain = make_template(client, org)
    assert start(plain["id"], later) is None and start(2_000_000_000, later) is None
    # у общего шаблона расписания быть не может: выгрузка идёт от имени владельца
    r = call(client, "POST", "/templates", admin, json={"name": uniq("Общий "), "template_type": "export", "entity_type": "event", "file_format": "csv",
                                                      "shared": True, "column_mapping": {"Название": "title"}, "schedule_cron": EVERY_5})
    assert "владельца" in errors_of(r)["schedule_cron"]
    shared = call(client, "POST", "/templates", admin, json={"name": uniq("Общий "), "template_type": "export", "entity_type": "event", "file_format": "csv",
                                                           "shared": True, "column_mapping": {"Название": "title"}})
    assert shared.status_code == 201
    assert shared.json()["id"] not in [t["id"] for t in db(lambda c: templates.due_exports(c))]


def test_run_that_cannot_be_prepared_shows_up_as_failed_job(client, make_user):
    boss = make_user("admin")
    tpl = make_template(client, boss, entity_type="audit_log", column_mapping={"Действие": "action"}, schedule_cron=EVERY_5)
    db(lambda c: c.exec_driver_sql("UPDATE user_account SET role_id = (SELECT id FROM user_role WHERE code = 'organizer') WHERE id = %s", (boss["id"],)))
    now = reference(tpl["id"]) + timedelta(hours=1)
    assert start(tpl["id"], now) is None                                                              # поставить в очередь нечего…
    [(job_id, status, _, message)] = scheduled_jobs(tpl["id"])                                        # …но в списке задач есть запись с причиной
    assert status == "failed" and "только администратору" in message and message.startswith("Запуск по расписанию не выполнен")
    assert start(tpl["id"], now) is None and len(scheduled_jobs(tpl["id"])) == 1                      # и повторять каждую минуту планировщик не будет
    assert call(client, "GET", "/jobs/%d" % job_id, boss).json()["status"] == "failed"


def test_one_broken_template_does_not_stop_the_others(client, shop, monkeypatch):
    org = shop["org"]
    good, bad = make_template(client, org, schedule_cron=EVERY_5), make_template(client, org, schedule_cron=EVERY_5)
    original = autoexport.start_one

    def flaky(conn, template_id, now):
        if template_id == bad["id"]:
            raise RuntimeError("сбой")
        return original(conn, template_id, now)

    monkeypatch.setattr(autoexport, "start_one", flaky)
    monkeypatch.setattr(runner, "submit", lambda fn, *a, **k: None)
    started = autoexport.run_due(datetime.now(timezone.utc) + timedelta(hours=2))
    assert scalar("SELECT count(*) FROM import_job WHERE template_id = %s", good["id"]) == 1
    assert scalar("SELECT count(*) FROM import_job WHERE template_id = %s", bad["id"]) == 0
    assert started and all(isinstance(i, int) for i in started)
    db(lambda c: c.exec_driver_sql("UPDATE import_job SET status = 'failed' WHERE id = ANY(%s) AND status = 'queued'", (started,)))   # очередь за собой чистим


# ---------------------------------------------------------------- служебный проход

def step(key):
    return maintenance.run_all([key])["steps"][key]


def test_run_all_reports_every_step_and_isolates_failures(monkeypatch):
    summary = maintenance.run_all()
    assert list(summary["steps"]) == [k for k, _, _ in maintenance.STEPS] and summary["failed"] == 0
    assert all(s["ok"] and s["count"] >= 0 and s["ms"] >= 0 and s["title"] for s in summary["steps"].values())
    assert summary["duration_ms"] >= 0 and summary["started_at"]

    calls = []

    def broken():
        raise RuntimeError("диск переполнен\nподробности")

    steps = [("a", "Первый", lambda: {"count": 1}), ("b", "Сломанный", broken), ("c", "Третий", lambda: calls.append("c") or {"count": 2})]
    monkeypatch.setattr(maintenance, "STEPS", steps)
    summary = maintenance.run_all()
    assert summary["failed"] == 1 and summary["processed"] == 3 and calls == ["c"]                    # шаг c выполнился, несмотря на сбой b
    assert summary["steps"]["b"] == {"ok": False, "count": 0, "error": "диск переполнен", "title": "Сломанный", "ms": summary["steps"]["b"]["ms"]}
    assert maintenance.run_all(["a"])["steps"].keys() == {"a"}                                        # можно выполнить только часть шагов


def test_expired_orders_are_cancelled_by_the_pass(client, shop):
    buyer = shop["ivan"]
    stale = make_order(buyer["id"], [(shop["parter"], 1)], "new")
    db(lambda c: c.exec_driver_sql("UPDATE order_header SET expires_at = now() - interval '2 minutes' WHERE id = %s", (stale["id"],)))
    assert step("orders")["count"] >= 1
    assert scalar("SELECT status::text FROM order_header WHERE id = %s", stale["id"]) == "cancelled"
    assert scalar("SELECT cancel_reason FROM order_header WHERE id = %s", stale["id"]) == "reservation_expired"


def test_finished_events_are_closed_by_the_pass(client, shop, make_event):
    done = make_event(shop["org"]["id"], shop["msk"]["id"], status="published", start_in_hours=-5, duration_hours=2)
    assert step("events")["count"] >= 1
    assert scalar("SELECT status::text FROM event WHERE id = %s", done) == "finished"


def insert_cache(age_days: float, status: str = "ok") -> int:
    key = uuid.uuid4().hex + uuid.uuid4().hex
    return db(lambda c: c.exec_driver_sql("""
        INSERT INTO api_cache (api_source_id, cache_key, request_url, response_body, http_status, status, error_message, fetched_at, expires_at)
        VALUES (1, %s, 'https://example.test/x', CAST('{}' AS jsonb), 200, %s, CASE WHEN %s = 'error' THEN 'сбой' END,
                now() - interval '1 day' * CAST(%s AS double precision) - interval '1 hour',
                now() - interval '1 day' * CAST(%s AS double precision))
        RETURNING id""", (key, status, status, age_days, age_days)).fetchone()[0])


def exists(table: str, row_id: int) -> bool:
    return scalar("SELECT count(*) FROM %s WHERE id = %%s" % table, row_id) == 1


def test_pt28_api_cache_older_than_keep_days_is_purged():
    with setting("api_cache_keep_days", 7):
        old, borderline, fresh_stale = insert_cache(10), insert_cache(8, "invalidated"), insert_cache(3)
        from types import SimpleNamespace
        from app.integrations import http
        from app.services import api_cache
        before_purgeable = db(lambda c: api_cache.stats(c)["purgeable"])
        fresh_invalidated = insert_cache(0.1, "invalidated")
        db(lambda c: c.exec_driver_sql("UPDATE api_cache SET expires_at = now() + interval '1 hour' WHERE id = %s", (fresh_invalidated,)))
        source_id, source, key = db(lambda c: c.exec_driver_sql("SELECT s.id, s.code, c.cache_key FROM api_cache c JOIN api_source s ON s.id = c.api_source_id WHERE c.id = %s", (fresh_invalidated,)).fetchone())
        assert db(lambda c: c.exec_driver_sql("SELECT * FROM fn_api_cache_get(%s, %s)", (source, key)).fetchall()) == []
        assert http._cache_hit(SimpleNamespace(id=source_id), key, None, "https://example.test") is None
        assert http._cache_stale(SimpleNamespace(id=source_id), key) is None
        assert db(lambda c: api_cache.stats(c)["purgeable"]) == before_purgeable + 1
        valid = db(lambda c: c.exec_driver_sql("""
            INSERT INTO api_cache (api_source_id, cache_key, request_url, response_body, http_status, expires_at)
            VALUES (1, %s, 'https://example.test/y', CAST('{}' AS jsonb), 200, now() + interval '1 hour') RETURNING id""", (uuid.uuid4().hex * 2,)).fetchone()[0])
        before = scalar("SELECT count(*) FROM audit_log WHERE action = 'purge' AND entity_type = 'api_cache'")
        result = step("api_cache")
        assert result["ok"] and result["count"] >= 2 and result["keep_days"] == 7
        assert not exists("api_cache", old) and not exists("api_cache", borderline)
        assert not exists("api_cache", fresh_invalidated)  # инвалидированная удаляется независимо от возраста
        assert exists("api_cache", fresh_stale) and exists("api_cache", valid)                       # недавно устаревшая нужна для показа «устарело»
        assert scalar("SELECT count(*) FROM audit_log WHERE action = 'purge' AND entity_type = 'api_cache'") == before + 1
    with setting("api_cache_keep_days", 2):                                                          # граница берётся из настроек
        assert step("api_cache")["count"] >= 1 and not exists("api_cache", fresh_stale)


def test_old_sessions_are_purged_active_ones_stay(make_user):
    user = make_user()

    def session(expires: str, revoked: str = "NULL") -> int:
        return db(lambda c: c.exec_driver_sql(f"""
            INSERT INTO user_session (user_id, refresh_token_hash, created_at, expires_at, revoked_at)
            VALUES (%s, %s, now() - interval '100 days', {expires}, {revoked}) RETURNING id""", (user["id"], uuid.uuid4().hex * 2)).fetchone()[0])

    expired_long_ago, expired_recently = session("now() - interval '40 days'"), session("now() - interval '10 days'")
    revoked_long_ago, active = session("now() + interval '5 days'", "now() - interval '40 days'"), session("now() + interval '5 days'")
    assert step("sessions")["count"] >= 2
    assert not exists("user_session", expired_long_ago) and not exists("user_session", revoked_long_ago)
    assert exists("user_session", expired_recently) and exists("user_session", active)


def test_stale_recommendations_are_purged_dismissed_ones_stay(client, shop):
    user, event = shop["ivan"], shop["e1"]

    def rec(expired_days: float, dismissed: bool, event_id: int) -> int:
        return db(lambda c: c.exec_driver_sql("""
            INSERT INTO recommendation (user_id, event_id, score, generated_at, expires_at, is_dismissed)
            VALUES (%s, %s, 1, now() - interval '30 days', now() - interval '1 day' * CAST(%s AS double precision), %s) RETURNING id""",
                                              (user["id"], event_id, expired_days, dismissed)).fetchone()[0])

    stale, hidden, recent, current = rec(3, False, shop["e2"]), rec(3, True, shop["e3"]), rec(0.5, False, shop["e4"]), rec(-1, False, event)
    assert step("recommendations")["count"] >= 1
    assert not exists("recommendation", stale)
    assert exists("recommendation", hidden) and exists("recommendation", recent) and exists("recommendation", current)


def test_trash_is_purged_only_for_events_without_orders(client, shop, make_event, make_ticket_type):
    org, venue = shop["org"], shop["msk"]

    def trashed(days: float) -> int:
        event = make_event(org["id"], venue["id"], status="draft")
        db(lambda c: c.exec_driver_sql("UPDATE event SET deleted_at = now() - interval '1 day' * CAST(%s AS double precision), deleted_by = %s WHERE id = %s",
                                       (days, org["id"], event)))
        return event

    with setting("trash_keep_days", 30):
        plain, young, with_type, with_order = trashed(40), trashed(5), trashed(40), trashed(40)
        make_ticket_type(with_type, "Без заказов", 100, 5, 5)                                       # типы билетов уйдут вместе с мероприятием
        make_order(shop["ivan"]["id"], [(make_ticket_type(with_order, "Продан", 100, 5, 4), 1)], "paid")
        alive = make_event(org["id"], venue["id"], status="draft")
        result = step("trash")
        assert result["ok"] and result["count"] >= 2 and result["keep_days"] == 30
        assert not exists("event", plain) and not exists("event", with_type)                        # старше 30 суток и без заказов — удалены
        assert exists("event", young) and exists("event", with_order) and exists("event", alive)    # свежие, с заказом и не из корзины — остались
        assert scalar("SELECT count(*) FROM ticket_type WHERE event_id = %s", with_type) == 0
    with setting("trash_keep_days", 1):                                                              # срок берётся из настроек
        assert step("trash")["count"] >= 1 and not exists("event", young) and exists("event", with_order)


def age(path: Path, days: float) -> None:
    moment = time.time() - days * 86400
    os.utime(path, (moment, moment))


def test_old_job_files_are_removed_but_active_jobs_keep_theirs(client, shop):
    root = Path(get_settings().data_dir)
    org = shop["org"]

    def job_dir(job_id: int, days: float) -> Path:
        folder = jobs.job_dir(job_id, create=True)
        (folder / "result.csv").write_text("a;b\n", encoding="utf-8")
        age(folder, days)
        return folder

    done = call(client, "POST", "/export/jobs", org, json={"entity_type": "event", "columns": ["id"]}).json()["id"]
    assert wait(client, org, done)["status"] == "done"
    old_done = jobs.job_dir(done)
    age(old_done, exporter.EXPORT_KEEP_DAYS + 1)
    # Срок хранения считается также от завершения, не от старого каталога активной задачи.
    db(lambda c: c.exec_driver_sql("UPDATE import_job SET created_at = now() - interval '10 days', started_at = now() - interval '9 days', finished_at = now() - interval '8 days' WHERE id = %s", (done,)))
    recent = call(client, "POST", "/export/jobs", org, json={"entity_type": "event", "columns": ["id"]}).json()["id"]
    wait(client, org, recent)
    waiting = int(db(lambda c: c.exec_driver_sql("""INSERT INTO import_job (user_id, job_type, entity_type, file_format) VALUES (%s, 'export', 'event', 'csv')
                                                    RETURNING id""", (org["id"],)).fetchone()[0]))
    waiting_dir = job_dir(waiting, exporter.EXPORT_KEEP_DAYS + 5)                                    # в очереди дольше срока хранения — не трогать
    orphan = job_dir(2_000_000_001, exporter.EXPORT_KEEP_DAYS + 5)                                   # задачи в БД нет: каталог-«сирота»
    tmp = root / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    stale_tmp, fresh_tmp = tmp / ("upload-%s.part" % uuid.uuid4().hex), tmp / ("upload-%s.part" % uuid.uuid4().hex)
    stale_tmp.write_bytes(b"x"), fresh_tmp.write_bytes(b"x")
    age(stale_tmp, 2)

    result = step("job_files")
    assert result["ok"] and result["job_dirs"] >= 2 and result["temp_files"] >= 1
    assert not old_done.exists() and not orphan.exists() and not stale_tmp.exists()
    assert jobs.job_dir(recent).exists() and waiting_dir.exists() and fresh_tmp.exists()
    r = call(client, "GET", "/jobs/%d/file" % done, org)                                             # скачивание после очистки — понятный ответ
    assert r.status_code == 404 and r.json()["code"] == "file_expired"
    assert call(client, "GET", "/jobs/%d" % done, org).json()["has_file"] is False
    call(client, "POST", "/jobs/%d/cancel" % waiting, org)
    jobs.remove_files(waiting)
    fresh_tmp.unlink()


# ---------------------------------------------------------------- восстановление задач при старте

def test_recover_jobs_resubmits_queued_work_by_type(client, shop, monkeypatch):
    org = shop["org"]
    submitted = []
    monkeypatch.setattr(runner, "submit", lambda fn, *a, **k: submitted.append((fn, a)))
    plan = exporter.Plan("event", "csv", "utf-8-sig", ";", ["id"], {"id": "Номер"}, {}, [])
    export_id = db(lambda c: jobs.create(c, org["id"], "export", "event", "Файл.csv", "csv", None, plan.options(), limit=False))
    running = db(lambda c: c.exec_driver_sql("""INSERT INTO import_job (user_id, job_type, entity_type, file_format, status, started_at)
                                                VALUES (%s, 'export', 'event', 'csv', 'running', now()) RETURNING id""", (org["id"],)).fetchone()[0])
    state = recovery.recover_jobs()
    assert state["stopped"] >= 1 and state["queued"] >= 1
    assert any(fn is exporter.run_export_job and a == (export_id,) for fn, a in submitted)
    assert scalar("SELECT status::text FROM import_job WHERE id = %s", running) == "failed"
    assert "перезапущен" in scalar("SELECT options->'result'->>'message' FROM import_job WHERE id = %s", running)
    call(client, "POST", "/jobs/%d/cancel" % export_id, org)
