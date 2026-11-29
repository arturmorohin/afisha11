"""Администрирование: внешние источники (методы 111–116; АДМ-01, АДМ-04, ВНЕ-04…ВНЕ-06; экран F36).

Что проверяется: доступ только администратору (гость 401, остальные 403) и ограничение по адресам; список с фильтрами, сортировкой и
счётчиками за 24 часа; создание и правка с проверкой значений, версии (If-Match) и итогового состояния; ключ API — шифруется, не
возвращается, не попадает в журналы и ответы, его замена и удаление записываются в аудит; проверка подключения на подменённом
сервере (успех, ошибки, таймаут, отключённый источник, oauth2, ограничение частоты); журнал запросов с фильтрами и периодом;
защита адреса источника от обращения во внутреннюю сеть.

Тестовые источники создаются через API с уникальным кодом и удаляются после теста вместе с кешем и журналом запросов: общая БД
тестов накапливает данные, а лишний включённый источник с автосинхронизацией мешал бы проходам планировщика в других тестах."""
import pytest

from app.core.context import get_context, get_settings
from app.integrations import http
from app.integrations.http import ExternalApiError, TransportError
from app.schemas.admin_sources import check_base_url
from app.services import api_sources
from tests.conftest import API, call, scalar, uniq
from tests.helpers import add_entry, add_log, ago, errors_of
from tests.ext_support import KEY, all_keys, audit_rows, logs_text, row, sql
from tests.netfake import fail, ok

def get_source(client, admin, source_id):
    r = call(client, "GET", "/admin/api-sources/%d" % source_id, admin)
    assert r.status_code == 200, r.text
    return r


# ---------------------------------------------------------------- доступ

def admin_calls(i):
    return [
        ("GET", "/admin/api-sources", None),
        ("POST", "/admin/api-sources", {"code": uniq("z"), "name": "Имя", "base_url": "https://example.com/api"}),
        ("GET", "/admin/api-sources/%d" % i, None),
        ("PATCH", "/admin/api-sources/%d" % i, {"name": "Другое имя"}),
        ("POST", "/admin/api-sources/%d/test" % i, None),
        ("GET", "/admin/api-sources/%d/requests" % i, None),
        ("GET", "/admin/cache", None),
        ("GET", "/admin/cache/stats", None),
        ("POST", "/admin/cache/invalidate", {"source_id": i}),
        ("POST", "/admin/cache/clear", {"source_id": i}),
        ("POST", "/admin/cache/refresh", {"source_id": i}),
    ]


def test_every_method_is_admin_only_and_a_refusal_changes_nothing(client, make_user, make_source, net):
    src = make_source()
    http.fetch_json(src["code"], "/ping")
    state = lambda: (tuple(row("SELECT name, is_enabled FROM api_source WHERE id = %s", src["id"])),             # noqa: E731
                     tuple(row("SELECT count(*), min(status) FROM api_cache WHERE api_source_id = %s", src["id"])),
                     scalar("SELECT count(*) FROM api_request_log WHERE api_source_id = %s", src["id"]),
                     len(audit_rows(src["id"])), scalar("SELECT count(*) FROM api_source WHERE code LIKE 'z%%'"))
    before = state()
    calls_before = len(net.calls)
    for method, path, body in admin_calls(src["id"]):
        assert call(client, method, path, None, json=body).status_code == 401, (method, path)
    for role in ("user", "organizer", "moderator"):
        person = make_user(role)
        for method, path, body in admin_calls(src["id"]):
            r = call(client, method, path, person, json=body)
            assert r.status_code == 403 and r.json()["code"] == "forbidden", (role, method, path, r.text)
    assert state() == before
    assert len(net.calls) == calls_before                    # отказ не доходит до внешнего сервера


def test_administrator_without_two_factor_cannot_use_the_section(client, make_user):
    admin = make_user("admin", two_factor=False)
    for path in ("/admin/api-sources", "/admin/cache", "/admin/cache/stats"):
        r = call(client, "GET", path, admin)
        assert r.status_code == 403 and r.json()["code"] == "two_factor_setup_required", path


def test_section_is_limited_to_allowed_networks(client, admin, make_source, monkeypatch):
    from dataclasses import replace
    src = make_source()
    ctx = get_context()
    monkeypatch.setattr(ctx, "settings", replace(ctx.settings, admin_allowed_ips=["10.0.0.0/8"], trust_proxy=True))
    created = []
    try:
        for method, path, body in admin_calls(src["id"]):
            inside = call(client, method, path, admin, json=body, headers={**admin["h"], "X-Forwarded-For": "203.0.113.9, 10.1.2.3"})
            assert inside.status_code != 403, (method, path, inside.text)
            if inside.status_code == 201:
                created.append(inside.json()["id"])
            outside = call(client, method, path, admin, json=body, headers={**admin["h"], "X-Forwarded-For": "10.1.2.3, 203.0.113.9"})
            assert outside.status_code == 403 and outside.json()["code"] == "ip_not_allowed", (method, path)
    finally:
        for source_id in created:                                     # источник, созданный проверочным вызовом, тесту не нужен
            sql("DELETE FROM api_source WHERE id = %s", source_id)


# ---------------------------------------------------------------- адрес источника (SSRF)

@pytest.mark.parametrize("value", [
    "http://localhost", "http://LOCALHOST:8080/api", "http://localhost.", "http://127.0.0.1", "http://127.1", "http://2130706433",
    "http://0x7f.0.0.1", "http://0177.0.0.1", "http://[::1]/", "http://[::ffff:127.0.0.1]", "http://[::ffff:7f00:1]", "http://0.0.0.0",
    "http://10.0.0.1", "http://172.16.5.5", "http://192.168.1.1", "http://169.254.169.254/latest/meta-data", "http://[fe80::1]",
    "http://[fd00::1]", "http://100.64.0.1", "http://224.0.0.1", "http://db.internal/api", "http://printer.local", "http://metadata.google.internal",
])
def test_internal_addresses_are_refused(value):
    with pytest.raises(ValueError, match="внутренней сети"):
        check_base_url(value)


@pytest.mark.parametrize("value, expected", [
    ("https://api.example.com/v1/", "https://api.example.com/v1"),
    ("  https://api.example.com//  ", "https://api.example.com"),
    ("http://example.com:8080/api", "http://example.com:8080/api"),
    ("https://8.8.8.8/x", "https://8.8.8.8/x"),
    ("https://[2606:4700:4700::1111]/dns", "https://[2606:4700:4700::1111]/dns"),
    ("https://kudago.com/public-api/v1.4", "https://kudago.com/public-api/v1.4"),
])
def test_public_addresses_are_accepted(value, expected):
    assert check_base_url(value) == expected


# ---------------------------------------------------------------- создание (112)

def test_create_with_defaults(client, admin):
    code = uniq("d")
    r = call(client, "POST", "/admin/api-sources", admin, json={"code": code, "name": "  Мой источник  ", "base_url": "https://api.%s.example.com/v1/" % code})
    assert r.status_code == 201, r.text
    created = r.json()
    try:
        assert r.headers["Location"] == "%s/admin/api-sources/%d" % (API, created["id"])
        assert r.headers["ETag"] == created["etag"] and created["etag"].startswith('W/"')
        expected = {"code": code, "name": "Мой источник", "base_url": "https://api.%s.example.com/v1" % code, "auth_type": "none",
                    "has_key": False, "user_agent": None, "timeout_sec": 10, "retry_count": 3, "retry_delay_ms": 500,
                    "rate_limit_per_sec": 1.0, "cache_ttl_sec": 3600, "auto_sync_enabled": False, "sync_interval_min": 360,
                    "docs_url": None, "is_enabled": True, "status": "never", "last_status": "never", "last_sync_at": None,
                    "next_sync_at": None, "supports_sync": False, "last_request": None}
        assert {k: created[k] for k in expected} == expected
        assert created["cache"] == {"entries": 0, "size_bytes": 0, "fresh": 0, "stale": 0, "invalidated": 0, "error": 0}
        assert created["traffic"] == {"requests": 0, "errors": 0, "from_cache": 0, "avg_ms": None}
        (action, user_id, severity, new) = row("SELECT action, user_id, severity, new_values FROM audit_log "
                                               "WHERE entity_type = 'api_source' AND entity_id = %s", created["id"])
        assert (action, user_id, severity) == ("insert", admin["id"], "info") and new["code"] == code
    finally:
        sql("DELETE FROM api_source WHERE id = %s", created["id"])


def test_duplicate_code_is_a_conflict(client, admin, make_source):
    src = make_source()
    r = call(client, "POST", "/admin/api-sources", admin, json={"code": src["code"], "name": "Другой", "base_url": "https://example.com/api"})
    assert r.status_code == 409 and r.json()["code"] == "source_exists"
    assert scalar("SELECT count(*) FROM api_source WHERE code = %s", src["code"]) == 1
    exists = call(client, "POST", "/admin/api-sources", admin, json={"code": "kudago", "name": "Ещё один", "base_url": "https://example.com/api"})
    assert exists.status_code == 409


BAD_VALUES = [
    ({"code": "A1"}, "code"), ({"code": "1abc"}, "code"), ({"code": "a"}, "code"), ({"code": "a" * 31}, "code"), ({"code": "a-b"}, "code"),
    ({"name": "   "}, "name"), ({"name": "x" * 101}, "name"), ({"name": "Имя\nс переводом строки"}, "name"),
    ({"base_url": "ftp://example.com"}, "base_url"), ({"base_url": "example.com"}, "base_url"), ({"base_url": "https://"}, "base_url"),
    ({"base_url": "http://localhost:8000"}, "base_url"), ({"base_url": "http://127.0.0.1"}, "base_url"),
    ({"base_url": "http://10.1.2.3/api"}, "base_url"), ({"base_url": "http://169.254.169.254/latest"}, "base_url"),
    ({"base_url": "http://[::1]/"}, "base_url"), ({"base_url": "https://db.internal/api"}, "base_url"),
    ({"base_url": "https://user:pass@example.com"}, "base_url"), ({"base_url": "https://example.com/api?x=1"}, "base_url"),
    ({"base_url": "https://example.com/#top"}, "base_url"), ({"base_url": "https://exa mple.com"}, "base_url"),
    ({"base_url": "https://example.com:99999"}, "base_url"), ({"base_url": "https://example.com/" + "a" * 250}, "base_url"),
    ({"docs_url": "javascript:alert(1)"}, "docs_url"), ({"docs_url": "docs"}, "docs_url"),
    ({"user_agent": "Agent\r\nX-Evil: 1"}, "user_agent"), ({"user_agent": "a" * 201}, "user_agent"),
    ({"auth_type": "basic"}, "auth_type"),
    ({"timeout_sec": 0}, "timeout_sec"), ({"timeout_sec": 121}, "timeout_sec"), ({"timeout_sec": "быстро"}, "timeout_sec"),
    ({"retry_count": -1}, "retry_count"), ({"retry_count": 11}, "retry_count"),
    ({"retry_delay_ms": -1}, "retry_delay_ms"), ({"retry_delay_ms": 60001}, "retry_delay_ms"),
    ({"rate_limit_per_sec": 0}, "rate_limit_per_sec"), ({"rate_limit_per_sec": 0.004}, "rate_limit_per_sec"),
    ({"rate_limit_per_sec": 1000}, "rate_limit_per_sec"),
    ({"cache_ttl_sec": -1}, "cache_ttl_sec"), ({"cache_ttl_sec": 365 * 24 * 3600 + 1}, "cache_ttl_sec"),
    ({"sync_interval_min": 0}, "sync_interval_min"), ({"auto_sync_enabled": "может быть"}, "auto_sync_enabled"),
    ({"surprise": 1}, "surprise"),
]


@pytest.mark.parametrize("over, field", BAD_VALUES, ids=[str(i) for i in range(len(BAD_VALUES))])
def test_create_rejects_bad_values(client, admin, over, field):
    code = over.get("code") or uniq("b")
    body = {"code": code, "name": "Источник", "base_url": "https://api.example.com/v1", **over}
    r = call(client, "POST", "/admin/api-sources", admin, json=body)
    assert field in errors_of(r), (over, r.text)
    assert scalar("SELECT count(*) FROM api_source WHERE code = %s", code) == 0


def test_internal_address_message_is_clear(client, admin):
    r = call(client, "POST", "/admin/api-sources", admin, json={"code": uniq("b"), "name": "Внутренний", "base_url": "http://192.168.0.5/api"})
    assert "внутренней сети" in errors_of(r)["base_url"]


def test_missing_required_fields(client, admin):
    errors = errors_of(call(client, "POST", "/admin/api-sources", admin, json={}))
    assert {"code", "name", "base_url"} <= set(errors)


def test_key_rules_on_create(client, admin, make_source):
    codes = []

    def post(**over):
        codes.append(uniq("k"))
        return call(client, "POST", "/admin/api-sources", admin,
                    json={"code": codes[-1], "name": "Ключ", "base_url": "https://api.example.com/v1", **over})

    no_key = post(auth_type="api_key")
    assert errors_of(no_key)["api_key"] == "Для включения источника укажите API-ключ"               # формулировка приложения И ТЗ
    assert "api_key" in errors_of(post(auth_type="oauth2"))
    disabled = post(auth_type="api_key", is_enabled=False)
    assert "api_key" in errors_of(disabled) and "api_key" in errors_of(disabled)["api_key"]       # для отключённого — другая подсказка
    assert "ключ не нужен" in errors_of(post(auth_type="none", api_key=KEY))["api_key"]
    assert "api_key" in errors_of(post(auth_type="api_key", api_key="    "))
    assert "api_key" in errors_of(post(auth_type="api_key", api_key="ключ\nс переводом строки"))
    assert scalar("SELECT count(*) FROM api_source WHERE code = ANY(%s)", codes) == 0              # отклонённые запросы ничего не создали
    # отключённый источник с ключом допустим (пример Ticketmaster из ТЗ), как и oauth2 с ключом
    quiet = make_source(auth_type="api_key", api_key=KEY, is_enabled=False)
    assert quiet["has_key"] is True and quiet["status"] == "disabled" and quiet["is_enabled"] is False
    assert make_source(auth_type="oauth2", api_key=KEY)["has_key"] is True


def test_api_key_is_encrypted_and_never_shown(client, admin, make_source, net):
    src = make_source(auth_type="api_key", api_key=KEY)
    assert src["has_key"] is True
    stored, decrypted = row("SELECT api_key_encrypted, pgp_sym_decrypt(api_key_encrypted, %s) FROM api_source WHERE id = %s",
                            get_settings().secret_key, src["id"])
    assert KEY.encode() not in bytes(stored) and decrypted == KEY                      # в БД шифртекст, с ключом сервера он читается
    # ни в каком ответе ключа нет, как и поля с таким именем
    responses = [call(client, "GET", "/admin/api-sources", admin, params={"q": src["code"]}),
                 call(client, "GET", "/admin/api-sources/%d" % src["id"], admin),
                 call(client, "PATCH", "/admin/api-sources/%d" % src["id"], admin, json={"name": "Переименован"}),
                 call(client, "POST", "/admin/api-sources/%d/test" % src["id"], admin),
                 call(client, "GET", "/admin/api-sources/%d/requests" % src["id"], admin)]
    for r in responses:
        assert r.status_code == 200, r.text
        assert KEY not in r.text and not {"api_key", "api_key_encrypted", "apikey"} & all_keys(r.json())
    # источник получил ключ при запросе — но в журнале запросов и аудита его нет
    assert any(c["params"].get("apikey") == KEY for c in net.calls)
    dump = " ".join(str(v) for r in sql("SELECT request_url, error_message FROM api_request_log WHERE api_source_id = %s", src["id"]).fetchall() for v in r)
    dump += " ".join(str(v) for r in audit_rows(src["id"]) for v in r)
    assert KEY not in dump and "apikey" not in dump
    assert KEY not in logs_text()
    key_events = [r for r in audit_rows(src["id"], "update") if r[2] == "security"]
    assert len(key_events) == 1 and key_events[0][0] == admin["id"] and key_events[0][4] == {"api_key_action": "задан"}


# ---------------------------------------------------------------- карточка (113)

def test_card(client, admin, make_source):
    src = make_source(user_agent="Tester/1.0", docs_url="https://docs.example.com/")
    r = get_source(client, admin, src["id"])
    assert r.headers["ETag"] == r.json()["etag"]
    assert r.json()["user_agent"] == "Tester/1.0" and r.json()["docs_url"] == "https://docs.example.com/"
    # условный запрос не поддерживается намеренно: рядом с настройками отдаются счётчики, которые меняются сами по себе
    again = call(client, "GET", "/admin/api-sources/%d" % src["id"], admin, headers={**admin["h"], "If-None-Match": r.headers["ETag"]})
    assert again.status_code == 200
    assert call(client, "GET", "/admin/api-sources/99999999", admin).status_code == 404
    assert call(client, "GET", "/admin/api-sources/abc", admin).status_code == 422


# ---------------------------------------------------------------- список (111)

def test_list_filters_sort_and_pages(client, admin, make_source, net):
    tag = uniq("q")
    a = make_source(code=tag + "_a", name="Яблоко " + tag)
    b = make_source(code=tag + "_b", name="Арбуз " + tag, is_enabled=False)
    c = make_source(code=tag + "_c", name="Банан " + tag, auth_type="api_key", api_key=KEY)

    def listed(**params):
        r = call(client, "GET", "/admin/api-sources", admin, params={"q": tag, "page_size": 50, **params})
        assert r.status_code == 200, r.text
        return [i["code"] for i in r.json()["items"]], r.json()

    codes, page = listed()
    assert codes == [a["code"], b["code"], c["code"]] and page["total"] == 3 and page["pages"] == 1          # по умолчанию — по номеру
    assert listed(sort="name")[0] == [b["code"], c["code"], a["code"]]
    assert listed(sort="-name")[0] == [a["code"], c["code"], b["code"]]
    assert listed(sort="-code")[0] == [c["code"], b["code"], a["code"]]
    assert listed(enabled="false")[0] == [b["code"]]
    assert listed(enabled="true")[0] == [a["code"], c["code"]]
    assert listed(status="disabled")[0] == [b["code"]]
    assert listed(status="never")[0] == [a["code"], c["code"]]
    assert listed(q=tag + "_b")[0] == [b["code"]]
    assert listed(q="АРБУЗ " + tag)[0] == [b["code"]]                                # поиск без учёта регистра, в том числе по-русски
    assert listed(q="api." + tag + "_a.example")[0] == [a["code"]]                    # и по адресу
    assert listed(q="%")[0] == []                                                      # служебные символы поиска экранируются
    first, page = listed(page_size=2)
    assert first == [a["code"], b["code"]] and page["pages"] == 2 and page["total"] == 3
    assert listed(page_size=2, page=2)[0] == [c["code"]]
    # статус следует за исходом последнего обращения
    net.when(a["code"], ok())
    net.when(c["code"], fail(500))
    assert call(client, "POST", "/admin/api-sources/%d/test" % a["id"], admin).json()["ok"] is True
    assert call(client, "POST", "/admin/api-sources/%d/test" % c["id"], admin).json()["ok"] is False
    assert listed(status="ok")[0] == [a["code"]] and listed(status="error")[0] == [c["code"]] and listed(status="never")[0] == []
    assert listed(status="ok,error")[0] == [a["code"], c["code"]]
    assert listed(status="disabled,error")[0] == [b["code"], c["code"]]
    for bad in ({"status": "bogus"}, {"enabled": "maybe"}, {"sort": "password"}, {"page": 0}, {"page_size": 101}):
        assert call(client, "GET", "/admin/api-sources", admin, params=bad).status_code == 422, bad


def test_list_items_have_everything_the_screen_needs(client, admin, make_source):
    src = make_source(auth_type="api_key", api_key=KEY, auto_sync_enabled=True, sync_interval_min=30)
    items = call(client, "GET", "/admin/api-sources", admin, params={"q": src["code"]}).json()["items"]
    item = items[0]
    assert set(item) >= {"id", "code", "name", "base_url", "auth_type", "has_key", "user_agent", "timeout_sec", "retry_count", "retry_delay_ms",
                         "rate_limit_per_sec", "cache_ttl_sec", "auto_sync_enabled", "sync_interval_min", "last_sync_at", "next_sync_at",
                         "last_status", "status", "docs_url", "is_enabled", "supports_sync", "created_at", "updated_at", "cache", "traffic",
                         "last_request", "etag"}
    assert item["has_key"] is True and item["auto_sync_enabled"] is True
    assert item["next_sync_at"] is not None                                            # включена автосинхронизация, но не запускалась: ждёт прохода
    seeded = [i for i in call(client, "GET", "/admin/api-sources", admin, params={"q": "kudago", "page_size": 50}).json()["items"] if i["code"] == "kudago"]
    assert len(seeded) == 1 and seeded[0]["supports_sync"] is True
    assert seeded[0]["name"] == scalar("SELECT name FROM api_source WHERE code = %s", "kudago")


def test_next_sync_follows_the_interval(client, admin, make_source):
    src = make_source(auto_sync_enabled=True, sync_interval_min=90)
    sql("UPDATE api_source SET last_sync_at = '2026-03-10 12:00:00+00' WHERE id = %s", src["id"])
    item = get_source(client, admin, src["id"]).json()
    assert item["last_sync_at"].startswith("2026-03-10T12:00:00") and item["next_sync_at"].startswith("2026-03-10T13:30:00")
    off = call(client, "PATCH", "/admin/api-sources/%d" % src["id"], admin, json={"auto_sync_enabled": False}).json()
    assert off["next_sync_at"] is None                                                 # автосинхронизация выключена: следующего запуска нет
    sleepy = call(client, "PATCH", "/admin/api-sources/%d" % src["id"], admin, json={"auto_sync_enabled": True, "is_enabled": False}).json()
    assert sleepy["next_sync_at"] is None                                              # отключённый источник не запускается


def test_traffic_last_request_and_cache_summary(client, admin, make_source):
    src = make_source()
    sid = src["id"]
    add_log(sid, status=200, ms=100, at=ago(hours=1))
    add_log(sid, status=200, ms=300, at=ago(hours=2))
    add_log(sid, status=500, ms=9000, error="HTTP 500", at=ago(hours=3))
    add_log(sid, status=None, ms=None, error="таймаут 10 с", at=ago(hours=4))                      # нет ответа — тоже ошибка
    add_log(sid, status=200, ms=None, cached=True, at=ago(minutes=30))                              # ответ из кеша: самая новая строка
    add_log(sid, status=200, ms=700, at=ago(hours=30))                                              # старше суток: в счётчики не входит
    item = get_source(client, admin, sid).json()
    assert item["traffic"] == {"requests": 5, "errors": 2, "from_cache": 1, "avg_ms": 200}          # среднее по удачным: (100 + 300) / 2
    last = item["last_request"]
    assert last["from_cache"] is True and last["http_status"] == 200 and last["error"] is None
    # состояние кеша: свежая, устаревшая, инвалидированная и ошибка
    add_entry(sid, body={"v": 1})
    add_entry(sid, body={"v": 2}, expires=ago(hours=1))
    add_entry(sid, body={"v": 3}, status="invalidated")
    add_entry(sid, status="error")
    item = get_source(client, admin, sid).json()
    cache = item["cache"]
    assert cache["entries"] == 4 and (cache["fresh"], cache["stale"], cache["invalidated"], cache["error"]) == (1, 1, 1, 1)
    assert cache["size_bytes"] == scalar("SELECT sum(size_bytes) FROM api_cache WHERE api_source_id = %s", sid) > 0


# ---------------------------------------------------------------- изменение (114)

def test_patch_changes_only_the_sent_fields_and_is_audited(client, admin, make_source):
    src = make_source(user_agent="Old/1.0")
    changes = {"name": "Новое имя", "timeout_sec": 30, "retry_count": 5, "rate_limit_per_sec": 2.5, "cache_ttl_sec": 600,
               "auto_sync_enabled": True, "sync_interval_min": 15, "is_enabled": False, "docs_url": "https://docs.example.com/new"}
    r = call(client, "PATCH", "/admin/api-sources/%d" % src["id"], admin, json=changes)
    assert r.status_code == 200, r.text
    item = r.json()
    assert {k: item[k] for k in changes} == changes
    assert item["status"] == "disabled" and item["base_url"] == src["base_url"] and item["user_agent"] == "Old/1.0"
    assert item["etag"] != src["etag"] and r.headers["ETag"] == item["etag"]
    (user_id, action, severity, old, new) = audit_rows(src["id"], "update")[0]
    assert (user_id, action) == (admin["id"], "update") and severity == "info"
    assert set(new) >= set(changes) and "base_url" not in new and "user_agent" not in new and new["timeout_sec"] == 30 and old["timeout_sec"] == 10


def test_patch_without_changes_changes_nothing(client, admin, make_source):
    src = make_source(timeout_sec=20)
    before = get_source(client, admin, src["id"]).json()
    audits = len(audit_rows(src["id"]))
    for body in ({}, {"timeout_sec": 20}, {"name": before["name"], "is_enabled": True}, {"user_agent": None}):
        r = call(client, "PATCH", "/admin/api-sources/%d" % src["id"], admin, json=body)
        assert r.status_code == 200, (body, r.text)
        assert r.json()["etag"] == before["etag"] and r.json()["updated_at"] == before["updated_at"], body
    assert len(audit_rows(src["id"])) == audits


def test_if_match_protects_from_lost_updates(client, admin, make_source):
    src = make_source()
    url = "/admin/api-sources/%d" % src["id"]
    first = src["etag"]
    ok_change = call(client, "PATCH", url, admin, json={"name": "Первая правка"}, headers={**admin["h"], "If-Match": first})
    assert ok_change.status_code == 200
    second = ok_change.json()["etag"]
    assert second != first
    stale = call(client, "PATCH", url, admin, json={"name": "Устаревшая правка"}, headers={**admin["h"], "If-Match": first})
    assert stale.status_code == 412 and stale.json()["code"] == "precondition_failed" and stale.headers["ETag"] == second
    assert get_source(client, admin, src["id"]).json()["name"] == "Первая правка"
    assert call(client, "PATCH", url, admin, json={"name": "Третья"}, headers={**admin["h"], "If-Match": "*"}).status_code == 200
    assert call(client, "PATCH", url, admin, json={"name": "Четвёртая"}, headers={**admin["h"], "If-Match": 'W/"nonsense"'}).status_code == 412
    assert get_source(client, admin, src["id"]).json()["name"] == "Третья"


def test_state_of_the_last_request_does_not_make_the_form_stale(client, admin, make_source, net):
    """Клиент внешних API меняет last_status после каждого запроса. Если бы он входил в версию, открытая форма правки то и дело
    получала бы 412 из-за событий, к которым администратор не причастен."""
    src = make_source()
    url = "/admin/api-sources/%d" % src["id"]
    etag = get_source(client, admin, src["id"]).headers["ETag"]
    net.default = ok()
    assert call(client, "POST", url + "/test", admin).json()["ok"] is True
    net.default = fail(500)
    assert call(client, "POST", url + "/test", admin).json()["ok"] is False
    after = get_source(client, admin, src["id"])
    assert after.json()["last_status"] == "error" and after.headers["ETag"] == etag
    assert call(client, "PATCH", url, admin, json={"timeout_sec": 12}, headers={**admin["h"], "If-Match": etag}).status_code == 200


def test_key_lifecycle(client, admin, make_source):
    src = make_source()
    url = "/admin/api-sources/%d" % src["id"]
    patch = lambda **body: call(client, "PATCH", url, admin, json=body)                      # noqa: E731
    decrypt = lambda: row("SELECT pgp_sym_decrypt(api_key_encrypted, %s) FROM api_source WHERE id = %s",         # noqa: E731
                          get_settings().secret_key, src["id"])[0] if scalar("SELECT api_key_encrypted IS NOT NULL FROM api_source WHERE id = %s", src["id"]) else None
    key_events = lambda: [r[4]["api_key_action"] for r in audit_rows(src["id"], "update")  # noqa: E731
                          if r[2] == "security" and r[4] and "api_key_action" in r[4]]

    assert "api_key" in errors_of(patch(auth_type="api_key"))                               # способ с ключом, а ключа нет
    assert decrypt() is None and get_source(client, admin, src["id"]).json()["auth_type"] == "none"
    first = patch(auth_type="api_key", api_key="first-" + KEY)
    assert first.status_code == 200 and first.json()["has_key"] is True and decrypt() == "first-" + KEY
    digest = scalar("SELECT md5(api_key_encrypted) FROM api_source WHERE id = %s", src["id"])
    first_cipher = scalar("SELECT encode(api_key_encrypted, 'hex') FROM api_source WHERE id = %s", src["id"])
    renamed = patch(name="Переименован")                                                    # другие поля ключ не трогают
    assert renamed.status_code == 200 and scalar("SELECT md5(api_key_encrypted) FROM api_source WHERE id = %s", src["id"]) == digest
    assert renamed.json()["etag"] != first.json()["etag"] and decrypt() == "first-" + KEY
    replaced = patch(api_key="second-" + KEY)
    assert replaced.status_code == 200 and decrypt() == "second-" + KEY and replaced.json()["etag"] != renamed.json()["etag"]
    second_cipher = scalar("SELECT encode(api_key_encrypted, 'hex') FROM api_source WHERE id = %s", src["id"])
    assert "api_key" in errors_of(patch(api_key=None))                                      # удалить ключ при способе «api_key» нельзя
    assert "ключ не нужен" in errors_of(patch(auth_type="none", api_key="third-" + KEY))["api_key"]
    assert decrypt() == "second-" + KEY
    dropped = patch(auth_type="none")                                                       # смена способа убирает ключ сама
    assert dropped.status_code == 200 and dropped.json()["has_key"] is False and decrypt() is None
    assert patch(api_key=None).status_code == 200                                           # удалять нечего — не ошибка
    assert key_events() == ["задан", "заменён", "удалён"]
    # Основная БД дополнительно пишет в аудит сам факт изменения шифротекста, но не его значение.
    masked = [r for r in audit_rows(src["id"], "update") if r[4] and "api_key_encrypted" in r[4]]
    assert len(masked) == 3 and all(r[0] == admin["id"] and r[2] == "security" and r[4]["api_key_encrypted"] == "***изменено***" for r in masked)
    service_rows = [r for r in audit_rows(src["id"], "update") if r[4] and "api_key_action" in r[4]]
    assert len(service_rows) == 3 and all(r[0] == admin["id"] and r[2] == "security" for r in service_rows)
    for record in masked + service_rows:
        for secret in ("first-" + KEY, "second-" + KEY, first_cipher, second_cipher):
            assert secret not in str(record[3]) and secret not in str(record[4])
    # ключ нигде не виден: ни в аудите, ни в журнале приложения
    everything = " ".join(str(v) for r in audit_rows(src["id"]) for v in r) + logs_text()
    assert KEY not in everything


def test_null_cannot_clear_mandatory_fields(client, admin, make_source):
    src = make_source(user_agent="Agent/1.0", docs_url="https://docs.example.com/")
    url = "/admin/api-sources/%d" % src["id"]
    for field in ("name", "base_url", "auth_type", "timeout_sec", "retry_count", "retry_delay_ms", "rate_limit_per_sec", "cache_ttl_sec",
                  "auto_sync_enabled", "sync_interval_min", "is_enabled"):
        assert field in errors_of(call(client, "PATCH", url, admin, json={field: None})), field
    cleared = call(client, "PATCH", url, admin, json={"user_agent": None, "docs_url": None})            # а необязательные — можно
    assert cleared.status_code == 200 and cleared.json()["user_agent"] is None and cleared.json()["docs_url"] is None


def test_code_and_unknown_fields_cannot_be_changed(client, admin, make_source):
    src = make_source()
    url = "/admin/api-sources/%d" % src["id"]
    assert "code" in errors_of(call(client, "PATCH", url, admin, json={"code": "other_code"}))
    assert "last_status" in errors_of(call(client, "PATCH", url, admin, json={"last_status": "ok"}))
    assert get_source(client, admin, src["id"]).json()["code"] == src["code"]


@pytest.mark.parametrize("over, field", [o for o in BAD_VALUES if o[1] != "code" and o[1] != "surprise"],
                         ids=[str(i) for i in range(len([o for o in BAD_VALUES if o[1] != "code" and o[1] != "surprise"]))])
def test_patch_rejects_bad_values(client, admin, make_source, over, field):
    src = make_source()
    r = call(client, "PATCH", "/admin/api-sources/%d" % src["id"], admin, json=over)
    assert field in errors_of(r), (over, r.text)
    assert get_source(client, admin, src["id"]).json()["etag"] == src["etag"]            # отклонённое изменение ничего не меняет


def test_unknown_source_is_404(client, admin):
    for method, path, body in (("PATCH", "/admin/api-sources/99999999", {"name": "Имя"}), ("POST", "/admin/api-sources/99999999/test", None),
                               ("GET", "/admin/api-sources/99999999/requests", None)):
        assert call(client, method, path, admin, json=body).status_code == 404, path


def test_nominatim_requires_a_user_agent(client, admin):
    """Условие использования OpenStreetMap Nominatim: запросы должны быть подписаны (приложение И ТЗ, экран F36)."""
    seeded = next(i for i in call(client, "GET", "/admin/api-sources", admin, params={"q": "nominatim"}).json()["items"] if i["code"] == "nominatim")
    url = "/admin/api-sources/%d" % seeded["id"]
    try:
        for bad in ("abc", "    ", None, ""):
            r = call(client, "PATCH", url, admin, json={"user_agent": bad})
            assert errors_of(r)["user_agent"] == "User-Agent обязателен (например, afisha11-prototype/0.1)", bad
        same = call(client, "PATCH", url, admin, json={"user_agent": seeded["user_agent"]})
        assert same.status_code == 200 and same.json()["etag"] == seeded["etag"] and same.json()["user_agent"] == seeded["user_agent"]
        assert call(client, "PATCH", url, admin, json={"user_agent": "abc", "timeout_sec": 30}).status_code == 422
        assert scalar("SELECT timeout_sec FROM api_source WHERE id = %s", seeded["id"]) == seeded["timeout_sec"]
    finally:
        # справочный источник общий для всех тестов: что бы ни случилось, его подпись должна остаться прежней
        sql("UPDATE api_source SET user_agent = %s WHERE id = %s", seeded["user_agent"], seeded["id"])


def test_changes_apply_at_once(client, admin, make_source, net):
    """Кеш настроек клиента внешних API живёт 30 секунд; после правки он сбрасывается, и следующий запрос идёт уже по новым настройкам."""
    src = make_source(user_agent="Before/1.0", timeout_sec=5, retry_count=2)
    code, url = src["code"], "/admin/api-sources/%d" % src["id"]
    net.when("/boom", fail(500))
    http.fetch_json(code, "/first", use_cache=False)
    assert net.calls[-1]["url"] == src["base_url"] + "/first" and net.calls[-1]["headers"]["User-Agent"] == "Before/1.0" and net.calls[-1]["timeout"] == 5.0
    changed = call(client, "PATCH", url, admin, json={"base_url": "https://other.example.org/v2/", "user_agent": "After/2.0", "timeout_sec": 7, "retry_count": 0})
    assert changed.status_code == 200 and changed.json()["base_url"] == "https://other.example.org/v2"          # хвостовой «/» убран
    http.fetch_json(code, "/second", use_cache=False)
    assert net.calls[-1]["url"] == "https://other.example.org/v2/second" and net.calls[-1]["headers"]["User-Agent"] == "After/2.0"
    assert net.calls[-1]["timeout"] == 7.0
    with pytest.raises(ExternalApiError):
        http.fetch_json(code, "/boom", use_cache=False)
    assert len(net.urls("/boom")) == 1                                                  # повторов 0 — одна попытка
    assert call(client, "PATCH", url, admin, json={"is_enabled": False}).status_code == 200
    with pytest.raises(Exception) as exc:
        http.fetch_json(code, "/third", use_cache=False)
    assert getattr(exc.value, "code", None) == "source_disabled"
    assert call(client, "PATCH", url, admin, json={"is_enabled": True}).status_code == 200
    assert http.fetch_json(code, "/fourth", use_cache=False).data == {"ok": True}


# ---------------------------------------------------------------- проверка подключения (115)

def test_connection_check_success(client, admin, make_source, net, monkeypatch):
    src = make_source(auth_type="api_key", api_key=KEY, user_agent="Probe/1.0", retry_count=3)
    monkeypatch.setitem(api_sources.PING, src["code"], ("/ping", {"mode": "check"}))
    net.when("/ping", ok({"pong": 1}))
    r = call(client, "POST", "/admin/api-sources/%d/test" % src["id"], admin)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["http_status"] == 200 and body["error"] is None and isinstance(body["duration_ms"], int)
    assert body["url"] == src["base_url"] + "/ping?mode=check" and KEY not in r.text                 # адрес без ключа
    assert body["message"].startswith("Источник отвечает: HTTP 200, ") and body["checked_at"]
    assert len(net.calls) == 1
    call_made = net.calls[0]
    assert call_made["params"] == {"mode": "check", "apikey": KEY} and call_made["headers"]["User-Agent"] == "Probe/1.0"
    log = row("SELECT user_id, from_cache, attempt, http_status, request_url FROM api_request_log WHERE api_source_id = %s", src["id"])
    assert tuple(log[:4]) == (admin["id"], False, 1, 200) and KEY not in log[4]                        # кто проверял — виден в журнале
    assert scalar("SELECT last_status FROM api_source WHERE id = %s", src["id"]) == "ok"
    assert scalar("SELECT count(*) FROM api_cache WHERE api_source_id = %s", src["id"]) == 0          # проверка в кеш не пишет
    item = get_source(client, admin, src["id"]).json()
    assert item["traffic"]["requests"] == 1 and item["last_request"]["http_status"] == 200 and item["status"] == "ok"


@pytest.mark.parametrize("answer, status, part, last", [
    (fail(500), 500, "Источник ответил ошибкой: HTTP 500", "error"),
    (fail(404), 404, "Источник ответил ошибкой: HTTP 404", "error"),
    (fail(401), 401, "Источник ответил ошибкой: HTTP 401", "error"),
    (TransportError("таймаут 10 с"), None, "Источник недоступен: таймаут 10 с", "error"),
    (TransportError("нет соединения (ConnectionError)"), None, "Источник недоступен: нет соединения", "error"),
    (ok(status=204), 204, "Источник отвечает: HTTP 204", "ok"),
])
def test_connection_check_outcomes_are_not_retried(client, admin, make_source, net, answer, status, part, last):
    src = make_source(retry_count=3)                                  # боевой запрос повторял бы; проверка — одна попытка
    net.default = answer
    r = call(client, "POST", "/admin/api-sources/%d/test" % src["id"], admin)
    assert r.status_code == 200, r.text                                # проверка выполнена, даже если источник не ответил
    body = r.json()
    assert body["ok"] is (last == "ok") and body["http_status"] == status and part in body["message"]
    assert len(net.calls) == 1 and net.slept == []
    assert scalar("SELECT last_status FROM api_source WHERE id = %s", src["id"]) == last
    entry = row("SELECT http_status, error_message FROM api_request_log WHERE api_source_id = %s", src["id"])
    assert (entry[0], entry[1] is None) == (status, last == "ok")


def test_disabled_source_can_still_be_checked(client, admin, make_source, net):
    src = make_source(is_enabled=False)
    assert call(client, "POST", "/admin/api-sources/%d/test" % src["id"], admin).json()["ok"] is True     # настройки проверяют до включения
    with pytest.raises(Exception) as exc:
        http.fetch_json(src["code"], "/work")                                                           # а боевой запрос к нему запрещён
    assert getattr(exc.value, "code", None) == "source_disabled"


def test_oauth2_is_reported_without_a_request(client, admin, make_source, net):
    src = make_source(auth_type="oauth2", api_key=KEY)
    body = call(client, "POST", "/admin/api-sources/%d/test" % src["id"], admin).json()
    assert body["ok"] is False and body["http_status"] is None and "oauth2" in body["message"] and net.calls == []


def test_connection_check_path_and_default_probe(client, admin, make_source, net):
    src = make_source()
    r = call(client, "POST", "/admin/api-sources/%d/test" % src["id"], admin, json={"path": "status/check"})
    assert r.json()["url"] == src["base_url"] + "/status/check" and net.urls()[-1] == src["base_url"] + "/status/check"
    default = call(client, "POST", "/admin/api-sources/%d/test" % src["id"], admin, json={})
    assert default.json()["url"] == src["base_url"]                                         # у неизвестных источников — базовый адрес
    for bad in ("../etc/passwd", "http://evil.example/x", "a b", "x" * 201, "a/../b", "//evil.example"):
        assert "path" in errors_of(call(client, "POST", "/admin/api-sources/%d/test" % src["id"], admin, json={"path": bad})), bad
    assert call(client, "POST", "/admin/api-sources/%d/test" % src["id"], admin, json={"surprise": 1}).status_code == 422


def test_known_sources_have_their_own_light_probe():
    assert api_sources.PING["kudago"][0] == "/event-categories/" and api_sources.PING["nominatim"][0] == "/status.php"
    assert api_sources.PING["open_meteo"][0] == "/forecast"


def test_connection_check_respects_the_rate_limit(client, admin, make_source, net):
    src = make_source(rate_limit_per_sec=1)
    for _ in range(3):
        assert call(client, "POST", "/admin/api-sources/%d/test" % src["id"], admin).json()["ok"] is True
    # слоты по 1 с: вторая проба ждёт около секунды, третья — около двух (подмена паузы время не двигает, поэтому ожидания копятся)
    assert len(net.slept) == 2 and net.slept == pytest.approx([1.0, 2.0], abs=0.5)


def test_probe_message_wording():
    assert api_sources.probe_message({"ok": True, "http_status": 200, "duration_ms": 143, "error": None}) == "Источник отвечает: HTTP 200, 143 мс"
    assert api_sources.probe_message({"ok": False, "http_status": 503, "duration_ms": 20, "error": "HTTP 503"}) == "Источник ответил ошибкой: HTTP 503, 20 мс"
    assert api_sources.probe_message({"ok": False, "http_status": None, "duration_ms": 10000, "error": "таймаут 10 с"}) == "Источник недоступен: таймаут 10 с"
    assert api_sources.probe_message({"ok": False, "http_status": None, "duration_ms": 1, "error": None}) == "Источник недоступен: нет ответа"


# ---------------------------------------------------------------- журнал запросов (116)

def test_request_log_filters_period_and_pages(client, admin, make_source, make_user):
    src = make_source()
    sid = src["id"]
    other = make_source()
    person = make_user()
    add_log(sid, status=200, ms=120, at="2026-03-10 09:00:00+00", url="/a?page=1", user_id=person["id"])
    add_log(sid, status=500, ms=900, error="HTTP 500", at="2026-03-10 10:00:00+00", url="/b")
    add_log(sid, status=None, ms=None, error="таймаут 10 с", at="2026-03-10 23:59:59.5+00", url="/c", attempt=2)
    add_log(sid, status=200, ms=None, cached=True, at="2026-03-11 00:00:00+00", url="/d")
    add_log(sid, status=200, ms=50, at="2026-03-12 08:00:00+00", url="/e")
    add_log(other["id"], status=200, ms=1, at="2026-03-10 09:00:00+00", url="/other")
    base = "/admin/api-sources/%d/requests" % sid

    def urls(**params):
        r = call(client, "GET", base, admin, params={"page_size": 50, **params})
        assert r.status_code == 200, r.text
        return [i["request_url"] for i in r.json()["items"]], r.json()

    all_urls, page = urls()
    assert all_urls == ["/e", "/d", "/c", "/b", "/a?page=1"] and page["total"] == 5                       # новые первыми, чужого источника нет
    first = page["items"][-1]
    assert set(first) >= {"id", "created_at", "request_url", "http_method", "http_status", "duration_ms", "from_cache", "attempt", "error_message", "user_id"}
    assert first["user_id"] == person["id"] and first["http_method"] == "GET" and first["from_cache"] is False
    assert urls(sort="created_at")[0] == ["/a?page=1", "/b", "/c", "/d", "/e"]
    assert urls(sort="-duration_ms")[0][:2] == ["/b", "/a?page=1"]
    assert urls(result="ok")[0] == ["/e", "/a?page=1"]
    assert urls(result="error")[0] == ["/c", "/b"]
    assert urls(result="cache")[0] == ["/d"]
    assert urls(result="ok,cache")[0] == ["/e", "/d", "/a?page=1"]
    # период: дата — целые сутки по UTC, обе границы включительно
    assert urls(date_from="2026-03-10", date_to="2026-03-10")[0] == ["/c", "/b", "/a?page=1"]              # 23:59:59,5 ещё в сутках 10-го
    assert urls(date_from="2026-03-11")[0] == ["/e", "/d"]
    assert urls(date_to="2026-03-10")[0] == ["/c", "/b", "/a?page=1"]
    assert urls(date_from="2026-03-10T09:30:00Z", date_to="2026-03-10T10:00:00+00:00")[0] == ["/b"]          # момент: до него включительно
    assert urls(date_from="2026-03-10T12:30:00+03:00", date_to="2026-03-10T13:00:00+03:00")[0] == ["/b"]      # со своим поясом
    assert urls(date_from="2026-03-10T09:30:00", date_to="2026-03-10T10:30:00")[0] == ["/b"]                  # без пояса — UTC
    assert urls(date_from="2026-03-13")[0] == []
    two, page = urls(page_size=2, page=2)
    assert two == ["/c", "/b"] and page["pages"] == 3
    for bad in ({"result": "bogus"}, {"date_from": "10.03.2026"}, {"date_to": "вчера"}, {"date_from": "2026-03-12", "date_to": "2026-03-10"},
                {"sort": "request_url"}):
        assert call(client, "GET", base, admin, params=bad).status_code == 422, bad


def test_request_log_is_empty_for_a_fresh_source(client, admin, make_source):
    src = make_source()
    r = call(client, "GET", "/admin/api-sources/%d/requests" % src["id"], admin)
    assert r.status_code == 200 and r.json()["items"] == [] and r.json()["total"] == 0 and r.json()["pages"] == 1
