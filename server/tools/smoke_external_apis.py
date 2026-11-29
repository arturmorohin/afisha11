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
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import ssl
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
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


def bridge(contact):
    # create_default_context всегда требует корректный доверенный сертификат и совпадение имени.
    opener = build_opener(HTTPSHandler(context=ssl.create_default_context()), NoRedirect())
    calls = set()
    def live_fetch(source, path, params, **kwargs):
        if source not in BASES or source in calls or not path.startswith('/') or path.startswith('//'):
            raise RuntimeError('Неожиданный или повторный запрос адаптера')
        calls.add(source)
        request = Request(BASES[source] + path + '?' + urlencode(params),
                          headers={'User-Agent': 'Afisha11Smoke/1.0 (contact: ' + contact + ')', 'Accept': 'application/json'})
        with opener.open(request, timeout=15) as response:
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
    args = parser.parse_args()
    if not valid_contact(args.contact):
        parser.error('нужен реальный контактный email без управляющих символов и example-домена')
    fetch = bridge(args.contact)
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
