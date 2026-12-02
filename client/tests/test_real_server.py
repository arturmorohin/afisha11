"""Только по явному HTTPS URL расходного стенда; не использовать рабочую БД."""
import os
import secrets
import pytest
from client.app.api import ApiClient, Problem

URL = os.environ.get('AFISHA_CLIENT_TEST_URL')
CA = os.environ.get('AFISHA_CLIENT_TEST_CA')
pytestmark = pytest.mark.skipif(not (URL and CA and os.environ.get('AFISHA_DISPOSABLE_STAND') == 'YES'),
                                reason='требуется отдельный расходный HTTPS-сервер')


class MemoryVault:
    available = False
    def __init__(self): self.value = None
    def load(self): return self.value
    def save(self, tokens): self.value = dict(tokens); return True
    def clear(self): self.value = None


@pytest.fixture
def api():
    return ApiClient(URL, ca_bundle=CA, vault=MemoryVault())


def test_catalog_and_detail(api):
    dictionaries = api.request('GET', '/dictionaries')
    assert dictionaries['cities'] and dictionaries['categories']
    page = api.request('GET', '/events', params={'page': 1, 'page_size': 1, 'q': 'концерт'})
    assert page['total'] >= 1 and page['items'] and page['page'] == 1
    event = api.request('GET', '/events/%s' % page['items'][0]['id'])
    assert event['id'] == page['items'][0]['id'] and event['venue'] and 'source' in event
    by_city = api.request('GET', '/events', params={'city_id': event['city_id'], 'page_size': 1})
    assert by_city['total'] >= 1 and by_city['items'][0]['city_id'] == event['city_id']
    second = api.request('GET', '/events', params={'page': 2, 'page_size': 1})
    first = api.request('GET', '/events', params={'page': 1, 'page_size': 1})
    assert second['page'] == 2 and second['items'] and second['items'][0]['id'] != first['items'][0]['id']


def test_auth_registration_refresh_logout_and_errors(api):
    suffix = secrets.token_hex(4)
    password = 'T' + secrets.token_hex(8) + 'a9'
    login = 'u_' + suffix
    payload = {'login': login, 'password': password, 'email': login + '@example.test', 'full_name': 'Тест Пользователь'}
    session = api.register(payload)
    assert session['user']['login'] == login
    old = api.tokens['refresh_token']
    assert api.request('GET', '/me', authenticated=True)['login'] == login
    with pytest.raises(Problem) as err: api.request('GET', '/admin/users', authenticated=True)
    assert err.value.status == 403
    refreshed = api._refresh()
    assert refreshed['refresh_token'] != old
    stale_tokens = dict(api.tokens)
    api.logout()
    assert api.tokens is None
    stale = ApiClient(URL, ca_bundle=CA, vault=MemoryVault())
    stale.tokens = stale_tokens
    with pytest.raises(Problem) as revoked: stale.request('GET', '/me', authenticated=True)
    assert revoked.value.status == 401 and stale.tokens is None
    with pytest.raises(Problem) as err: api.login(login, password + 'x')
    assert err.value.status == 401
    assert api.login(login, password)['user']['login'] == login
    api.logout()
    with pytest.raises(Problem) as err: api.register({'login': '!', 'email': 'bad', 'password': 'x', 'full_name': 'x'})
    assert err.value.status == 422 and err.value.fields


def totp(secret, counter):
    import base64, hashlib, hmac, struct
    key = base64.b32decode(secret + '=' * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack('>Q', counter), hashlib.sha1).digest()
    offset = digest[-1] & 15
    value = (struct.unpack('>I', digest[offset:offset+4])[0] & 0x7fffffff) % 1000000
    return f'{value:06d}'


def test_two_factor_challenge(api):
    import time
    suffix = secrets.token_hex(4)
    password = 'T' + secrets.token_hex(8) + 'a9'
    login = 't_' + suffix
    api.register({'login': login, 'password': password, 'email': login + '@example.test', 'full_name': 'Тест Пользователь'})
    secret = api.request('POST', '/me/2fa/setup', authenticated=True)['secret']
    counter = int(time.time() // 30)
    api.request('POST', '/me/2fa/enable', payload={'code': totp(secret, counter)}, authenticated=True)
    api.logout()
    challenge = api.login(login, password)
    assert challenge['two_factor_required'] and not api.tokens
    # Сервер принимает следующий шаг ±1; уже использованный код не повторяем.
    tokens = api.verify_code(challenge['challenge_token'], totp(secret, counter + 1))
    assert tokens['user']['login'] == login
    api.logout()


def test_untrusted_certificate_is_rejected():
    api = ApiClient(URL, vault=MemoryVault())
    with pytest.raises(Problem) as caught:
        api.request('GET', '/health')
    assert caught.value.status == 0
    assert 'сертификат' in caught.value.detail


def test_mandatory_password_change_on_real_server(api):
    import subprocess
    suffix = secrets.token_hex(4)
    password = 'T' + secrets.token_hex(8) + 'a9'
    replacement = 'U' + secrets.token_hex(8) + 'b9'
    login = 'p_' + suffix
    account = api.register({'login': login, 'password': password, 'email': login + '@example.test', 'full_name': 'Тест Пользователь'})
    user_id = int(account['user']['id'])
    api.logout()
    # Только в настоящем отдельном расходном стенде, под его PGHOST.
    subprocess.run(['psql', '-X', '-q', '-v', 'ON_ERROR_STOP=1', '-d', 'afisha_check',
                    '-c', f'UPDATE afisha.user_account SET must_change_password=true WHERE id={user_id}'],
                   check=True, capture_output=True)
    account = api.login(login, password)
    assert account['must_change_password'] is True
    with pytest.raises(Problem) as blocked:
        api.request('GET', '/admin/users', authenticated=True)
    assert blocked.value.status == 403
    api.request('POST', '/auth/password', payload={'current_password': password, 'new_password': replacement}, authenticated=True)
    assert api.request('GET', '/me', authenticated=True)['must_change_password'] is False
    api.logout()
    assert api.login(login, replacement)['user']['login'] == login
    api.logout()



def test_real_event_related_resources(api):
    page = api.request('GET', '/events', params={'page_size': 1})
    event_id = page['items'][0]['id']
    event = api.request('GET', f'/events/{event_id}')
    tickets = api.request('GET', f'/events/{event_id}/ticket-types')
    reviews = api.request('GET', f'/events/{event_id}/reviews')
    assert event['id'] == event_id and isinstance(event['interests'], list)
    assert 'organizer' in event and 'reviews' in event and 'source' in event
    assert tickets['event_id'] == event_id and isinstance(tickets['items'], list)
    assert isinstance(reviews['items'], list) and reviews['page'] == 1
    weather = api.request('GET', f'/events/{event_id}/weather')
    assert isinstance(weather['available'], bool)
    if not weather['available']:
        assert weather.get('reason') or weather.get('message')



def test_saved_catalog_filter_survives_login_and_is_private(api):
    suffix = secrets.token_hex(4)
    password = 'T' + secrets.token_hex(8) + 'a9'
    login = 'f_' + suffix
    api.register({'login': login, 'password': password, 'email': login + '@example.test', 'full_name': 'Тест Пользователь'})
    payload = {'name': 'Концерты', 'screen': 'events', 'filter_params': {'q': 'концерт', 'price_max': '3000'}, 'is_default': False}
    saved = api.request('POST', '/me/filters', payload=payload, authenticated=True)
    assert saved['filter_params'] == payload['filter_params']
    api.logout(); api.login(login, password)
    found = api.request('GET', '/me/filters', params={'screen': 'events'}, authenticated=True)
    assert any(x['id'] == saved['id'] and x['filter_params'] == payload['filter_params'] for x in found)
    other = ApiClient(URL, ca_bundle=CA, vault=MemoryVault())
    other_login = 'g_' + suffix
    other.register({'login': other_login, 'password': password, 'email': other_login + '@example.test', 'full_name': 'Другой Пользователь'})
    assert not any(x['id'] == saved['id'] for x in other.request('GET', '/me/filters', params={'screen': 'events'}, authenticated=True))
    with pytest.raises(Problem) as denied:
        other.request('DELETE', f"/me/filters/{saved['id']}", authenticated=True)
    assert denied.value.status in (403, 404)
    other.logout()
    api.request('DELETE', f"/me/filters/{saved['id']}", authenticated=True)
    assert not any(x['id'] == saved['id'] for x in api.request('GET', '/me/filters', params={'screen': 'events'}, authenticated=True))
    api.logout()


def test_restore_and_logout_on_real_server(api):
    suffix = secrets.token_hex(4)
    password = 'T' + secrets.token_hex(8) + 'a9'
    login = 'r_' + suffix
    api.register({'login': login, 'password': password, 'email': login + '@example.test', 'full_name': 'Тест Пользователь'})
    previous = api.tokens['refresh_token']
    restored = ApiClient(URL, ca_bundle=CA, vault=api.vault)
    account = restored.restore()
    assert account['user']['login'] == login and restored.tokens['refresh_token'] != previous
    assert restored.request('GET', '/me', authenticated=True)['login'] == login
    restored.logout()
    fresh = ApiClient(URL, ca_bundle=CA, vault=api.vault)
    assert fresh.restore() is None


def test_catalog_uses_server_page_default_and_accepts_multiple_sort_fields(api):
    from datetime import datetime
    result = api.request('GET', '/events', params={'page': 1, 'sort': 'start_at,-rating_avg'})
    assert result['page_size'] == 12
    dates = [datetime.fromisoformat(item['start_at'].replace('Z', '+00:00')) for item in result['items']]
    assert dates == sorted(dates)
