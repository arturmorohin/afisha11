"""Граница адаптированного Swagger-стенда и штатного приложения; без БД/lifespan."""
import json
from pathlib import Path

from fastapi.testclient import TestClient
from pt53_pt54_nodb_check import app_and_client  # noqa: F401: pytest fixture


def test_stand_preserves_app_schema_auth_route_and_stock_docs(app_and_client, monkeypatch):
    from tools import swagger_wrapper

    app, original = app_and_client
    monkeypatch.setattr(swagger_wrapper, 'create_app', lambda: app)
    stand = TestClient(swagger_wrapper.create_stand_app())
    try:
        stock_html = original.get('/api/v1/docs')
        stand_html = stand.get('/api/v1/docs')
        assert stock_html.status_code == stand_html.status_code == 200
        assert 'https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js' in stock_html.text
        assert 'https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css' in stock_html.text
        assert '/__stand/swagger-ui-bundle.js' in stand_html.text
        assert '/__stand/swagger-ui.css' in stand_html.text
        assert 'cdn.jsdelivr.net' not in stand_html.text
        original_schema = original.get('/api/v1/openapi.json')
        stand_schema = stand.get('/api/v1/openapi.json')
        assert original_schema.status_code == stand_schema.status_code == 200
        assert original_schema.json() == stand_schema.json() == json.loads(
            (Path(__file__).resolve().parents[1] / 'openapi.json').read_text(encoding='utf8'))
        for name in ('swagger-ui-bundle.js', 'swagger-ui.css'):
            response = stand.get('/__stand/' + name)
            assert response.status_code == 200 and len(response.content) > 10000
        headers = {'X-Request-ID': 'swagger-wrapper-parity'}
        a = original.get('/api/v1/me', headers=headers)
        b = stand.get('/api/v1/me', headers=headers)
        assert a.status_code == b.status_code == 401
        assert a.headers['content-type'].split(';')[0] == b.headers['content-type'].split(';')[0] == 'application/problem+json'
        assert a.json() == b.json()
        assert a.headers['x-request-id'] == b.headers['x-request-id'] == headers['X-Request-ID']
    finally:
        stand.close()
