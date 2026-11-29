"""Изоляция временных настроек в тестовой БД."""
import json

import pytest

from tests.conftest import db, uniq
from tests.helpers import setting


def current(key):
    return db(lambda c: c.exec_driver_sql(
        "SELECT setting_value FROM app_setting WHERE setting_key = %s", (key,),
    ).fetchone())


def test_setting_restores_existing_value_after_nested_context_and_exception(client):
    key = uniq("test_setting_")
    db(lambda c: c.exec_driver_sql(
        "INSERT INTO app_setting (setting_key, setting_value) VALUES (%s, CAST(%s AS jsonb))",
        (key, json.dumps({"initial": 7})),
    ))
    try:
        with pytest.raises(RuntimeError, match="test failure"):
            with setting(key, 12):
                assert current(key)[0] == 12
                with setting(key, 14):
                    assert current(key)[0] == 14
                assert current(key)[0] == 12
                raise RuntimeError("test failure")
        assert current(key)[0] == {"initial": 7}
    finally:
        db(lambda c: c.exec_driver_sql("DELETE FROM app_setting WHERE setting_key = %s", (key,)))


def test_setting_removes_only_a_new_temporary_value(client):
    key = uniq("test_setting_")
    assert current(key) is None
    with setting(key, 5):
        assert current(key)[0] == 5
    assert current(key) is None
