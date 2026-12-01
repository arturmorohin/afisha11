"""ПТ-53/54: адресная проверка схемы, примера из ТЗ и problem+json.

Только расходная БД: ошибки искусственно возникают через monkeypatch существующей
функции, без добавления диагностического HTTP-маршрута в приложение.
"""
import importlib.util
import io
import json
import logging
import os
import re
from pathlib import Path

from app.core.applog import JsonFormatter
from app.api import service
from tests.conftest import call, db

ROOT = Path(__file__).resolve().parents[2]


def _tz():
    spec = importlib.util.spec_from_file_location('pt53_tz_api', ROOT / 'tz/doc/tz_api.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _capture(*names):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    loggers = [logging.getLogger(name) for name in names]
    for logger in loggers:
        logger.addHandler(handler)
    return stream, handler, loggers


def _records(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def _shape(path):
    return re.sub(r'\{[^}]+\}', '{}', path.removeprefix('/api/v1'))


def test_pt53_docs_openapi_and_defined_paths(client, app):
    docs = client.get('/api/v1/docs')
    redoc = client.get('/api/v1/redoc')
    assert docs.status_code == redoc.status_code == 200
    assert '/api/v1/openapi.json' in docs.text and 'SwaggerUIBundle' in docs.text
    assert '/api/v1/openapi.json' in redoc.text and 'redoc' in redoc.text.lower()
    for path in ('/docs', '/redoc', '/openapi.json'):
        response = client.get(path, follow_redirects=False)
        assert response.is_redirect and response.headers['location'] == '/api/v1' + path
    response = client.get('/api/v1/openapi.json')
    assert response.status_code == 200
    schema = response.json()
    out = os.environ.get('AFISHA_OPENAPI_OUTPUT')
    if out:
        # Только синтетическая схема приложения, без строк БД и credentials.
        Path(out).write_text(json.dumps(schema, ensure_ascii=False, sort_keys=True, indent=2) + '\n', encoding='utf8')
    assert schema['openapi'].startswith('3.1.')
    actual = {(m.upper(), _shape(p)) for p, methods in schema['paths'].items()
              for m in methods if m.lower() in {'get', 'post', 'put', 'patch', 'delete'}}
    routes = {(method, _shape(route.path)) for route in app.routes for method in getattr(route, 'methods', set())}
    missing = []
    for number, ep in enumerate(_tz().EP, 1):
        available = routes if number == 6 else actual
        for path in ep['path'].split(','):
            if (ep['method'], _shape(path.strip())) not in available:
                missing.append((number, ep['method'], path.strip()))
    assert not missing, missing
    order = schema['paths']['/api/v1/orders']['post']
    assert '201' in order['responses'] and '409' in order['responses']
    assert schema['components']['schemas']['OrderItemIn']['properties']['ticket_type_id']['examples'] == [14]


def test_pt53_committed_openapi_snapshot_matches_generated(client):
    # SRS 5.6 требует сохранить openapi.json в репозитории, а не только отдавать URL.
    snapshot = ROOT / 'server/openapi.json'
    assert snapshot.is_file(), 'SRS 5.6: server/openapi.json отсутствует в репозитории'
    assert json.loads(snapshot.read_text(encoding='utf8')) == client.get('/api/v1/openapi.json').json()


def test_pt53_execute_order_example_from_spec(client, make_user, make_venue, make_event, make_ticket_type):
    owner, buyer = make_user('organizer'), make_user()
    venue = make_venue()
    event = make_event(owner['id'], venue['id'])
    one = make_ticket_type(event, 'Первый', price=1500, quantity_total=10)
    two = make_ticket_type(event, 'Второй', price=1500, quantity_total=10)
    example = next(e for e in _tz().EXAMPLES if e[0] == 'POST /orders')
    payload = json.loads(example[2])
    # Исходные ID 14/15 зависят от БД; состав и количества примера не изменяются.
    assert [x['quantity'] for x in payload['items']] == [2, 1]
    payload['items'][0]['ticket_type_id'] = one
    payload['items'][1]['ticket_type_id'] = two
    response = call(client, 'POST', '/orders', buyer, json=payload)
    assert response.status_code == 201
    result = response.json()
    assert result['status'] == 'new' and result['total_amount'] == '4500.00'
    assert result['order_number'].startswith('A11-') and result['expires_at']
    assert sorted(i['quantity'] for i in result['items']) == [1, 2]


def test_pt54_ua001_problem_and_log(client, make_user, make_venue, make_event, make_ticket_type):
    owner, buyer = make_user('organizer'), make_user()
    event = make_event(owner['id'], make_venue()['id'])
    ticket = make_ticket_type(event, 'Стандарт', quantity_total=5, quantity_available=4, max_per_order=6)
    rid = 'pt54-ua001-example'
    stream, handler, loggers = _capture('afisha.http')
    try:
        response = call(client, 'POST', '/orders', buyer,
                        headers={**buyer['h'], 'X-Request-ID': rid},
                        json={'items': [{'ticket_type_id': ticket, 'quantity': 5}]})
    finally:
        for logger in loggers:
            logger.removeHandler(handler)
    body = response.json()
    assert response.status_code == 409 and response.headers['content-type'].startswith('application/problem+json')
    assert body['type'] == 'https://afisha11.local/errors/UA001'
    assert body['title'] == 'Недостаточно билетов' and body['status'] == 409 and body['code'] == 'UA001'
    assert body['detail'] == 'Недостаточно билетов «Стандарт»: осталось 4'
    assert response.headers['X-Request-ID'] == body['request_id'] == rid
    assert any(r.get('request_id') == rid and r.get('status') == 409 for r in _records(stream))
    assert db(lambda c: c.exec_driver_sql('SELECT quantity_available FROM ticket_type WHERE id=%s', (ticket,)).scalar_one()) == 4


def test_pt54_unhandled_500_problem_and_log(client, monkeypatch):
    rid = 'pt54-injected-error'
    marker = 'synthetic_pt54_failure'
    def fail(_):
        raise RuntimeError(marker)
    monkeypatch.setattr(service, 'version_tuple', fail)
    monkeypatch.setattr(client._transport, 'raise_server_exceptions', False)
    stream, handler, loggers = _capture('afisha.http', 'afisha.errors')
    try:
        response = client.get('/api/v1/app/update?version=1.0', headers={'X-Request-ID': rid})
    finally:
        for logger in loggers:
            logger.removeHandler(handler)
    body = response.json()
    assert response.status_code == 500 and response.headers['content-type'].startswith('application/problem+json')
    assert body['type'] == 'https://afisha11.local/errors/internal_error'
    assert body['status'] == 500 and body['code'] == 'internal_error'
    assert body['title'] == 'Внутренняя ошибка сервера'
    assert body['detail'] == 'Произошла внутренняя ошибка; сообщите номер запроса администратору'
    assert marker not in response.text
    assert response.headers['X-Request-ID'] == body['request_id'] == rid
    records = _records(stream)
    assert any(r.get('request_id') == rid and r.get('status') == 500 for r in records)
    assert any(r.get('request_id') == rid and r.get('logger') == 'afisha.errors' for r in records)
