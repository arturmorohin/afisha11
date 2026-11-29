"""Проверка отсутствия секретов в записях БД и сервиса при управлении 2FA."""
from dataclasses import replace

from app.core import security
from app.core.context import get_context
from tests.conftest import call, db, scalar


def test_2fa_changes_never_record_secret_or_token(client, make_user, monkeypatch):
    user = make_user()
    setup = call(client, "POST", "/me/2fa/setup", user)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    cipher = scalar("SELECT encode(two_factor_secret_enc, 'hex') FROM user_account WHERE id = %s", user["id"])
    refresh_hash = scalar("SELECT refresh_token_hash FROM user_session WHERE user_id = %s", user["id"])

    # Фиксированное время: два последовательных TOTP-шага без ожидания часов.
    now = [1795900000]
    verify = security.verify_totp
    monkeypatch.setattr(security, "verify_totp", lambda s, code, user_id=None: verify(s, code, user_id=user_id, moment=now[0]))
    enabled = call(client, "POST", "/me/2fa/enable", user, json={"code": security.totp_at(secret, now[0])})
    assert enabled.status_code == 204, enabled.text
    now[0] += 30
    disabled = call(client, "POST", "/me/2fa/disable", user,
                    json={"password": user["password"], "code": security.totp_at(secret, now[0])})
    assert disabled.status_code == 204, disabled.text

    records = db(lambda c: c.exec_driver_sql("""
        SELECT user_id, severity, old_values, new_values FROM audit_log
        WHERE entity_type = 'user_account' AND entity_id = %s ORDER BY id
    """, (user["id"],)).fetchall())
    trigger = [r for r in records if r[3] and r[3].get("two_factor_secret_enc") == "***изменено***"]
    service = [r for r in records if r[3] and r[3].get("two_factor") in ("enabled", "disabled")]
    assert len(trigger) == 1 and trigger[0][0] == user["id"] and trigger[0][1] == "security"
    assert [r[3]["two_factor"] for r in service] == ["enabled", "disabled"]
    assert all(r[0] == user["id"] and r[1] == "security" for r in service)
    for r in records:
        for sensitive in (secret, cipher, refresh_hash, user["refresh"], user["access"], user["password"]):
            assert sensitive not in str(r[2]) and sensitive not in str(r[3])


def test_trigger_and_service_audit_receive_same_actor_and_ip(client, admin, make_source, monkeypatch):
    source = make_source()
    ctx = get_context()
    monkeypatch.setattr(ctx, "settings", replace(ctx.settings, trust_proxy=True))
    response = call(client, "PATCH", "/admin/api-sources/%d" % source["id"], admin,
                    headers={**admin["h"], "X-Forwarded-For": "203.0.113.21"},
                    json={"auth_type": "api_key", "api_key": "audit-probe-value"})
    assert response.status_code == 200, response.text
    records = db(lambda c: c.exec_driver_sql("""
        SELECT user_id, host(ip_address), old_values, new_values FROM audit_log
        WHERE entity_type = 'api_source' AND entity_id = %s AND action = 'update' AND severity = 'security'
        ORDER BY id
    """, (source["id"],)).fetchall())
    assert len(records) == 2
    assert all(r[0] == admin["id"] and r[1] == "203.0.113.21" for r in records)
    assert [r[3].get("api_key_encrypted") for r in records] == ["***изменено***", None]
    assert [r[3].get("api_key_action") for r in records] == [None, "задан"]
    assert all("audit-probe-value" not in str(r[2:]) for r in records)
