#!/usr/bin/env python3
"""Минимальный живой smoke внешних публичных API и их адаптеров без БД.

Пример: python tools/smoke_external_apis.py --contact 'operator@your-domain.tld'
Выполняется не более одного HTTPS GET на источник, без повторов и без API-ключей.
Публичный Nominatim требует идентифицирующий User-Agent с реальным контактом.
Запускать вручную из разрешённой сети, не чаще необходимого, с соблюдением
текущих правил провайдеров. Транспорт/cache/retry/запись приложения в БД этим
сценарием не проверяются. Ответы полностью не печатаются.
"""
import argparse
import html
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import ssl
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.integrations import kudago, nominatim, open_meteo  # noqa: E402
from app.integrations.http import ApiResult  # noqa: E402

BASES = {
    'kudago': 'https://kudago.com/public-api/v1.4',
    'nominatim': 'https://nominatim.openstreetmap.org',
    'open_meteo': 'https://api.open-meteo.com/v1',
}
MAX_RESPONSE = 2 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # не направлять запрос или контакт на другой адрес/обычный HTTP


def valid_contact(contact):
    return bool(re.fullmatch(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', contact)) and not contact.lower().endswith(('@example.com', '@example.org', '@example.net'))


def _diagnostic_text(value, contact, limit=500):
    """Минимальная локальная маскировка; произвольный ответ нельзя гарантированно обезличить."""
    value = value[:4096].replace(contact, '[контакт скрыт]')
    value = re.sub(r'(?is)<(script|style)\b[^>]*>.*?</\1\s*>', ' ', value)
    value = html.unescape(re.sub(r'<[^>]*>', ' ', value))
    value = re.sub(r'(?i)\bhttps?://[^\s<>"\']+', '[ссылка скрыта]', value)
    value = re.sub(r'(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b', '[email скрыт]', value)
    value = re.sub(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', '[IP скрыт]', value)
    value = re.sub(r'(?i)\b(bearer|authorization|password|secret|token|api[_-]?key|cookie)\b["\']?\s*[:= ]+\s*["\']?[^\s,;"\']+', r'\1=[скрыто]', value)
    value = re.sub(r'\b[A-Za-z0-9_/-]{32,}\b', '[длинное значение скрыто]', value)
    value = ''.join(ch if ch.isprintable() else ' ' for ch in value)
    return ' '.join(value.split())[:limit]


def diagnostic_403(exc, request, contact):
    """Только для локального запуска по явному запросу; не журналируется и не пишет файл."""
    url = urlsplit(request.full_url)
    safe_params = {'lang': 'ru'}
    parsed = parse_qsl(url.query, keep_blank_values=True)
    if (url.scheme, url.netloc, url.path) == ('https', 'kudago.com', '/public-api/v1.4/event-categories/') and all(safe_params.get(k) == v for k, v in parsed) and len(parsed) == len(set(k for k, _ in parsed)):
        shown = 'https://kudago.com' + url.path + ('?' + urlencode(parsed) if parsed else '')
    else:
        shown = '[URL скрыт: параметры не входят в разрешённый набор]'
    print('KudaGo 403 — локальная диагностика; проверьте данные перед передачей:')
    print('URL: ' + shown)
    print('Запрос: Accept=application/json; User-Agent=Afisha11Smoke/1.0 (контакт скрыт)')
    for name in ('Content-Type', 'Retry-After', 'Date', 'Server', 'Via', 'X-Request-ID'):
        value = exc.headers.get(name) if exc.headers else None
        if value:
            print(name + ': ' + _diagnostic_text(value, contact, 160))
    try:
        raw = exc.read(2048)
        fragment = _diagnostic_text(raw.decode('utf-8', errors='replace'), contact)
        print('Фрагмент ответа (до 500 символов): ' + (fragment or '[пусто]'))
    except (OSError, ValueError):
        print('Фрагмент ответа недоступен')
    print('Маскировка неполная: перед публикацией удалите оставшиеся личные данные и секреты.')


def bridge(contact, diagnose_403=False):
    # create_default_context всегда требует корректный доверенный сертификат и совпадение имени.
    opener = build_opener(HTTPSHandler(context=ssl.create_default_context()), NoRedirect())
    calls = set()
    def live_fetch(source, path, params, **kwargs):
        if source not in BASES or source in calls or not path.startswith('/') or path.startswith('//'):
            raise RuntimeError('Неожиданный или повторный запрос адаптера')
        calls.add(source)
        request = Request(BASES[source] + path + '?' + urlencode(params),
                          headers={'User-Agent': 'Afisha11Smoke/1.0 (contact: ' + contact + ')', 'Accept': 'application/json'})
        try:
            response = opener.open(request, timeout=15)
        except HTTPError as exc:
            if diagnose_403 and source == 'kudago' and exc.code == 403:
                diagnostic_403(exc, request, contact)
            raise
        with response:
            if response.status != 200:
                raise RuntimeError('Источник вернул не 200')
            body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise RuntimeError('Слишком большой ответ')
            data = json.loads(body.decode('utf-8'))
            return ApiResult(data=data, source=source, http_status=response.status, from_cache=False, stale=False)
    return live_fetch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--contact', required=True, help='реальный контактный email для User-Agent')
    parser.add_argument('--source', choices=['all', *BASES], default='all')
    parser.add_argument('--diagnose-kudago-403', action='store_true', help='локально показать ограниченную диагностику HTTP 403 KudaGo; проверьте перед передачей')
    args = parser.parse_args()
    if not valid_contact(args.contact):
        parser.error('нужен реальный контактный email без управляющих символов и example-домена')
    fetch = bridge(args.contact, diagnose_403=args.diagnose_kudago_403)
    # Адаптеры обрабатывают реальные ответы; здесь не используется DB-кеш или транспорт приложения.
    kudago.fetch_json = nominatim.fetch_json = open_meteo.fetch_json = fetch
    tasks = {
        'kudago': lambda: bool(kudago.categories(use_cache=False)),
        'nominatim': lambda: bool(nominatim.search('Москва, Красная площадь', limit=1)),
        'open_meteo': lambda: bool(open_meteo.forecast(55.75, 37.62, datetime.now(timezone.utc).date()).get('available')),
    }
    failed = False
    selected = list(tasks) if args.source == 'all' else [args.source]
    for index, source in enumerate(selected):
        if index:
            time.sleep(1.2)
        try:
            ok = tasks[source]()
            print(f'{source}: ' + ('HTTPS и разбор ответа OK' if ok else 'ответ без ожидаемых данных'))
            failed |= not ok
        except HTTPError as exc:
            print(f'{source}: HTTP {exc.code}; правила и доступность сервиса следует проверить отдельно')
            failed = True
        except (URLError, OSError, ValueError, TypeError, RuntimeError, KeyError, AttributeError) as exc:
            print(f'{source}: ошибка соединения или разбора ({type(exc).__name__}); причина требует отдельной проверки')
            failed = True
    print('Nominatim: © OpenStreetMap contributors')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
