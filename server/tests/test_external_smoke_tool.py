"""Проверка инструмента smoke без сети; она не заменяет живые запросы."""
import importlib.util
from pathlib import Path
import ssl

import pytest

path = Path(__file__).resolve().parents[1] / 'tools' / 'smoke_external_apis.py'
spec = importlib.util.spec_from_file_location('external_smoke_tool', path)
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


def test_contact_must_not_be_demo_or_contain_headers():
    assert smoke.valid_contact('person@project.test')
    assert not smoke.valid_contact('demo@example.com')
    assert not smoke.valid_contact('person@project.test\r\nAuthorization: secret')


def test_live_bridge_limits_calls_and_validates_certificates(monkeypatch):
    seen = []
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, n): return b'[]'
    class Opener:
        def open(self, request, timeout):
            seen.append((request, timeout))
            return Response()
    def fake_build(*handlers):
        https = next(h for h in handlers if hasattr(h, '_context'))
        assert https._context.verify_mode == ssl.CERT_REQUIRED and https._context.check_hostname
        assert any(isinstance(h, smoke.NoRedirect) for h in handlers)
        return Opener()
    monkeypatch.setattr(smoke, 'build_opener', fake_build)
    fetch = smoke.bridge('person@project.test')
    response = fetch('nominatim', '/search', {'q': 'Москва', 'format': 'jsonv2'})
    assert response.data == [] and not response.from_cache
    request, timeout = seen[0]
    assert request.full_url.startswith('https://nominatim.openstreetmap.org/search?')
    assert 'person@project.test' in request.get_header('User-agent') and timeout == 15
    with pytest.raises(RuntimeError):
        fetch('nominatim', '/search', {})
    with pytest.raises(RuntimeError):
        fetch('unknown', '/search', {})
    assert len(seen) == 1
