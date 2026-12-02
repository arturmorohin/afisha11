"""Единый HTTPS-клиент. Секреты не попадают в файлы, исключения и логи."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

import keyring
import requests


@dataclass
class Problem(Exception):
    status: int = 0
    title: str = 'Ошибка соединения'
    detail: str = ''
    request_id: str = ''
    code: str = ''
    fields: dict = field(default_factory=dict)

    def __str__(self):
        return self.detail or self.title


def server_url(url: str) -> str:
    url = url.strip().rstrip('/')
    parts = urlsplit(url)
    if (parts.scheme.lower() != 'https' or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or parts.path not in ('', '/')):
        raise ValueError('Укажите HTTPS-адрес сервера без логина, пароля и пути')
    try:
        parts.port
    except ValueError as exc:
        raise ValueError('Некорректный порт сервера') from exc
    return urlunsplit(('https', parts.netloc, '', '', ''))


class Vault:
    """Одно значение на сервер; отсутствие безопасного backend — только сеанс в памяти."""
    def __init__(self, url, namespace=None):
        if namespace is not None and not re.fullmatch(r'[a-f0-9]{32}', namespace):
            raise ValueError('Некорректное пространство тестового хранилища')
        prefix = 'afisha11.acceptance.' + namespace if namespace is not None else 'afisha11.desktop'
        self.service = prefix + '.' + hashlib.sha256(url.encode()).hexdigest()
        self.available = False
        self.uncertain = False
        try:
            backend = keyring.get_keyring()
            name = type(backend).__module__ + '.' + type(backend).__name__
            self.available = name in {
                'keyring.backends.SecretService.Keyring',
                'keyring.backends.libsecret.Keyring',
                'keyring.backends.kwallet.DBusKeyring',
                'keyring.backends.Windows.WinVaultKeyring',
                'keyring.backends.macOS.Keyring',
            } and backend.priority > 0
        except Exception:
            pass

    def load(self):
        if not self.available:
            return None
        try:
            raw = keyring.get_password(self.service, 'session')
            return json.loads(raw) if raw else None
        except Exception:
            self.available = False
            self.uncertain = True
            return None

    def save(self, tokens):
        if not self.available:
            return False
        try:
            keyring.set_password(self.service, 'session', json.dumps(tokens, ensure_ascii=False))
            self.available = True
            return True
        except Exception:
            # Не оставляем устаревший одноразовый refresh, если backend доступен.
            if not self.clear():
                self.uncertain = True
            self.available = False
            return False

    def clear(self):
        if not self.available:
            return not self.uncertain
        try:
            keyring.delete_password(self.service, 'session')
            self.uncertain = False
            return True
        except Exception:
            try:
                if keyring.get_password(self.service, 'session') is None:
                    self.uncertain = False
                    return True
            except Exception:
                pass
            self.uncertain = True
            return False


class ApiClient:
    def __init__(self, url, *, ca_bundle=True, vault=None, transport=requests):
        self.url = server_url(url)
        # requests treats any false-y verify argument as verify=False.
        if ca_bundle is not True and (not isinstance(ca_bundle, (str, os.PathLike))
                                      or not os.fspath(ca_bundle).strip()):
            raise ValueError('Проверку TLS отключать нельзя')
        self.verify = ca_bundle
        self.vault = vault or Vault(self.url)
        self.transport = transport
        self.lock = threading.RLock()
        self.tokens = None
        self.user = None

    @staticmethod
    def _problem(response, secrets=()):
        try:
            data = response.json()
        except (ValueError, requests.exceptions.JSONDecodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        def safe(value):
            result = str(value or '')
            for secret in secrets:
                if secret:
                    result = result.replace(secret, '[скрыто]')
            return result
        errors = data.get('errors') or []
        fields = {safe(e.get('field')): safe(e.get('message', 'Ошибка')) for e in errors
                  if isinstance(e, dict) and e.get('field')}
        return Problem(response.status_code, safe(data.get('title') or 'Ошибка сервера'),
                       safe(data.get('detail') or ''), safe(data.get('request_id') or response.headers.get('X-Request-ID') or ''),
                       safe(data.get('code') or ''), fields)

    def _send(self, method, path, *, payload=None, params=None, token=None):
        if not path.startswith('/') or path.startswith('//'):
            raise ValueError('Некорректный путь API')
        headers = {'Accept': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        try:
            response = self.transport.request(method, self.url + '/api/v1' + path, json=payload,
                                              params=params, headers=headers, timeout=(3.05, 12),
                                              verify=self.verify, allow_redirects=False)
        except requests.Timeout:
            if method.upper() not in {'GET', 'HEAD', 'OPTIONS'}:
                raise Problem(title='Результат действия неизвестен', detail='Сервер не ответил вовремя. Действие могло выполниться; проверьте состояние перед повтором.', code='action_unknown') from None
            raise Problem(detail='Сервер не ответил вовремя. Проверьте соединение и повторите.') from None
        except requests.RequestException:
            if method.upper() not in {'GET', 'HEAD', 'OPTIONS'}:
                raise Problem(title='Результат действия неизвестен', detail='Соединение прервано или сертификат не подтверждён. Действие могло выполниться; проверьте состояние перед повтором.', code='action_unknown') from None
            raise Problem(detail='Не удалось подключиться к серверу или проверить его сертификат.') from None
        if not 200 <= response.status_code < 300:
            sensitive = {'password', 'current_password', 'new_password', 'refresh_token', 'access_token', 'challenge_token', 'code'}
            secrets = [token] if token else []
            if self.tokens:
                secrets.extend(value for value in self.tokens.values() if isinstance(value, str))
            def collect(value):
                if isinstance(value, dict):
                    for key, item in value.items():
                        if key in sensitive and isinstance(item, str):
                            secrets.append(item)
                        else:
                            collect(item)
                elif isinstance(value, list):
                    for item in value: collect(item)
            collect(payload)
            problem = self._problem(response, secrets)
            if response.status_code >= 500 and method.upper() not in {'GET', 'HEAD', 'OPTIONS'}:
                problem.detail = (problem.detail + ' ' if problem.detail else '') + 'Результат действия может быть неизвестен; проверьте состояние перед повтором.'
            raise problem
        if response.status_code == 204:
            return None
        try:
            return response.json()
        except (ValueError, requests.exceptions.JSONDecodeError):
            raise Problem(response.status_code, 'Некорректный ответ', 'Сервер вернул данные в неизвестном формате.') from None

    def _accept(self, data):
        if (not isinstance(data, dict) or any(not isinstance(data.get(k), str) or not data[k]
                                              for k in ('access_token', 'refresh_token'))):
            raise Problem(title='Некорректный ответ', detail='Сервер не вернул пару токенов.')
        self.tokens = {'access_token': data['access_token'], 'refresh_token': data['refresh_token']}
        self.user = data.get('user')
        self.vault.save(self.tokens)
        return data

    def login(self, login, password):
        with self.lock:
            data = self._send('POST', '/auth/login', payload={'login': login, 'password': password})
            if not isinstance(data, dict):
                raise Problem(title='Некорректный ответ', detail='Сервер вернул данные в неизвестном формате.')
            if data.get('two_factor_required'):
                if not isinstance(data.get('challenge_token'), str) or not data['challenge_token']:
                    raise Problem(title='Некорректный ответ', detail='Сервер не вернул запрос двухфакторной проверки.')
                return data
            return self._accept(data)

    def verify_code(self, challenge, code):
        with self.lock:
            return self._accept(self._send('POST', '/auth/2fa/verify', payload={'challenge_token': challenge, 'code': code}))

    def register(self, payload):
        with self.lock:
            return self._accept(self._send('POST', '/auth/register', payload=payload))

    def _refresh(self):
        if not self.tokens or not self.tokens.get('refresh_token'):
            raise Problem(401, 'Сеанс завершён', 'Войдите снова.')
        try:
            data = self._send('POST', '/auth/refresh', payload={'refresh_token': self.tokens['refresh_token']})
        except Problem:
            # При сетевой неопределённости одноразовый refresh нельзя безопасно повторить.
            self.clear()
            raise
        return self._accept(data)

    def restore(self):
        with self.lock:
            self.tokens = self.vault.load()
            if self.tokens is None:
                return None
            if (not isinstance(self.tokens, dict) or
                    any(not isinstance(self.tokens.get(k), str) or not self.tokens[k]
                        for k in ('access_token', 'refresh_token'))):
                self.clear()
                raise Problem(401, 'Сеанс завершён', 'Сохранённый сеанс повреждён. Войдите снова.')
            return self._refresh()

    def request(self, method, path, *, payload=None, params=None, authenticated=False):
        # Один lock на пару токенов исключает параллельное использование refresh.
        with self.lock:
            token = self.tokens.get('access_token') if self.tokens else None
            if authenticated and not token:
                raise Problem(401, 'Сеанс завершён', 'Войдите снова.')
            try:
                return self._send(method, path, payload=payload, params=params, token=token)
            except Problem as exc:
                if exc.status != 401 or not token:
                    raise
            self._refresh()
            if method.upper() not in {'GET', 'HEAD', 'OPTIONS'}:
                raise Problem(401, 'Сеанс обновлён', 'Действие автоматически не повторялось. Проверьте состояние и повторите вручную.',
                              code='manual_retry_required')
            try:
                return self._send(method, path, payload=payload, params=params, token=self.tokens['access_token'])
            except Problem as exc:
                # A freshly refreshed token can itself be revoked before the retry.
                if exc.status == 401:
                    self.clear()
                raise

    def clear(self):
        self.tokens = None
        self.user = None
        cleared = self.vault.clear()
        if cleared is False:
            raise Problem(title='Хранилище недоступно', detail='Не удалось подтвердить удаление сеанса из системного хранилища. Проверьте хранилище ОС и завершите сеанс на сервере.')

    def logout(self):
        with self.lock:
            try:
                if self.tokens:
                    self.request('POST', '/auth/logout', authenticated=True)
            finally:
                self.clear()
