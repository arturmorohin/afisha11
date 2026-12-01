"""Реальный FastAPI/Starlette TestClient без lifespan и подключения к PostgreSQL.

Это только HTTP-проверки документации, синтетического 500 и корреляции 401.
UA001, создание заказа, запуск lifespan и проверка БД требуют настоящего стенда.
Запуск из корня: python -m pytest -q server/tools/pt53_pt54_nodb_check.py
"""
import os
from pathlib import Path
import sys

import pytest
from fastapi.testclient import TestClient

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
os.environ['AFISHA_NO_AUTOAPP'] = '1'
# Только для импорта общих тестовых функций; это не работающая БД.
os.environ['AFISHA_TEST_DSN'] = 'postgresql+psycopg://unused@/unused?host=/nonexistent'

from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from tests import test_pt53_pt54_acceptance as acceptance  # noqa: E402
from tests import test_request_id_logging as request_tests  # noqa: E402


@pytest.fixture
def app_and_client(tmp_path):
    settings = Settings(db_dsn='postgresql+psycopg://unused@/unused?host=/nonexistent',
                        secret_key='synthetic-secret', jwt_secret='synthetic-jwt-secret',
                        log_dir=str(tmp_path), scheduler_enabled=False,
                        rate_limit_per_min=0, auth_rate_limit_per_min=0)
    app = create_app(settings)
    # Без context manager lifespan намеренно не запускается; TestClient реально обрабатывает HTTP/ASGI.
    client = TestClient(app)
    try:
        yield app, client
    finally:
        client.close()


def test_docs_and_spec_routes(app_and_client):
    app, client = app_and_client
    acceptance.test_pt53_docs_openapi_and_defined_paths(client, app)


def test_snapshot_matches_http_schema(app_and_client):
    _, client = app_and_client
    acceptance.test_pt53_committed_openapi_snapshot_matches_generated(client)


def test_injected_internal_error_and_logs(app_and_client, monkeypatch):
    _, client = app_and_client
    acceptance.test_pt54_unhandled_500_problem_and_log(client, monkeypatch)


@pytest.mark.parametrize('incoming,bad_generated', [(None, True), ('abc1234567890123def0123456789abc', False),
                                                     ('4111111111111111', False)])
def test_request_id_401_and_log(app_and_client, monkeypatch, incoming, bad_generated):
    _, client = app_and_client
    request_tests.test_request_id_is_safe_and_correlates_response_error_and_log(client, monkeypatch, incoming, bad_generated)


def test_supplied_safe_request_id_401(app_and_client):
    _, client = app_and_client
    request_tests.test_safe_supplied_request_id_is_retained(client)
