"""Общие помощники тестов администрирования внешних источников и кеша (фикстуры admin, net, make_source — в conftest.py)."""
from app.core import applog
from app.core.context import get_settings
from tests.conftest import db

KEY = "sk-test-" + "0123456789abcdef"


def sql(query, *params):
    return db(lambda c: c.exec_driver_sql(query, params))


def row(query, *params):
    return sql(query, *params).fetchone()


def logs_text():
    parts = []
    for path in applog.log_files(get_settings().log_dir):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            parts.append(fh.read())
    return "\n".join(parts)


def all_keys(value):
    """Имена всех полей JSON любой вложенности."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in all_keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in all_keys(v)}
    return set()


def audit_rows(source_id, action=None):
    query = "SELECT user_id, action, severity, old_values, new_values FROM audit_log WHERE entity_type = 'api_source' AND entity_id = %s"
    params = [source_id]
    if action:
        query += " AND action = %s"
        params.append(action)
    return sql(query + " ORDER BY id", *params).fetchall()
