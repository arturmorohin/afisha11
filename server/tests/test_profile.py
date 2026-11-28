"""Профиль: изменение личных данных и настроек (метод 14). Правила изменения вынесены в службу `services/profile.py`: их же
применяет офлайн-синхронизация, поэтому здесь они проверяются через обычный REST-метод."""
from tests.conftest import call
from tests.helpers import errors_of


def patch_me(client, user, **body):
    return call(client, "PATCH", "/me", user, json=body)


def test_only_the_sent_fields_change(client, make_user):
    user = make_user()
    r = patch_me(client, user, full_name="Новое Имя", phone="+79001234567")
    assert r.status_code == 200, r.text
    me = r.json()
    assert (me["full_name"], me["phone"]) == ("Новое Имя", "+79001234567") and me["email"] == user["email"]
    again = patch_me(client, user, locale="en").json()
    assert (again["full_name"], again["phone"], again["locale"]) == ("Новое Имя", "+79001234567", "en")       # прежние поля на месте


def test_notification_prefs_and_theme_are_merged_not_replaced(client, make_user):
    user = make_user()
    first = patch_me(client, user, notification_prefs={"order": False}, ui={"theme": "dark"}).json()
    assert first["notification_prefs"]["order"] is False and first["ui"]["theme"] == "dark"
    second = patch_me(client, user, notification_prefs={"review": False}).json()
    assert second["notification_prefs"]["order"] is False and second["notification_prefs"]["review"] is False
    assert second["ui"]["theme"] == "dark"                                                                      # тема осталась


def test_hotkeys_are_merged_and_duplicates_are_refused(client, make_user):
    user = make_user()
    saved = patch_me(client, user, ui={"hotkeys": {"search": "Ctrl+K"}}).json()
    assert saved["ui"]["hotkeys"]["search"] == "Ctrl+K" and saved["ui"]["hotkeys"]["save"] == "Ctrl+S"
    clash = patch_me(client, user, ui={"hotkeys": {"create": "Ctrl+K"}})                                       # Ctrl+K уже занято «поиском»
    assert "ui.hotkeys" in errors_of(clash)
    assert patch_me(client, user, ui={}).json()["ui"]["hotkeys"]["search"] == "Ctrl+K"                          # отказ ничего не испортил


def test_unknown_city_is_refused(client, make_user):
    user = make_user()
    assert "city_id" in errors_of(patch_me(client, user, city_id=99999999))
    assert patch_me(client, user, city_id=2).json()["city_id"] == 2
