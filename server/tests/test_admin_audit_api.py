"""АДМ-07: защищённое чтение и экспорт журнала, фильтры и маскирование."""
import json
from dataclasses import replace

from app.core.context import get_context
from app.services import audit
from tests.conftest import call, db, uniq
from tests.helpers import setting
from tests.test_export import fetch


def test_audit_filters_pagination_boundaries_and_errors(client, admin, make_user):
    actor = make_user()
    entity = uniq("audit_")
    def insert(c):
        ids = []
        for moment, action in (("2026-11-28 20:59:59.999999+00", "insert"), ("2026-11-28 21:00:00+00", "update")):
            ids.append(c.exec_driver_sql("""INSERT INTO audit_log (user_id, action, entity_type, entity_id, severity, created_at,
                old_values, new_values) VALUES (%s, %s, %s, 1, 'security', %s, CAST(%s AS jsonb), CAST(%s AS jsonb)) RETURNING id""",
                (actor["id"], action, entity, moment, json.dumps({"password_hash": "bad-hash"}),
                 json.dumps({"nested": [{"Refresh_Token_Hash": "bad-refresh"}, {"apikey": "bad-api-key"}]}))).fetchone()[0])
        return ids
    ids = db(insert)
    query = {"user_id": actor["id"], "entity_type": entity, "severity": "security", "sort": "id", "page_size": 1}
    first = call(client, "GET", "/admin/audit", admin, params=query)
    second = call(client, "GET", "/admin/audit", admin, params={**query, "page": 2})
    assert first.status_code == second.status_code == 200
    assert (first.json()["total"], first.json()["pages"]) == (2, 2)
    assert [first.json()["items"][0]["id"], second.json()["items"][0]["id"]] == ids
    assert first.json()["items"][0]["old_values"]["password_hash"] == "***"
    assert first.json()["items"][0]["new_values"]["nested"] == [{"Refresh_Token_Hash": "***"}, {"apikey": "***"}]
    for response in (first, second):
        assert all(v not in response.text for v in ("bad-hash", "bad-refresh", "bad-api-key"))
    assert [x["id"] for x in call(client, "GET", "/admin/audit", admin,
        params={**query, "date_to": "2026-11-28", "page_size": 10}).json()["items"]] == ids[:1]
    assert [x["id"] for x in call(client, "GET", "/admin/audit", admin,
        params={**query, "date_from": "2026-11-29", "action": "update", "page_size": 10}).json()["items"]] == ids[1:]
    for bad in ({"date_from": "bad"}, {"date_from": "2026-12-02", "date_to": "2026-12-01"},
                {"action": "not-real"}, {"severity": "bad"}, {"user_id": 0}, {"sort": "id;drop table audit_log"}, {"page_size": 101}):
        assert call(client, "GET", "/admin/audit", admin, params=bad).status_code == 422, bad


def test_audit_access_is_admin_only_and_network_limited(client, make_user, admin, monkeypatch):
    path = "/admin/audit"
    assert call(client, "GET", path).status_code == 401
    for role in ("user", "organizer", "moderator"):
        assert call(client, "GET", path, make_user(role)).status_code == 403
    assert call(client, "GET", path, make_user("admin", two_factor=False)).json()["code"] == "two_factor_setup_required"
    ctx = get_context()
    monkeypatch.setattr(ctx, "settings", replace(ctx.settings, trust_proxy=True, admin_allowed_ips=["10.0.0.0/8"]))
    denied = call(client, "GET", path, admin, headers={**admin["h"], "X-Forwarded-For": "203.0.113.25"})
    assert denied.status_code == 403 and denied.json()["code"] == "ip_not_allowed"


def test_unknown_setting_secret_is_masked_in_audit_and_export(client, admin):
    secret = "secret-value-never-exported-unique"
    with setting("custom_secret", secret):
        rows = db(lambda c: c.exec_driver_sql("""SELECT id FROM audit_log WHERE entity_type = 'app_setting'
                    AND entity_id = (SELECT id FROM app_setting WHERE setting_key = 'custom_secret') ORDER BY id DESC LIMIT 1""").fetchall())
        [audit_id] = [r[0] for r in rows]
        page = call(client, "GET", "/admin/audit", admin, params={"entity_type": "app_setting", "sort": "-id", "page_size": 100})
        record = next(item for item in page.json()["items"] if item["id"] == audit_id)
        assert secret not in json.dumps(record) and record["new_values"]["setting_value"] == "***"
        _, response = fetch(client, admin, {"entity_type": "audit_log", "format": "json", "columns": ["new_values"], "ids": [audit_id]})
        [row] = response.json()
        assert secret not in response.text and row["new_values"]["setting_value"] == "***"
        preview = call(client, "POST", "/export/jobs", admin, json={"entity_type": "audit_log", "format": "json",
                       "columns": ["new_values"], "ids": [audit_id], "preview": True})
        assert preview.status_code == 200 and secret not in preview.text and "***" in preview.text


def test_service_audit_cleans_known_secrets_recursively():
    value = {"outer": [{"PASSWORD": "one", "refresh_token_hash": "two"}, {"safe": "yes"}]}
    assert audit.clean(value) == {"outer": [{"PASSWORD": "***", "refresh_token_hash": "***"}, {"safe": "yes"}]}
    assert value["outer"][0]["PASSWORD"] == "one"


def test_known_setting_values_visible_but_invalid_stored_value_masked(client, admin):
    key = "order_reservation_minutes"
    with setting(key, 15):
        with setting(key, 5):
            r = call(client, "GET", "/admin/audit", admin, params={"entity_type": "app_setting", "sort": "-id", "page_size": 100})
            assert r.status_code == 200
            item = next(x for x in r.json()["items"] if x["entity_id"] == db(lambda c: c.exec_driver_sql(
                "SELECT id FROM app_setting WHERE setting_key = %s", (key,)).fetchone()[0]))
            assert (item["old_values"]["setting_value"], item["new_values"]["setting_value"]) == (15, 5)
        probe = "secret-in-invalid-legacy-value"
        with setting(key, probe):
            r = call(client, "GET", "/admin/audit", admin, params={"entity_type": "app_setting", "sort": "-id", "page_size": 100})
            record = r.json()["items"][0]
            assert record["new_values"]["setting_value"] == "***" and probe not in r.text
            _, response = fetch(client, admin, {"entity_type": "audit_log", "format": "json", "columns": ["old_values", "new_values"], "ids": [record["id"]]})
            [row] = response.json()
            assert row["old_values"]["setting_value"] == 15 and row["new_values"]["setting_value"] == "***"
            assert probe not in response.text
