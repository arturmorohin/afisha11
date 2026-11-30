"""ПТ-26 / ВНЕ-02–03: 429, 500 и таймаут без внешней сети и реальных пауз."""
import os
import types
import uuid

import pytest
import requests
from sqlalchemy import text

from app.db import session
from app.integrations import http


class Clock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, delay):
        assert delay >= 0
        self.sleeps.append(delay)
        self.now += delay


@pytest.mark.parametrize('rate', [0.5, 2.0], ids=['rate-limited', 'retry-after'])
def test_pt26_429_500_timeout_logs_every_attempt(monkeypatch, rate):
    """Две частоты отдельно проявляют rate limit и Retry-After (поведение проекта)."""
    engine = session.make_engine(os.environ['AFISHA_TEST_DSN'])
    code = 'p' + uuid.uuid4().hex[:12]
    path = '/pt26/' + uuid.uuid4().hex
    clock = Clock()
    starts, timeouts, agents = [], [], []
    source_id = None
    http.reset()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, '_engine', engine)
            source_id = session.run_tx(lambda c: c.execute(text("""
                INSERT INTO api_source (code, name, base_url, auth_type, user_agent,
                                        timeout_sec, retry_count, retry_delay_ms,
                                        rate_limit_per_sec, cache_ttl_sec, is_enabled)
                VALUES (:code, 'PT26', 'https://example.test', 'none', 'PT26-test',
                        10, 2, 500, :rate, 0, true) RETURNING id
            """), {'code': code, 'rate': rate}).scalar_one())
            patch.setattr(http, 'time', types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))
            patch.setattr(http, 'gate', http.RateGate(clock=clock.monotonic))

            def transport(url, params, headers, timeout):
                starts.append(clock.now)
                timeouts.append(timeout)
                agents.append(headers.get('User-Agent'))
                if len(starts) == 1:
                    return http.TransportResponse(429, b'', {'retry-after': '1.5'})
                if len(starts) == 2:
                    return http.TransportResponse(500, b'', {})
                if len(starts) == 3:
                    # Виртуальная задержка превышает заданный таймаут, без ожидания.
                    clock.now += timeout + 0.125
                    raise http.TransportError('контролируемый таймаут')
                pytest.fail('превышено число попыток')

            http.configure(transport=transport, sleep=clock.sleep)
            with pytest.raises(http.ExternalApiError) as exc:
                http.fetch_json(code, path, use_cache=False, allow_stale=False)

            assert exc.value.status == 503 and exc.value.code == 'external_unavailable'
            assert len(starts) == 3  # один запрос и не более двух повторов
            assert timeouts == [10.0] * 3 and agents == ['PT26-test'] * 3
            # ВНЕ-02: базовая пауза и интервал частоты между всеми попытками.
            assert all(b - a >= max(0.5, 1.0 / rate) for a, b in zip(starts, starts[1:]))
            # Отдельно от ПТ: текущий контракт клиента учитывает Retry-After.
            assert starts[1] - starts[0] >= 1.5
            assert clock.sleeps and all(delay > 0 for delay in clock.sleeps)

            rows = session.read_tx(lambda c: c.execute(text("""
                SELECT request_url, http_method, http_status, duration_ms,
                       attempt, from_cache, error_message
                  FROM api_request_log WHERE api_source_id = :id ORDER BY id
            """), {'id': source_id}).fetchall())
            assert len(rows) == 3
            assert [r[2] for r in rows] == [429, 500, None]
            assert [r[4] for r in rows] == [1, 2, 3]
            assert all(r[0] == 'https://example.test' + path and r[1] == 'GET' for r in rows)
            assert all(r[3] is not None and r[3] >= 0 and r[5] is False and r[6] for r in rows)
            assert rows[2][3] >= 10_000
    finally:
        # Синтетический источник и его записи существуют лишь в расходной тестовой БД.
        try:
            if source_id is not None:
                with engine.begin() as conn:
                    conn.execute(text('DELETE FROM afisha.api_source WHERE id = :id'), {'id': source_id})
        finally:
            engine.dispose()
            http.reset()


def test_pt26_requests_timeout_is_passed_and_translated(monkeypatch):
    """Транспорт передаёт таймаут requests и преобразует исключение без живой сети."""
    calls = []

    class FakeSession:
        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            raise requests.Timeout('controlled')

    monkeypatch.setattr(http, '_requests_session', lambda: FakeSession())
    with pytest.raises(http.TransportError) as exc:
        http.requests_transport('https://example.test', {}, {'User-Agent': 'PT26-test'}, 10)
    assert exc.value.retryable
    assert len(calls) == 1
    assert calls[0][1]['timeout'] == (5.0, 10.0)
