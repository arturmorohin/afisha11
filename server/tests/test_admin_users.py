"""Администрирование: пользователи и роли (методы 99–110; АДМ-01, АДМ-02, РОЛ-03, РОЛ-06).

Что проверяется: доступ только администратору (гость 401, остальные 403) и ограничение по адресам; список с поиском, фильтрами,
сортировкой и страницами; карточка; правка данных с проверкой версии; блокировка, роль, сброс пароля, завершение сеансов,
удаление и восстановление — с проверкой того, что действие работает «по-настоящему» (токены, вход, доступ к методам), и что оно
записано в журнал аудита от имени администратора; правила самозащиты РОЛ-06; права ролей."""
import json
from contextlib import contextmanager
from dataclasses import replace

import pytest

from app.core import applog, security
from app.core.context import get_context, get_settings
from app.services import auth as auth_svc
from tests.conftest import API, call, db, scalar, uniq
from tests.helpers import errors_of


def login(client, user, password=None):
    return client.post(API + "/auth/login", json={"login": user["login"], "password": password or user["password"]})


def sql(query, *params):
    return db(lambda c: c.exec_driver_sql(query, params))


def row(query, *params):
    return sql(query, *params).fetchone()


def hdr(user, **extra):
    return {**user["h"], **extra}


def logs_text():
    parts = []
    for path in applog.log_files(get_settings().log_dir):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            parts.append(fh.read())
    return "\n".join(parts)


@pytest.fixture()
def admin(make_user):
    return make_user("admin")


def path_of(user, suffix=""):
    return "/admin/users/%d%s" % (user["id"], suffix)


def last_audit(entity_type, entity_id, action=None):
    query = "SELECT user_id, action, severity, old_values, new_values FROM audit_log WHERE entity_type = %s AND entity_id = %s"
    params = [entity_type, entity_id]
    if action:
        query += " AND action = %s"
        params.append(action)
    return row(query + " ORDER BY id DESC LIMIT 1", *params)


# ---------------------------------------------------------------- доступ

ADMIN_CALLS = [
    ("GET", "/admin/users", None),
    ("GET", "/admin/users/{id}", None),
    ("PATCH", "/admin/users/{id}", {"full_name": "Иван Иванов"}),
    ("POST", "/admin/users/{id}/block", None),
    ("POST", "/admin/users/{id}/unblock", None),
    ("PUT", "/admin/users/{id}/role", {"role": "moderator"}),
    ("POST", "/admin/users/{id}/reset-password", None),
    ("POST", "/admin/users/{id}/terminate-sessions", None),
    ("DELETE", "/admin/users/{id}", None),
    ("POST", "/admin/users/{id}/restore", None),
    ("GET", "/admin/roles", None),
    ("PUT", "/admin/roles/organizer/permissions", {"permissions": {}}),
]


def test_every_method_is_admin_only_and_a_refusal_changes_nothing(client, make_user):
    target = make_user()
    audits = scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'user_account' AND entity_id = %s", target["id"])
    for method, template, body in ADMIN_CALLS:
        assert call(client, method, template.format(id=target["id"]), None, json=body).status_code == 401, (method, template)
    for role in ("user", "organizer", "moderator"):
        person = make_user(role)
        for method, template, body in ADMIN_CALLS:
            r = call(client, method, template.format(id=target["id"]), person, json=body)
            assert r.status_code == 403, (role, method, template, r.text)
            assert r.json()["code"] == "forbidden"
    state = row("SELECT u.is_active, u.deleted_at, r.code, u.full_name FROM user_account u JOIN user_role r ON r.id = u.role_id WHERE u.id = %s",
                target["id"])
    assert tuple(state) == (True, None, "user", "Тест Пользователь")
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'user_account' AND entity_id = %s", target["id"]) == audits


def test_administrator_without_two_factor_cannot_use_the_section(client, make_user):
    admin = make_user("admin", two_factor=False)
    r = call(client, "GET", "/admin/users", admin)
    assert r.status_code == 403 and r.json()["code"] == "two_factor_setup_required"
    assert call(client, "GET", "/me", admin).status_code == 200            # настройка 2FA остаётся доступной


@pytest.fixture()
def admin_ips(client, monkeypatch):
    ctx = get_context()

    def setup(*networks, proxy=True):
        monkeypatch.setattr(ctx, "settings", replace(ctx.settings, admin_allowed_ips=list(networks), trust_proxy=proxy))
    return setup


def test_admin_section_is_limited_to_allowed_networks(client, make_user, admin_ips):
    admin = make_user("admin")
    admin_ips("10.0.0.0/8", "192.168.1.5/32")

    def get(user, forwarded=None, path="/admin/roles"):
        headers = dict(user["h"]) if user else {}
        if forwarded:
            headers["X-Forwarded-For"] = forwarded
        return call(client, "GET", path, headers=headers)

    assert get(admin, "10.1.2.3").status_code == 200
    assert get(admin, "192.168.1.5").status_code == 200
    assert get(admin, "203.0.113.9, 10.1.2.3").status_code == 200          # прокси дописал настоящий адрес — он в списке
    for outside in ("192.168.1.6", "203.0.113.9", "10.1.2.3, 203.0.113.9", "not-an-address"):
        r = get(admin, outside)
        assert r.status_code == 403 and r.json()["code"] == "ip_not_allowed", outside
    assert get(admin).status_code == 403                                    # заголовка нет: адрес соединения не из списка
    # проверка стоит раньше проверки токена: гость с чужого адреса не узнаёт даже, что нужен токен
    assert get(None, "203.0.113.9").status_code == 403
    assert get(None, "10.1.2.3").status_code == 401
    # остальные методы API ограничением не затронуты
    assert get(admin, "203.0.113.9", "/me").status_code == 200
    assert "203.0.113.9" in logs_text()                                     # отказ виден в журнале приложения


def test_without_a_list_every_address_is_accepted(client, make_user, admin_ips):
    admin = make_user("admin")
    admin_ips(proxy=True)
    assert call(client, "GET", "/admin/roles", headers=hdr(admin, **{"X-Forwarded-For": "203.0.113.9"})).status_code == 200


def test_proxy_header_is_ignored_when_proxy_is_not_trusted(client, make_user, admin_ips):
    admin = make_user("admin")
    admin_ips("10.0.0.0/8", proxy=False)
    r = call(client, "GET", "/admin/roles", headers=hdr(admin, **{"X-Forwarded-For": "10.1.2.3"}))
    assert r.status_code == 403 and r.json()["code"] == "ip_not_allowed"      # заголовок подделать легко — без доверия к прокси он не читается


# ---------------------------------------------------------------- список (99)

def test_list_search_filters_sort_and_pages(client, make_user, admin):
    tag = uniq("q")
    unique_name = "Зинаида " + tag
    plain = make_user(login=tag + "_u", full_name=unique_name)
    org = make_user("organizer", login=tag + "_o")
    mod = make_user("moderator", login=tag + "_m")
    blocked = make_user(login=tag + "_b")
    deleted = make_user(login=tag + "_d")
    assert call(client, "POST", path_of(blocked, "/block"), admin).status_code == 200
    assert call(client, "DELETE", path_of(deleted), admin).status_code == 204

    def ids(**params):
        r = call(client, "GET", "/admin/users", admin, params={"q": tag, "page_size": 50, **params})
        assert r.status_code == 200, r.text
        return [i["id"] for i in r.json()["items"]], r.json()

    everyone = [plain, org, mod, blocked, deleted]
    found, page = ids()
    assert sorted(found) == sorted(u["id"] for u in everyone) and page["total"] == 5
    assert found == sorted(found, reverse=True)                                  # по умолчанию новые первыми
    assert ids(role="organizer")[0] == [org["id"]]
    assert sorted(ids(role="organizer,moderator")[0]) == sorted([org["id"], mod["id"]])
    assert ids(status="blocked")[0] == [blocked["id"]]
    assert ids(status="deleted")[0] == [deleted["id"]]
    assert sorted(ids(status="active")[0]) == sorted([plain["id"], org["id"], mod["id"]])
    assert sorted(ids(status="blocked,deleted")[0]) == sorted([blocked["id"], deleted["id"]])
    assert ids(role="user", status="active")[0] == [plain["id"]]

    # поиск: по части логина, e-mail, имени и номеру; регистр не важен; служебные символы LIKE понимаются буквально
    assert ids(q=(tag + "_o").upper())[0] == [org["id"]]
    assert ids(q=tag + "_m@example")[0] == [mod["id"]]
    assert ids(q=unique_name.upper())[0] == [plain["id"]]
    assert ids(q=str(mod["id"]))[0].count(mod["id"]) == 1
    assert ids(q="%")[0] == [] and ids(q=tag[:-1] + "%")[0] == []                # % — обычный символ, а не «любая подстрока»
    assert ids(q="_" + tag[1:] + "_u")[0] == []                                  # _ — обычный символ, а не «любой символ»
    assert ids(q=tag + "_u")[0] == [plain["id"]]
    assert ids(q=tag + "_zzz")[0] == []

    # сортировка и страницы
    asc = ids(sort="login")[0]
    assert asc == [u["id"] for u in sorted(everyone, key=lambda u: u["login"])]
    assert ids(sort="-login")[0] == list(reversed(asc))
    first, meta = ids(sort="login", page_size=2)
    second, _ = ids(sort="login", page_size=2, page=2)
    assert (meta["total"], meta["pages"], len(first), len(second)) == (5, 3, 2, 2) and first + second == asc[:4]

    item = call(client, "GET", "/admin/users", admin, params={"q": plain["login"]}).json()["items"][0]
    assert item["role"] == {"code": "user", "name": "Пользователь"} and item["status"] == "active"
    assert {"phone", "city_id", "two_factor_enabled", "must_change_password", "last_login_at", "created_at", "deleted_at"} <= set(item)
    assert "password_hash" not in item and "two_factor_secret_enc" not in item
    short = call(client, "GET", "/admin/users", admin, params={"q": tag, "fields": "id,login"}).json()["items"]
    assert short and all(set(i) == {"id", "login"} for i in short)


def test_list_rejects_unknown_filters_and_sorts(client, admin):
    for params, field in (({"role": "boss"}, "role"), ({"status": "gone"}, "status"), ({"sort": "password_hash"}, "sort"),
                          ({"page": 0}, "page"), ({"page_size": 1000}, "page_size")):
        r = call(client, "GET", "/admin/users", admin, params=params)
        assert errors_of(r) and field in errors_of(r), params


# ---------------------------------------------------------------- карточка (100)

def test_card_has_details_sessions_and_history_without_secrets(client, make_user, admin):
    target = make_user(full_name="Иван Карточкин", phone="+79990001122")
    for _ in range(2):
        assert login(client, target).status_code == 200                    # к сеансу регистрации добавились два входа
    assert call(client, "PATCH", path_of(target), admin, json={"phone": "+79990003344"}).status_code == 200

    r = call(client, "GET", path_of(target), admin)
    assert r.status_code == 200, r.text
    card = r.json()
    assert r.headers["ETag"] == card["etag"]
    assert (card["login"], card["full_name"], card["phone"], card["status"]) == (target["login"], "Иван Карточкин", "+79990003344", "active")
    assert card["role"]["code"] == "user" and card["two_factor_enabled"] is False and card["must_change_password"] is False
    assert len(card["sessions"]) == 3 and all(s["expires_at"] and "refresh" not in json.dumps(s) for s in card["sessions"])
    assert "login" in {a["action"] for a in card["recent_actions"]}
    history = card["account_history"]
    assert history and history[0]["action"] == "update" and history[0]["user_login"] == admin["login"]
    assert history[0]["new_values"]["phone"] == "+79990003344" and history[0]["old_values"]["phone"] == "+79990001122"
    assert all(h["action"] not in ("login", "login_failed", "logout") for h in history)
    assert "$argon2" not in r.text and "two_factor_secret" not in r.text and "refresh_token_hash" not in r.text


def test_card_of_missing_user_and_bad_id(client, admin):
    assert call(client, "GET", "/admin/users/999999999", admin).status_code == 404
    assert call(client, "GET", "/admin/users/abc", admin).status_code == 422


# ---------------------------------------------------------------- правка данных (101)

def test_patch_changes_given_fields_checks_version_and_is_audited(client, make_user, admin):
    target = make_user(phone="+79991112233")
    path = path_of(target)
    etag = call(client, "GET", path, admin).headers["ETag"]
    new_mail = uniq("n") + "@example.com"
    r = call(client, "PATCH", path, admin, headers=hdr(admin, **{"If-Match": etag}),
             json={"full_name": "  Пётр   Сидоров ", "email": new_mail, "city_id": 2})
    assert r.status_code == 200, r.text
    card = r.json()
    assert (card["full_name"], card["email"], card["city_id"], card["phone"]) == ("Пётр Сидоров", new_mail, 2, "+79991112233")
    assert card["city_name"] and r.headers["ETag"] == card["etag"] and card["etag"] != etag
    user_id, action, severity, old, new = last_audit("user_account", target["id"], "update")
    assert user_id == admin["id"] and new["email"] == new_mail and old["email"] == target["email"]

    # версия устарела: изменение не применяется
    stale = call(client, "PATCH", path, admin, headers=hdr(admin, **{"If-Match": etag}), json={"full_name": "Иван Другой"})
    assert stale.status_code == 412
    assert scalar("SELECT full_name FROM user_account WHERE id = %s", target["id"]) == "Пётр Сидоров"

    # null очищает телефон и город; пустое тело ничего не меняет
    cleared = call(client, "PATCH", path, admin, json={"phone": None, "city_id": None}).json()
    assert cleared["phone"] is None and cleared["city_id"] is None and cleared["full_name"] == "Пётр Сидоров"
    assert call(client, "PATCH", path, admin, json={}).status_code == 200


def test_patch_validation_errors_come_together(client, make_user, admin):
    target = make_user()
    r = call(client, "PATCH", path_of(target), admin, json={"full_name": "Один", "email": "no-at-sign", "phone": "12"})
    errors = errors_of(r)
    assert set(errors) == {"full_name", "email", "phone"}
    assert errors_of(call(client, "PATCH", path_of(target), admin, json={"city_id": 999999}))["city_id"] == "Город не найден"
    for body in ({"full_name": None}, {"email": None}):
        assert errors_of(call(client, "PATCH", path_of(target), admin, json=body))
    # роль, статус и пароль этим методом не меняются
    for field, value in (("role_id", 1), ("is_active", False), ("password", "Hack12345"), ("deleted_at", "2026-01-01T00:00:00Z")):
        r = call(client, "PATCH", path_of(target), admin, json={field: value})
        assert errors_of(r)[field] == "Неизвестное поле", field
    assert row("SELECT is_active, deleted_at FROM user_account WHERE id = %s", target["id"]) == (True, None)


def test_patch_email_must_stay_unique_and_deleted_account_is_not_editable(client, make_user, admin):
    first, second = make_user(), make_user()
    r = call(client, "PATCH", path_of(second), admin, json={"email": first["email"].upper()})   # регистр не спасает
    assert r.status_code == 409 and r.json()["errors"][0]["field"] == "email"
    assert scalar("SELECT email FROM user_account WHERE id = %s", second["id"]) == second["email"]

    assert call(client, "DELETE", path_of(second), admin).status_code == 204
    r = call(client, "PATCH", path_of(second), admin, json={"full_name": "Иван Новый"})
    assert r.status_code == 409 and r.json()["code"] == "account_deleted"
    assert call(client, "PATCH", "/admin/users/999999999", admin, json={"full_name": "Иван Новый"}).status_code == 404


# ---------------------------------------------------------------- блокировка (102, 103)

def test_block_closes_tokens_and_login_and_unblock_reopens(client, make_user, admin):
    target = make_user()
    assert call(client, "GET", "/me", target).status_code == 200
    r = call(client, "POST", path_of(target, "/block"), admin)
    assert r.status_code == 200, r.text
    card = r.json()
    assert (card["status"], card["is_active"], card["sessions"]) == ("blocked", False, [])

    me = call(client, "GET", "/me", target)                                    # уже выданный токен перестал работать сразу
    assert me.status_code == 401 and me.json()["code"] == "session_ended"
    refused = login(client, target)
    assert refused.status_code == 403 and refused.json()["code"] == "UA040"
    again = client.post(API + "/auth/refresh", json={"refresh_token": target["refresh"]})
    assert again.status_code in (401, 403)
    assert scalar("SELECT count(*) FROM user_session WHERE user_id = %s AND revoked_reason = 'blocked_by_admin'", target["id"]) == 1

    user_id, action, severity, old, new = last_audit("user_account", target["id"], "update")
    assert (user_id, severity, new["is_active"], old["is_active"]) == (admin["id"], "security", False, True)
    audits = scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'user_account' AND entity_id = %s", target["id"])
    again_blocked = call(client, "POST", path_of(target, "/block"), admin)          # повтор: успех без изменений и без новой записи
    assert again_blocked.status_code == 200 and again_blocked.json()["status"] == "blocked"
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'user_account' AND entity_id = %s", target["id"]) == audits

    # блокировка входа после неудачных попыток снимается вместе с блокировкой учётной записи
    sql("UPDATE user_account SET failed_login_count = 3, locked_until = now() + interval '1 hour' WHERE id = %s", target["id"])
    r = call(client, "POST", path_of(target, "/unblock"), admin)
    assert r.status_code == 200 and r.json()["status"] == "active" and r.json()["locked_until"] is None
    assert r.json()["failed_login_count"] == 0
    assert login(client, target).status_code == 200
    assert call(client, "POST", path_of(target, "/unblock"), admin).status_code == 200      # повтор допустим


def test_block_and_unblock_of_missing_or_deleted_account(client, make_user, admin):
    assert call(client, "POST", "/admin/users/999999999/block", admin).status_code == 404
    assert call(client, "POST", "/admin/users/999999999/unblock", admin).status_code == 404
    gone = make_user()
    assert call(client, "DELETE", path_of(gone), admin).status_code == 204
    for action in ("block", "unblock"):
        r = call(client, "POST", path_of(gone, "/" + action), admin)
        assert r.status_code == 409 and r.json()["code"] == "account_deleted", action


# ---------------------------------------------------------------- роль (104)

def test_role_change_works_on_the_next_request_and_is_audited(client, make_user, admin):
    target = make_user()
    assert call(client, "GET", "/organizer/events", target).status_code == 403
    r = call(client, "PUT", path_of(target, "/role"), admin, json={"role": "organizer"})
    assert r.status_code == 200 and r.json()["role"] == {"code": "organizer", "name": "Организатор"}
    assert call(client, "GET", "/organizer/events", target).status_code == 200       # тот же токен, новая роль
    user_id, action, severity, old, new = last_audit("user_account", target["id"], "update")
    assert user_id == admin["id"] and severity == "security" and "role_id" in new and "role_id" in old

    audits = scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'user_account' AND entity_id = %s", target["id"])
    assert call(client, "PUT", path_of(target, "/role"), admin, json={"role": "organizer"}).status_code == 200   # та же роль
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'user_account' AND entity_id = %s", target["id"]) == audits

    back = call(client, "PUT", path_of(target, "/role"), admin, json={"role": "user"})
    assert back.status_code == 200 and call(client, "GET", "/organizer/events", target).status_code == 403


def test_role_change_rejects_wrong_roles(client, make_user, admin):
    target = make_user()
    assert errors_of(call(client, "PUT", path_of(target, "/role"), admin, json={"role": "guest"}))["role"] == "Эту роль назначить нельзя"
    assert errors_of(call(client, "PUT", path_of(target, "/role"), admin, json={"role": "boss"}))["role"] == "Роль не найдена"
    assert errors_of(call(client, "PUT", path_of(target, "/role"), admin, json={"role": "Boss!"}))["role"]
    assert errors_of(call(client, "PUT", path_of(target, "/role"), admin, json={}))["role"]
    assert call(client, "PUT", "/admin/users/999999999/role", admin, json={"role": "user"}).status_code == 404
    assert scalar("SELECT r.code FROM user_account u JOIN user_role r ON r.id = u.role_id WHERE u.id = %s", target["id"]) == "user"
    assert call(client, "DELETE", path_of(target), admin).status_code == 204
    r = call(client, "PUT", path_of(target, "/role"), admin, json={"role": "organizer"})
    assert r.status_code == 409 and r.json()["code"] == "account_deleted"


def test_new_administrator_must_connect_two_factor_first(client, make_user, admin):
    target = make_user()
    assert call(client, "PUT", path_of(target, "/role"), admin, json={"role": "admin"}).status_code == 200
    r = call(client, "GET", "/admin/users", target)
    assert r.status_code == 403 and r.json()["code"] == "two_factor_setup_required"
    assert call(client, "GET", "/me", target).status_code == 200


# ---------------------------------------------------------------- сброс пароля (105)

def test_reset_password_gives_a_temporary_password_once(client, make_user, admin):
    target = make_user()
    r = call(client, "POST", path_of(target, "/reset-password"), admin)
    assert r.status_code == 200, r.text
    out = r.json()
    temporary = out["temporary_password"]
    reset_hash = scalar("SELECT password_hash FROM user_account WHERE id = %s", target["id"])
    assert reset_hash.startswith("$argon2")
    assert out["must_change_password"] is True and out["sessions_closed"] == 1
    assert "no-store" in r.headers["Cache-Control"]
    assert security.password_problems(temporary) == []                         # проходит политику паролей

    assert call(client, "GET", "/me", target).status_code == 401              # старые сеансы завершены
    assert login(client, target).status_code == 401                            # старый пароль больше не подходит
    entered = login(client, target, temporary)
    assert entered.status_code == 200 and entered.json()["must_change_password"] is True
    temp_user = {**target, "h": {"Authorization": "Bearer " + entered.json()["access_token"]}}
    blocked = call(client, "GET", "/orders", temp_user)
    assert blocked.status_code == 403 and blocked.json()["code"] == "password_change_required"

    changed = call(client, "POST", "/auth/password", temp_user, json={"current_password": temporary, "new_password": "BrandNew12345"})
    assert changed.status_code in (200, 204), changed.text
    fresh = login(client, target, "BrandNew12345")
    assert fresh.status_code == 200 and fresh.json()["must_change_password"] is False

    # пароль есть только в ответе: ни в аудите, ни в журнале приложения, в базе — только хэш Argon2id
    assert scalar("SELECT count(*) FROM audit_log WHERE new_values::text LIKE %s OR old_values::text LIKE %s", "%" + temporary + "%",
                  "%" + temporary + "%") == 0
    assert temporary not in logs_text()
    password_hash = scalar("SELECT password_hash FROM user_account WHERE id = %s", target["id"])
    assert password_hash.startswith("$argon2")
    user_id, action, severity, old, new = row("SELECT user_id, action, severity, old_values, new_values FROM audit_log WHERE entity_type = 'user_account' "
                                              "AND entity_id = %s AND new_values ? 'password_hash' ORDER BY id LIMIT 1", target["id"])
    assert (user_id, severity) == (admin["id"], "security") and new["password_hash"] == "***изменено***"
    assert password_hash not in str(old) and password_hash not in str(new)
    assert reset_hash not in str(old) and reset_hash not in str(new)
    assert temporary not in str(old) and temporary not in str(new)


def test_every_reset_gives_a_new_password_and_edge_cases(client, make_user, admin):
    target = make_user()
    first = call(client, "POST", path_of(target, "/reset-password"), admin).json()["temporary_password"]
    second = call(client, "POST", path_of(target, "/reset-password"), admin).json()["temporary_password"]
    assert first != second
    assert login(client, target, first).status_code == 401 and login(client, target, second).status_code == 200
    assert call(client, "POST", "/admin/users/999999999/reset-password", admin).status_code == 404
    gone = make_user()
    assert call(client, "DELETE", path_of(gone), admin).status_code == 204
    r = call(client, "POST", path_of(gone, "/reset-password"), admin)
    assert r.status_code == 409 and r.json()["code"] == "account_deleted"


def test_reset_password_unlocks_a_locked_login(client, make_user, admin):
    target = make_user()
    sql("UPDATE user_account SET failed_login_count = 4, locked_until = now() + interval '1 hour' WHERE id = %s", target["id"])
    assert login(client, target).status_code == 423
    temporary = call(client, "POST", path_of(target, "/reset-password"), admin).json()["temporary_password"]
    assert login(client, target, temporary).status_code == 200


# ---------------------------------------------------------------- сеансы (106)

def test_terminate_sessions_closes_every_token_and_is_audited(client, make_user, admin):
    target = make_user()
    extra = [login(client, target).json() for _ in range(2)]
    r = call(client, "POST", path_of(target, "/terminate-sessions"), admin)
    assert r.status_code == 200 and r.json() == {"revoked": 3, "kept_current": False}
    for token in [target["access"]] + [e["access_token"] for e in extra]:
        assert call(client, "GET", "/me", headers={"Authorization": "Bearer " + token}).status_code == 401
    severity, new = row("SELECT severity, new_values FROM audit_log WHERE entity_type = 'user_session' AND action = 'logout' "
                        "AND user_id = %s AND new_values->>'user_id' = %s ORDER BY id DESC LIMIT 1", admin["id"], str(target["id"]))
    assert (severity, new["revoked"], new["by"]) == ("security", 3, "admin")
    assert call(client, "POST", path_of(target, "/terminate-sessions"), admin).json()["revoked"] == 0      # нечего завершать
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'user_session' AND action = 'logout' AND new_values->>'user_id' = %s",
                  str(target["id"])) == 1
    assert login(client, target).status_code == 200                           # вход после этого возможен
    assert call(client, "POST", "/admin/users/999999999/terminate-sessions", admin).status_code == 404


def test_administrator_ends_own_other_sessions_but_keeps_the_current_one(client, admin):
    other_session, _ = db(lambda c: auth_svc.create_session(c, admin["id"], "10.0.0.9", "Второй ноутбук", get_settings()))
    r = call(client, "POST", path_of(admin, "/terminate-sessions"), admin)
    assert r.status_code == 200 and r.json() == {"revoked": 1, "kept_current": True}
    assert call(client, "GET", "/me", admin).status_code == 200
    assert scalar("SELECT revoked_reason FROM user_session WHERE id = %s", other_session) == "terminated_by_admin"


# ---------------------------------------------------------------- удаление и восстановление (107, 108)

def test_soft_delete_then_restore(client, make_user, admin):
    target = make_user()
    r = call(client, "DELETE", path_of(target), admin)
    assert r.status_code == 204 and r.content == b""
    assert row("SELECT deleted_at IS NOT NULL, is_active FROM user_account WHERE id = %s", target["id"]) == (True, True)    # запись не стёрта
    assert call(client, "GET", "/me", target).status_code == 401              # сеансы завершены
    assert login(client, target).status_code == 401                            # вход закрыт, как для неизвестного логина
    assert scalar("SELECT revoked_reason FROM user_session WHERE user_id = %s", target["id"]) == "account_deleted"
    listed = call(client, "GET", "/admin/users", admin, params={"q": target["login"], "status": "deleted"}).json()["items"]
    assert [i["id"] for i in listed] == [target["id"]] and listed[0]["deleted_at"]
    assert call(client, "GET", path_of(target), admin).json()["status"] == "deleted"       # карточка удалённого доступна

    taken = client.post(API + "/auth/register", json={"login": target["login"], "email": uniq("x") + "@example.com",
                                                       "full_name": "Иван Двойник", "password": "Passw0rd123"})
    assert taken.status_code == 409                                            # логин остаётся занятым
    assert last_audit("user_account", target["id"], "delete")[2] == "warning"

    audits = scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'user_account' AND entity_id = %s", target["id"])
    assert call(client, "DELETE", path_of(target), admin).status_code == 204   # повтор: без изменений
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'user_account' AND entity_id = %s", target["id"]) == audits

    restored = call(client, "POST", path_of(target, "/restore"), admin)
    assert restored.status_code == 200 and restored.json()["status"] == "active" and restored.json()["deleted_at"] is None
    assert last_audit("user_account", target["id"], "restore")[0] == admin["id"]
    assert login(client, target).status_code == 200
    assert call(client, "POST", path_of(target, "/restore"), admin).status_code == 200       # не удалена: без изменений


def test_restore_keeps_a_blocked_account_blocked(client, make_user, admin):
    target = make_user()
    assert call(client, "POST", path_of(target, "/block"), admin).status_code == 200
    assert call(client, "DELETE", path_of(target), admin).status_code == 204
    assert call(client, "POST", path_of(target, "/restore"), admin).json()["status"] == "blocked"
    assert login(client, target).status_code == 403
    assert call(client, "DELETE", "/admin/users/999999999", admin).status_code == 404
    assert call(client, "POST", "/admin/users/999999999/restore", admin).status_code == 404


# ---------------------------------------------------------------- самозащита (РОЛ-06)

def test_administrator_cannot_harm_own_account(client, make_user, admin):
    for method, suffix, body in (("POST", "/block", None), ("PUT", "/role", {"role": "user"}), ("DELETE", "", None),
                                 ("POST", "/reset-password", None)):
        r = call(client, method, path_of(admin, suffix), admin, json=body)
        assert r.status_code == 403 and r.json()["code"] == "self_protection", (method, suffix, r.text)
    state = row("SELECT u.is_active, u.deleted_at, r.code, u.must_change_password FROM user_account u JOIN user_role r ON r.id = u.role_id "
                "WHERE u.id = %s", admin["id"])
    assert tuple(state) == (True, None, "admin", False)
    assert call(client, "GET", "/me", admin).status_code == 200
    # свои данные править и снимать блокировку (ничего не меняя) можно
    assert call(client, "PATCH", path_of(admin), admin, json={"city_id": 2}).status_code == 200
    assert call(client, "POST", path_of(admin, "/unblock"), admin).status_code == 200


def test_another_administrator_may_manage_an_administrator(client, make_user, admin):
    colleague = make_user("admin")
    assert call(client, "POST", path_of(colleague, "/block"), admin).status_code == 200
    assert call(client, "GET", "/me", colleague).status_code == 401
    assert call(client, "POST", path_of(colleague, "/unblock"), admin).status_code == 200
    assert call(client, "PUT", path_of(colleague, "/role"), admin, json={"role": "moderator"}).json()["role"]["code"] == "moderator"


# ---------------------------------------------------------------- роли (109, 110)

@contextmanager
def permissions_restored(code):
    before = scalar("SELECT permissions::text FROM user_role WHERE code = %s", code)
    try:
        yield
    finally:
        sql("UPDATE user_role SET permissions = CAST(%s AS jsonb) WHERE code = %s", before, code)


def test_roles_list(client, make_user, admin):
    r = call(client, "GET", "/admin/roles", admin)
    assert r.status_code == 200, r.text
    roles = {x["code"]: x for x in r.json()}
    assert {"guest", "user", "organizer", "moderator", "admin"} <= set(roles)
    assert roles["guest"]["is_assignable"] is False and roles["organizer"]["is_assignable"] is True
    assert roles["admin"]["users_count"] >= 1 and "*" in roles["admin"]["effective_permissions"]["all"]
    # Результат объединяет встроенный wildcard и явно записанные в БД права роли.
    assert set(roles["admin"]["permissions"]["all"]) <= set(roles["admin"]["effective_permissions"]["all"])
    assert "template" in roles["organizer"]["effective_permissions"] and isinstance(roles["moderator"]["permissions"], dict)
    assert roles["user"]["name"] == "Пользователь"
    before = roles["moderator"]["users_count"]
    make_user("moderator")
    assert {x["code"]: x for x in call(client, "GET", "/admin/roles", admin).json()}["moderator"]["users_count"] == before + 1


def test_permissions_extend_a_role_and_work_immediately(client, make_user, admin):
    moderator = make_user("moderator")
    with permissions_restored("moderator"):
        assert call(client, "GET", "/templates", moderator).status_code == 403
        r = call(client, "PUT", "/admin/roles/moderator/permissions", admin, json={"permissions": {"template": ["read"]}})
        assert r.status_code == 200, r.text
        assert r.json()["permissions"] == {"template": ["read"]}
        assert r.json()["effective_permissions"]["template"] == ["read"] and "moderation" in r.json()["effective_permissions"]
        assert call(client, "GET", "/templates", moderator).status_code == 200            # тот же токен, новые права
        assert call(client, "POST", "/templates", moderator, json={"name": "Шаблон прав", "template_type": "export",
                                                                   "entity_type": "event"}).status_code == 403
        user_id, action, severity, old, new = row(
            "SELECT user_id, action, severity, old_values, new_values FROM audit_log WHERE entity_type = 'user_role' AND action = 'update' "
            "ORDER BY id DESC LIMIT 1")
        assert user_id == admin["id"] and new["permissions"] == {"template": ["read"]}
        cleared = call(client, "PUT", "/admin/roles/moderator/permissions", admin, json={"permissions": {}})
        assert cleared.status_code == 200 and cleared.json()["permissions"] == {}
        assert call(client, "GET", "/templates", moderator).status_code == 403


def test_defaults_stay_in_force_when_database_permissions_are_empty(client, make_user, admin):
    organizer = make_user("organizer")
    with permissions_restored("organizer"):
        assert call(client, "PUT", "/admin/roles/organizer/permissions", admin, json={"permissions": {}}).status_code == 200
        assert call(client, "GET", "/templates", organizer).status_code == 200


def test_permissions_are_validated(client, admin):
    with permissions_restored("moderator"):
        before = scalar("SELECT permissions::text FROM user_role WHERE code = 'moderator'")
        for body in ({"permissions": {"event": ["fly"]}}, {"permissions": {"event": "read"}}, {"permissions": {"bad name!": ["read"]}},
                     {"permissions": {"all": ["*"]}}, {"permissions": []}, {}, {"permissions": {}, "extra": 1}):
            r = call(client, "PUT", "/admin/roles/moderator/permissions", admin, json=body)
            assert r.status_code == 422, (body, r.text)
        assert scalar("SELECT permissions::text FROM user_role WHERE code = 'moderator'") == before      # ошибочные тела ничего не записали
        assert call(client, "PUT", "/admin/roles/nobody/permissions", admin, json={"permissions": {}}).status_code == 404


def test_administrator_role_cannot_be_changed(client, admin):
    before = scalar("SELECT permissions::text FROM user_role WHERE code = 'admin'")
    r = call(client, "PUT", "/admin/roles/admin/permissions", admin, json={"permissions": {"event": ["read"]}})
    assert r.status_code == 403 and r.json()["code"] == "admin_role_protected"
    assert scalar("SELECT permissions::text FROM user_role WHERE code = 'admin'") == before
