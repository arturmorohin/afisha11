"""Номер ответа и журнала совпадает без исключений для маскирования секретов."""
import io
import json
import logging
from types import SimpleNamespace

import pytest

from app.core import applog, log_access, middleware


@pytest.mark.parametrize('incoming,bad_generated', [
    (None, True),
    ('abc1234567890123def0123456789abc', False),
    ('4111111111111111', False),
])
def test_request_id_is_safe_and_correlates_response_error_and_log(client, monkeypatch, incoming, bad_generated):
    # Первый UUID содержит длинную последовательность цифр и будет замаскирован.
    unsafe = 'abc1234567890123def0123456789abc'
    safe = 'abacabadabacabadabacabadabacabad'
    generated = iter(([unsafe] if bad_generated else []) + [safe])
    monkeypatch.setattr(middleware.uuid, 'uuid4', lambda: SimpleNamespace(hex=next(generated)))
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(applog.JsonFormatter())
    logger = logging.getLogger('afisha.http')
    logger.addHandler(handler)
    try:
        headers = {'X-Request-ID': incoming} if incoming is not None else {}
        r = client.get('/api/v1/templates', headers=headers)  # 401, problem+json
    finally:
        logger.removeHandler(handler)
    assert r.status_code == 401
    assert r.headers['X-Request-ID'] == safe == r.json()['request_id']
    record = json.loads(stream.getvalue())
    assert record['request_id'] == safe
    assert log_access._record(stream.getvalue().encode())['request_id'] == safe
    assert '4111111111111111' not in stream.getvalue()


def test_safe_supplied_request_id_is_retained(client):
    safe = 'my-request-id-abc'
    response = client.get('/api/v1/templates', headers={'X-Request-ID': safe})
    assert response.status_code == 401
    assert response.headers['X-Request-ID'] == response.json()['request_id'] == safe
