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


def test_optional_403_diagnostics_one_call_and_bounded_redacted(capsys, monkeypatch):
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError
    headers = Message()
    headers['Content-Type'] = 'text/plain'
    headers['Retry-After'] = '120'
    headers['Set-Cookie'] = 'secret-cookie-value'
    calls = []
    class Opener:
        def open(self, request, timeout):
            calls.append(request)
            body = b'Forbidden person@project.test token=secret-value {"token":"json-secret"} 192.168.1.5 ' + b'x' * 3000
            raise HTTPError(request.full_url, 403, 'Forbidden', headers, BytesIO(body))
    monkeypatch.setattr(smoke, 'build_opener', lambda *a: Opener())
    fetch = smoke.bridge('person@project.test', diagnose_403=True)
    with pytest.raises(HTTPError) as err:
        fetch('kudago', '/event-categories/', {'lang': 'ru'})
    assert err.value.code == 403 and len(calls) == 1
    output = capsys.readouterr().out
    assert 'https://kudago.com/public-api/v1.4/event-categories/?lang=ru' in output
    assert 'Content-Type: text/plain' in output and 'Retry-After: 120' in output and 'Forbidden' not in output
    assert 'person@project.test' not in output and 'secret-value' not in output and 'json-secret' not in output
    assert 'secret-cookie-value' not in output and '192.168.1.5' not in output
    assert len(output) < 1500 and 'тело ответа не выводятся' in output
    with pytest.raises(RuntimeError):
        fetch('kudago', '/event-categories/', {})
    assert len(calls) == 1


def test_diagnostics_do_not_print_unknown_url_query(capsys):
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError
    from urllib.request import Request
    url = 'https://kudago.com/public-api/v1.4/event-categories/?apikey=private-key'
    exc = HTTPError(url, 403, 'Forbidden', Message(), BytesIO(b'Forbidden'))
    smoke.diagnostic_403(exc, Request(url), 'person@project.test')
    output = capsys.readouterr().out
    assert 'URL скрыт' in output and 'private-key' not in output


def test_category_request_uses_only_documented_legacy_parameter(monkeypatch):
    seen = []
    def fetch(source, path, params, **kwargs):
        seen.append((source, path, params))
        return smoke.ApiResult(data=[{'slug': 'concert'}], source=source)
    monkeypatch.setattr(smoke.kudago, 'fetch_json', fetch)
    assert smoke.kudago.categories(use_cache=False) == [{'slug': 'concert'}]
    assert seen == [('kudago', '/event-categories/', {'lang': 'ru'})]


def test_diagnostics_off_by_default_and_malicious_headers_omitted(capsys, monkeypatch):
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError
    headers = Message()
    headers['Content-Type'] = 'private-secret'
    headers['Retry-After'] = 'secret-after'
    headers['X-Request-ID'] = 'private-id'
    headers['Server'] = 'internal-secret'
    reads = []
    class Body(BytesIO):
        def read(self, *args):
            reads.append(args)
            return super().read(*args)
    class Opener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 403, 'private-reason', headers, Body(b'private-body'))
    monkeypatch.setattr(smoke, 'build_opener', lambda *a: Opener())
    with pytest.raises(HTTPError):
        smoke.bridge('person@project.test')('kudago', '/event-categories/', {'lang': 'ru'})
    assert capsys.readouterr().out == ''
    with pytest.raises(HTTPError):
        smoke.bridge('person@project.test', True)('kudago', '/event-categories/', {'lang': 'ru'})
    output = capsys.readouterr().out
    assert all(x not in output for x in ('private-secret', 'secret-after', 'private-id', 'internal-secret', 'private-body', 'private-reason'))
    assert not reads
