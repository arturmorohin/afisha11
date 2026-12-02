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


def test_mutation_does_not_retry_after_refresh():
    v = Vault()
    t = Transport([Reply(401, {}), Reply(200, pair('new-a', 'new-r'))])
    api = ApiClient('https://example.test', vault=v, transport=t)
    api.tokens = pair()
    with pytest.raises(Problem) as caught:
        api.request('POST', '/auth/password', payload={'current_password': 'old', 'new_password': 'new'}, authenticated=True)
    assert caught.value.code == 'manual_retry_required'
    assert len(t.calls) == 2 and t.calls[1][1].endswith('/auth/refresh')
    assert api.tokens['access_token'] == 'new-a'


def test_problem_cannot_echo_password_tokens_and_totp():
    supplied = {'password': 'secret-sample-unique', 'code': '328173'}
    t = Transport([Reply(422, {'title': 'secret-sample-unique', 'detail': 'secret-sample-unique 328173',
                               'request_id': '328173', 'errors': [{'field': 'password', 'message': 'secret-sample-unique'}]})])
    api = ApiClient('https://example.test', vault=Vault(), transport=t)
    with pytest.raises(Problem) as caught:
        api.request('POST', '/x', payload=supplied)
    result = repr(caught.value) + str(caught.value) + str(caught.value.fields)
    assert 'secret-sample-unique' not in result and '328173' not in result


def test_problem_cannot_echo_bearer_token():
    token = 'unique-access-token-example'
    t = Transport([Reply(403, {'detail': f'Bearer {token}'})])
    api = ApiClient('https://example.test', vault=Vault(), transport=t)
    api.tokens = pair(access=token)
    with pytest.raises(Problem) as caught:
        api.request('GET', '/x')
    assert token not in repr(caught.value) and token not in str(caught.value)


def test_locked_keyring_is_explicit_and_never_plaintext(monkeypatch):
    from client.app.api import Vault as SystemVault
    backend = type('Keyring', (), {'__module__': 'keyring.backends.SecretService', 'priority': 1})()
    monkeypatch.setattr('client.app.api.keyring.get_keyring', lambda: backend)
    calls = []
    def locked(*args):
        calls.append('read')
        raise RuntimeError('locked')
    monkeypatch.setattr('client.app.api.keyring.get_password', locked)
    monkeypatch.setattr('client.app.api.keyring.set_password', lambda *args: calls.append('write'))
    vault = SystemVault('https://example.test')
    assert vault.available
    assert vault.load() is None and not vault.available and vault.uncertain
    assert vault.save(pair()) is False and vault.clear() is False
    assert calls == ['read']


def test_system_keyring_roundtrip_mock(monkeypatch):
    from client.app.api import Vault as SystemVault
    backend = type('WinVaultKeyring', (), {'__module__': 'keyring.backends.Windows', 'priority': 1})()
    storage = {}
    monkeypatch.setattr('client.app.api.keyring.get_keyring', lambda: backend)
    monkeypatch.setattr('client.app.api.keyring.set_password', lambda service, key, val: storage.__setitem__((service, key), val))
    monkeypatch.setattr('client.app.api.keyring.get_password', lambda service, key: storage.get((service, key)))
    monkeypatch.setattr('client.app.api.keyring.delete_password', lambda service, key: storage.pop((service, key), None))
    vault = SystemVault('https://example.test')
    assert vault.save(pair()) and vault.load() == pair()
    assert vault.clear() and vault.load() is None


def test_mutation_timeout_does_not_retry_or_claim_failure():
    transport = Transport([requests.Timeout('sensitive details')])
    api = ApiClient('https://example.test', vault=Vault(), transport=transport)
    with pytest.raises(Problem) as caught:
        api.register({'login': 'abc', 'password': 'synthetic'})
    assert caught.value.code == 'action_unknown' and 'могло выполниться' in caught.value.detail
    assert len(transport.calls) == 1 and 'sensitive details' not in repr(caught.value)


def test_acceptance_vault_is_namespaced_and_addressed_only(monkeypatch):
    from client.app.api import Vault as SystemVault
    backend = type('WinVaultKeyring', (), {'__module__': 'keyring.backends.Windows', 'priority': 1})()
    monkeypatch.setattr('client.app.api.keyring.get_keyring', lambda: backend)
    storage = {}
    monkeypatch.setattr('client.app.api.keyring.set_password', lambda service, key, val: storage.__setitem__((service, key), val))
    monkeypatch.setattr('client.app.api.keyring.get_password', lambda service, key: storage.get((service, key)))
    monkeypatch.setattr('client.app.api.keyring.delete_password', lambda service, key: storage.pop((service, key), None))
    url = 'https://example.test'; normal = SystemVault(url); a = SystemVault(url, 'a' * 32); b = SystemVault(url, 'b' * 32)
    assert normal.save(pair()) and a.save(pair()) and b.save(pair())
    assert a.clear() and normal.load() == pair() and b.load() == pair() and a.load() is None
    with pytest.raises(ValueError): SystemVault(url, '../not-a-test-namespace')


@pytest.mark.parametrize('value', [None, False, 0, '', '   '])
def test_tls_cannot_be_disabled_by_falsy_verify_values(value):
    with pytest.raises(ValueError):
        ApiClient('https://example.test', ca_bundle=value, vault=Vault())


def test_second_unauthorized_after_refresh_clears_revoked_session():
    v = Vault(); v.value = pair()
    transport = Transport([Reply(401, {}), Reply(200, pair('next-a', 'next-r')), Reply(401, {})])
    api = ApiClient('https://example.test', vault=v, transport=transport)
    api.tokens = pair()
    with pytest.raises(Problem) as error:
        api.request('GET', '/me', authenticated=True)
    assert error.value.status == 401
    assert api.tokens is None and v.value is None and len(transport.calls) == 3


def test_invalid_login_response_is_a_safe_problem():
    api = ApiClient('https://example.test', vault=Vault(), transport=Transport([Reply(200, None)]))
    with pytest.raises(Problem) as error:
        api.login('test', 'synthetic')
    assert error.value.title == 'Некорректный ответ' and api.tokens is None


@pytest.mark.parametrize('lower,upper,expected', [
    (None, '10', 'До 10.00 ₽'), ('0', None, '0.00 ₽'),
    ('NaN', None, 'Цена не указана'), ('-1', None, 'Цена не указана'),
    ('20', '10', 'Цена не указана'), ('1', 'Infinity', 'Цена не указана'),
])
def test_price_handles_missing_and_invalid_values(lower, upper, expected):
    assert price(lower, upper) == expected


def test_detail_and_related_data_use_explicit_missing_values():
    from client.app.formatting import event_detail, ticket_details, review_details
    data = {'city_name': 'Ухта', 'start_at': '2026-10-01T12:00:00Z', 'age_limit': 0,
            'organizer': {'name': 'Организатор'}, 'interests': [{'name': 'Музыка'}],
            'source': {'name': 'Источник', 'fetched_at': None, 'stale': True}}
    detail = event_detail(data, 'Europe/Moscow')
    for part in ('UTC+0300', 'Возраст: 0+', 'Организатор: Организатор', 'Интересы: Музыка',
                 'возможно устарело', 'Получено: Неизвестно'):
        assert part in detail
    assert 'Источник: не указан' in event_detail({})
    assert 'Нет оценок' not in event_detail({'rating_avg': 0})
    assert 'Информация о типах билетов отсутствует' in ticket_details({'items': []})
    ticket = {'items': [{'name': 'Стандарт', 'price': '100', 'quantity_available': 0, 'sale_status': 'sold_out'}]}
    assert '100.00 ₽' in ticket_details(ticket) and 'Осталось: 0' in ticket_details(ticket)
    assert 'Пока нет опубликованных отзывов' in review_details({'items': []})
    assert 'Отзывы недоступны' in review_details(None)


def test_weather_and_review_format_actual_api_contract():
    from client.app.formatting import review_details, weather_details
    assert 'Слишком далеко' in weather_details({'available': False, 'message': 'Слишком далеко'})
    text = weather_details({'available': True, 'description': 'Дождь', 'temperature_min': 0,
                            'temperature_max': 5, 'precipitation_probability': 0,
                            'source': 'Open-Meteo', 'fetched_at': None, 'stale': True})
    assert '0 °C' in text and '0%' in text and 'возможно устарело' in text
    assert 'Прекрасно' in review_details({'items': [{'rating': 5, 'content': 'Прекрасно'}]})


@pytest.mark.parametrize('tokens', [[], 'oops', {'refresh_token': 'r'}, {'access_token': 1, 'refresh_token': 'r'}])
def test_restore_rejects_corrupt_vault_contents_without_network(tokens):
    vault = Vault(); vault.value = tokens
    transport = Transport([])
    api = ApiClient('https://example.test', vault=vault, transport=transport)
    with pytest.raises(Problem) as error:
        api.restore()
    assert error.value.status == 401 and vault.value is None and not transport.calls


def test_login_rejects_incomplete_challenge_or_wrong_token_types():
    api = ApiClient('https://example.test', vault=Vault(), transport=Transport([
        Reply(200, {'two_factor_required': True}), Reply(200, pair(access=42)),
    ]))
    for _ in range(2):
        with pytest.raises(Problem) as error:
            api.login('sample', 'synthetic')
        assert error.value.title == 'Некорректный ответ' and api.tokens is None


def test_pagination_does_not_invent_a_page_for_empty_results():
    from client.app.formatting import pagination_text
    assert pagination_text(1, 0) == 'Нет страниц'
    assert pagination_text(2, 3) == 'Страница 2 из 3'


def test_ticket_table_rows_keep_actual_status_and_unknown_values():
    from client.app.formatting import ticket_rows
    assert ticket_rows(None) is None and ticket_rows({'items': []}) == []
    assert ticket_rows({'items': [{'name': 'Стандарт', 'price': '100', 'quantity_available': 0, 'sale_status': 'sold_out'}]}) == [('Стандарт', '100.00 ₽', '0', 'Распродано')]
    assert ticket_rows({'items': [{}]}) == [('Тип не указан', 'Цена не указана', 'неизвестно', 'статус неизвестен')]
