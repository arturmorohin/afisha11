import threading
from types import SimpleNamespace
import pytest
import requests
from client.app.api import ApiClient, Problem, server_url
from client.app.formatting import moment, price, source_text
from client.app.validation import register_errors, password_error


class Vault:
    def __init__(self): self.value = None
    def load(self): return self.value
    def save(self, value): self.value = value.copy(); return True
    def clear(self): self.value = None


class Reply:
    def __init__(self, status, data=None, headers=None): self.status_code, self.data, self.headers = status, data, headers or {}
    def json(self): return self.data


class Transport:
    def __init__(self, replies): self.replies, self.calls = list(replies), []
    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        result = self.replies.pop(0)
        if isinstance(result, Exception): raise result
        return result


def pair(access='a', refresh='r'):
    return {'access_token': access, 'refresh_token': refresh, 'user': {'id': 1, 'role': 'user'}}


def test_https_only():
    for url in ('http://example.test', 'https://user:pass@example.test', 'https://example.test/path', 'https://example.test?x=1'):
        with pytest.raises(ValueError): server_url(url)
    assert server_url('https://example.test:8443/') == 'https://example.test:8443'
    with pytest.raises(ValueError): ApiClient('https://example.test', ca_bundle=False)


def test_errors_and_timeout_are_safe():
    transport = Transport([Reply(422, {'title': 'Ошибка', 'detail': 'Проверьте', 'errors': [{'field': 'email', 'message': 'Неверно'}]}, {'X-Request-ID': 'req1'}), requests.Timeout('sensitive')])
    api = ApiClient('https://example.test', vault=Vault(), transport=transport)
    with pytest.raises(Problem) as caught: api.request('POST', '/x')
    assert caught.value.status == 422 and caught.value.fields == {'email': 'Неверно'} and caught.value.request_id == 'req1'
    with pytest.raises(Problem) as caught: api.request('GET', '/x')
    assert 'sensitive' not in str(caught.value)
    assert transport.calls[0][2]['timeout'] == (3.05, 12) and transport.calls[0][2]['verify'] is True
    assert transport.calls[0][2]['allow_redirects'] is False


def test_refresh_rotates_once_and_retries_request():
    v = Vault(); t = Transport([Reply(401, {}), Reply(200, pair('new-a', 'new-r')), Reply(200, {'ok': True})])
    api = ApiClient('https://example.test', vault=v, transport=t); api.tokens = pair()
    assert api.request('GET', '/me', authenticated=True) == {'ok': True}
    assert v.value['refresh_token'] == 'new-r'
    assert t.calls[1][1].endswith('/auth/refresh') and t.calls[2][2]['headers']['Authorization'] == 'Bearer new-a'


def test_uncertain_refresh_clears_one_time_token():
    v = Vault(); v.value = pair(); t = Transport([requests.Timeout('hidden')])
    api = ApiClient('https://example.test', vault=v, transport=t)
    with pytest.raises(Problem): api.restore()
    assert api.tokens is None and v.value is None


def test_401_403_500_and_logout():
    v = Vault(); t = Transport([Reply(401, {'detail': 'Неверный пароль'}), Reply(403, {'detail': 'Доступ запрещён'}), Reply(500, {}), Reply(204)])
    api = ApiClient('https://example.test', vault=v, transport=t)
    with pytest.raises(Problem) as p: api.login('user', 'wrong')
    assert p.value.status == 401
    with pytest.raises(Problem) as p: api.request('GET', '/restricted')
    assert p.value.status == 403
    with pytest.raises(Problem) as p: api.request('GET', '/error')
    assert p.value.status == 500
    api.tokens = pair(); v.value = pair(); api.logout()
    assert api.tokens is None and v.value is None


def test_formats_and_validation():
    assert 'UTC+0300' in moment('2026-10-01T12:00:00+00:00', 'Europe/Moscow')
    assert moment(None) == 'Неизвестно' and price(None, None) == 'Цена не указана'
    assert price('10.00', '20.00') == '10.00–20.00 ₽'
    assert 'неизвестно' in source_text({'name': 'Источник', 'fetched_at': None, 'stale': None})
    assert password_error('Пароль123') == ''
    assert not register_errors({'login':'user_1','email':'a@example.test','full_name':'Имя Фамилия','password':'Пароль123'})
    assert set(register_errors({'login':'!','email':'x','full_name':'x','password':'x'})) == {'login','email','full_name','password'}


def test_vault_never_uses_unrecognised_or_plaintext_backend(monkeypatch):
    from client.app.api import Vault
    class Plain:
        priority = 1
    calls = []
    monkeypatch.setattr('client.app.api.keyring.get_keyring', lambda: Plain())
    monkeypatch.setattr('client.app.api.keyring.set_password', lambda *args: calls.append(args))
    vault = Vault('https://example.test')
    assert vault.available is False and vault.save(pair()) is False and not calls


def test_logout_surfaces_keyring_delete_failure():
    class FailingVault(Vault):
        def clear(self): return False
    api = ApiClient('https://example.test', vault=FailingVault(), transport=Transport([Reply(204)]))
    api.tokens = pair()
    with pytest.raises(Problem) as caught:
        api.logout()
    assert api.tokens is None and 'хранилищ' in caught.value.detail
