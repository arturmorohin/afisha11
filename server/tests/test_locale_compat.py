"""Поведенческая проверка кириллицы независимо от имени локали."""
import pytest

from app.api import service
from app.core.context import get_context
from app.db import session
from app.db.schema_check import CYRILLIC_LOCALE_ERROR, check_cyrillic_locale
from app.main import _startup_checks
from tests.conftest import call


def test_real_database_implements_cyrillic_casefold(client):
    assert session.run_tx(check_cyrillic_locale, readonly=True) is True
    response = call(client, 'GET', '/health/ready')
    assert response.status_code == 200 and response.json()['locale'] == 'ok'


def test_unsupported_locale_refuses_startup_before_migration(client, monkeypatch):
    ctx = get_context()
    monkeypatch.setattr('app.main.check_cyrillic_locale', lambda conn: False)
    with pytest.raises(RuntimeError, match='Локаль базы') as exc:
        _startup_checks(ctx.settings, ctx)
    assert 'кириллице' in str(exc.value)


def test_readiness_reports_unsupported_locale(client, monkeypatch):
    monkeypatch.setattr(service, 'check_cyrillic_locale', lambda conn: False)
    response = call(client, 'GET', '/health/ready')
    assert response.status_code == 503
    assert response.json()['locale'] == 'unsupported'
    assert response.json()['locale_error'] == CYRILLIC_LOCALE_ERROR


def test_readiness_fails_closed_when_locale_query_fails(client, monkeypatch):
    def fail(conn):
        raise RuntimeError('injected')
    monkeypatch.setattr(service, 'check_cyrillic_locale', fail)
    response = call(client, 'GET', '/health/ready')
    assert response.status_code == 503 and response.json()['locale'] == 'unavailable'
    assert response.json()['locale_error'] == 'Не удалось проверить локаль БД.'
