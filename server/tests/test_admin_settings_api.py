"""АДМ-09: защита, валидация, атомарность, версия и аудит параметров."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace

from app.core.context import get_context
from app.services import settings
from tests.conftest import call, db, scalar
from tests.helpers import setting

PATH = "/admin/settings"
KEY = "order_reservation_minutes"
OTHER = "refund_deadline_hours"


def audit_rows(key):
    return db(lambda c: c.exec_driver_sql("""
        SELECT user_id, action, old_values, new_values FROM audit_log
        WHERE entity_type = 'app_setting' AND entity_id = (SELECT id FROM app_setting WHERE setting_key = %s)
        ORDER BY id
    """, (key,)).fetchall())


def value(body, key):
    return next(item["value"] for item in body["items"] if item["key"] == key)


def test_access_and_ip_restriction(client, make_user, admin, monkeypatch):
    calls = [("GET", PATH, None), ("PATCH", PATH, {"values": {KEY: 5}}),
             ("POST", PATH + "/reset", {"keys": [KEY]})]
    before = scalar("SELECT setting_value FROM app_setting WHERE setting_key = %s", KEY)
    for method, path, data in calls:
        assert call(client, method, path, None, json=data).status_code == 401
    for role in ("user", "organizer", "moderator"):
        person = make_user(role)
        for method, path, data in calls:
            assert call(client, method, path, person, json=data).status_code == 403
    no_2fa = make_user("admin", two_factor=False)
    for method, path, data in calls:
        assert call(client, method, path, no_2fa, json=data).json()["code"] == "two_factor_setup_required"
    ctx = get_context()
    monkeypatch.setattr(ctx, "settings", replace(ctx.settings, trust_proxy=True, admin_allowed_ips=["10.0.0.0/8"]))
    for method, path, data in calls:
        denied = call(client, method, path, admin, json=data, headers={**admin["h"], "X-Forwarded-For": "203.0.113.21"})
        assert denied.status_code == 403 and denied.json()["code"] == "ip_not_allowed"
    assert scalar("SELECT setting_value FROM app_setting WHERE setting_key = %s", KEY) == before


def test_edit_reset_version_cache_and_audit(client, admin):
    with setting(KEY, 15):
        read = call(client, "GET", PATH, admin)
        assert read.status_code == 200 and len(read.json()["items"]) == 14
        assert value(read.json(), KEY) == 15
        entry = next(i for i in read.json()["items"] if i["key"] == KEY)
        assert (entry["min"], entry["max"], entry["default"]) == (5, 60, 15)
        etag = read.headers["etag"]
        assert call(client, "GET", PATH, admin, headers={**admin["h"], "If-None-Match": etag}).status_code == 304
        assert settings.cache.get(KEY) == 15
        before = len(audit_rows(KEY))
        changed = call(client, "PATCH", PATH, admin, headers={**admin["h"], "If-Match": etag}, json={"values": {KEY: 5}})
        assert changed.status_code == 200 and value(changed.json(), KEY) == 5
        assert settings.cache.get(KEY) == 5 and changed.headers["etag"] != etag
        rows = audit_rows(KEY)
        assert len(rows) == before + 1 and rows[-1][0:2] == (admin["id"], "update")
        assert rows[-1][2]["setting_value"] == 15 and rows[-1][3]["setting_value"] == 5
        stale = call(client, "PATCH", PATH, admin, headers={**admin["h"], "If-Match": etag}, json={"values": {KEY: 6}})
        assert stale.status_code == 412 and len(audit_rows(KEY)) == len(rows)
        same = call(client, "PATCH", PATH, admin, json={"values": {KEY: 5}})
        assert same.status_code == 200 and len(audit_rows(KEY)) == len(rows)
        reset = call(client, "POST", PATH + "/reset", admin, json={"keys": [KEY]})
        assert reset.status_code == 200 and value(reset.json(), KEY) == 15 and settings.cache.get(KEY) == 15
        last = audit_rows(KEY)
        assert len(last) == len(rows) + 1 and last[-1][0] == admin["id"]
        assert last[-1][2]["setting_value"] == 5 and last[-1][3]["setting_value"] == 15
        assert call(client, "POST", PATH + "/reset", admin, json={"keys": [KEY]}).status_code == 200
        assert len(audit_rows(KEY)) == len(last)


def test_invalid_batch_is_atomic_and_unknown_keys_are_rejected(client, admin):
    with setting(KEY, 15), setting(OTHER, 24):
        before = (len(audit_rows(KEY)), len(audit_rows(OTHER)))
        for body in ({"values": {KEY: 5, OTHER: -1}}, {"values": {KEY: 61}}, {"values": {KEY: True}},
                     {"values": {"unknown": 5}}, {"values": {}}, {"values": {KEY: 5}, "surprise": 1}):
            assert call(client, "PATCH", PATH, admin, json=body).status_code == 422, body
        for body in ({"keys": [KEY, "unknown"]}, {"keys": [KEY, KEY]}, {"keys": []}, {"extra": True}, {},
                     {"keys": None}, {"all": False}, {"all": "true"}, {"all": 1}, {"all": True, "keys": [KEY]}):
            assert call(client, "POST", PATH + "/reset", admin, json=body).status_code == 422, body
        assert call(client, "POST", PATH + "/reset", admin).status_code == 422
        assert call(client, "POST", PATH + "/reset", admin, content=b"", headers=admin["h"]).status_code == 422
        result = call(client, "GET", PATH, admin).json()
        assert value(result, KEY) == 15 and value(result, OTHER) == 24
        assert (len(audit_rows(KEY)), len(audit_rows(OTHER))) == before


def test_reset_all_restores_default_values_and_other_keys_are_untouched(client, admin):
    original = {i["key"]: i["value"] for i in call(client, "GET", PATH, admin).json()["items"]}
    # Восстанавливаем все значения даже при ошибке теста; метаданные и аудит остаются общими.
    with ExitStack() as stack:
        for key, val in original.items():
            stack.enter_context(setting(key, val))
        assert call(client, "PATCH", PATH, admin, json={"values": {KEY: 6, OTHER: 48}}).status_code == 200
        reset = call(client, "POST", PATH + "/reset", admin, json={"all": True})
        assert reset.status_code == 200
        assert {i["key"]: i["value"] for i in reset.json()["items"]} == {
            key: settings.default_value(key) for key in settings.SPECS
        }


def test_concurrent_if_match_only_one_batch_commits(client, admin):
    with setting(KEY, 15):
        version = call(client, "GET", PATH, admin).headers["etag"]
        before = len(audit_rows(KEY))
        def send(number):
            return call(client, "PATCH", PATH, admin, headers={**admin["h"], "If-Match": version}, json={"values": {KEY: number}})
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(send, (5, 6)))
        assert sorted(r.status_code for r in responses) == [200, 412]
        assert len(audit_rows(KEY)) == before + 1
        assert value(call(client, "GET", PATH, admin).json(), KEY) in (5, 6)


def test_settings_are_whitelisted_and_unknown_secret_is_not_returned(client, admin):
    secret = "not-a-real-key-confidential-probe"
    r = call(client, "PATCH", PATH, admin, json={"values": {"api_key": secret}})
    assert r.status_code == 422 and secret not in r.text
    result = call(client, "GET", PATH, admin)
    assert result.status_code == 200 and secret not in result.text
    assert {item["key"] for item in result.json()["items"]} == set(settings.SPECS)
    assert {spec.kind for spec in settings.SPECS.values()} == {"int", "choice", "flags"}


def test_reset_confirmation_is_described_by_openapi(client):
    schema = client.get("/api/v1/openapi.json").json()
    operation = schema["paths"]["/api/v1/admin/settings/reset"]["post"]
    assert operation["requestBody"]["required"] is True
    choices = operation["requestBody"]["content"]["application/json"]["schema"]["anyOf"]
    refs = {c["$ref"].split("/")[-1] for c in choices}
    assert refs == {"ResetKeys", "ResetAll"}
    definitions = schema["components"]["schemas"]
    assert "keys" in definitions["ResetKeys"]["required"]
    assert "all" in definitions["ResetAll"]["required"]
    assert definitions["ResetAll"]["properties"]["all"]["const"] is True
