#!/usr/bin/env python3
"""Расходные данные для браузерной ПТ-53. Только синтетическая БД стенда.

Создаёт покупателя через реальный API, мероприятие и два типа билетов в БД.
Никакие пароли и токены в stdout не выводятся. verify требует ровно один заказ.
"""
import json
import os
from pathlib import Path
import secrets
import sys
import time
from decimal import Decimal

import httpx
import psycopg


class ExpectedOrderMissing(Exception):
    """Безопасная метка отрицательного контроля отсутствующего заказа."""


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ('create', 'verify', 'automatic'):
        raise SystemExit('usage: swagger_fixture.py create|verify|automatic WORK')
    mode, root = sys.argv[1], Path(sys.argv[2])
    check = root / 'check'
    transport = httpx.HTTPTransport(uds=str(check / 'app.sock'))
    with httpx.Client(transport=transport, base_url='http://localhost', timeout=10) as client:
        if mode == 'create':
            for attempt in range(60):
                try:
                    response = client.get('/api/v1/health/ready')
                    if response.status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(.5)
            else:
                raise RuntimeError('сервер не готов')
            docs = client.get('/api/v1/docs')
            schema = client.get('/api/v1/openapi.json')
            if docs.status_code != 200 or '/__stand/swagger-ui-bundle.js' not in docs.text or schema.status_code != 200:
                raise RuntimeError('локальные docs/OpenAPI недоступны')
            spec = schema.json()
            snapshot = Path(__file__).resolve().parents[1] / 'openapi.json'
            if spec != json.loads(snapshot.read_text(encoding='utf8')):
                raise RuntimeError('OpenAPI стенда отличается от сохранённой схемы')
            if {'HTTPBearer': []} not in spec['paths']['/api/v1/orders']['post']['security']:
                raise RuntimeError('в OpenAPI нет Bearer заказа')
            for asset in ('swagger-ui-bundle.js', 'swagger-ui.css'):
                if client.get('/__stand/' + asset).status_code != 200:
                    raise RuntimeError('локальный ресурс Swagger недоступен')
            print('LOCAL_DOCS_OPENAPI_ASSETS=PASS')
            password = 'Aa9' + secrets.token_urlsafe(18)
            login = 'swagger' + secrets.token_hex(6)
            r = client.post('/api/v1/auth/register', json={'login': login, 'password': password,
                'email': login + '@example.test', 'full_name': 'Тестовый покупатель'})
            if r.status_code != 201:
                raise RuntimeError('регистрация: HTTP ' + str(r.status_code))
            uid = r.json()['user']['id']
            with psycopg.connect(dbname='afisha_check') as conn:
                conn.execute('SET search_path=afisha,public')
                organizer = conn.execute("""INSERT INTO user_account(role_id,login,email,password_hash,full_name)
                    SELECT r.id, 'stand_organizer', 'stand-organizer@example.test', u.password_hash, 'Тестовый организатор'
                      FROM user_role r JOIN user_account u ON u.id=%s WHERE r.code='organizer' RETURNING user_account.id""", (uid,)).fetchone()[0]
                venue = conn.execute("""INSERT INTO venue(city_id,name,address,capacity,is_ready)
                    VALUES (1,'Проверочная площадка','Проверочная 1',100,true) RETURNING id""").fetchone()[0]
                event = conn.execute("""INSERT INTO event(organizer_id,venue_id,category_id,title,description,start_at,end_at,status,published_at)
                    VALUES (%s,%s,1,'Проверочное мероприятие','Подробное описание проверочного мероприятия',
                    now()+interval '7 days',now()+interval '7 days 3 hours','published',now()) RETURNING id""", (organizer, venue)).fetchone()[0]
                tickets = []
                for name in ('Первый', 'Второй'):
                    tickets.append(conn.execute("""INSERT INTO ticket_type(event_id,name,price,quantity_total,quantity_available,max_per_order,is_active)
                        VALUES (%s,%s,1500,10,10,6,true) RETURNING id""", (event, name)).fetchone()[0])
            info = {'buyer': uid, 'event': event, 'tickets': tickets}
            (check / 'fixture.json').write_text(json.dumps(info), encoding='utf8')
            (check / 'credentials.txt').write_text('login=' + login + '\npassword=' + password + '\n', encoding='utf8')
            print('EVENT_ID=' + str(event))
            print('TICKET_1=' + str(tickets[0]))
            print('TICKET_2=' + str(tickets[1]))
            print('CREDENTIALS_FILE=' + str(check / 'credentials.txt'))
            return
        info = json.loads((check / 'fixture.json').read_text(encoding='utf8'))
        credentials = dict(line.split('=', 1) for line in (check / 'credentials.txt').read_text().splitlines())
        login = client.post('/api/v1/auth/login', json=credentials)
        if login.status_code != 200:
            raise RuntimeError('вход: HTTP ' + str(login.status_code))
        headers = {'Authorization': 'Bearer ' + login.json()['access_token']}
        if mode == 'automatic':
            data = {'items': [{'ticket_type_id': info['tickets'][0], 'quantity': 2},
                              {'ticket_type_id': info['tickets'][1], 'quantity': 1}]}
            response = client.post('/api/v1/orders', json=data, headers=headers)
            if response.status_code != 201 or response.json()['status'] != 'new' or response.json()['total_amount'] != '4500.00':
                raise RuntimeError('заказ: HTTP ' + str(response.status_code))
            print('AUTOMATIC_HTTP=PASS')
        with psycopg.connect(dbname='afisha_check') as conn:
            conn.execute('SET search_path=afisha,public')
            rows = conn.execute('SELECT id,status::text,total_amount FROM order_header WHERE user_id=%s', (info['buyer'],)).fetchall()
            if not rows:
                raise ExpectedOrderMissing()
            if len(rows) != 1 or rows[0][1:] != ('new', Decimal('4500.00')):
                raise RuntimeError('в БД ожидался ровно один заказ new на 4500')
            oid = rows[0][0]
            items = conn.execute('SELECT ticket_type_id,quantity,unit_price FROM order_item WHERE order_id=%s ORDER BY ticket_type_id', (oid,)).fetchall()
            expected = sorted([(info['tickets'][0], 2, Decimal('1500')), (info['tickets'][1], 1, Decimal('1500'))])
            if items != expected:
                raise RuntimeError('позиции БД не совпадают')
            stock = conn.execute('SELECT id,quantity_available FROM ticket_type WHERE id=ANY(%s) ORDER BY id', (info['tickets'],)).fetchall()
            if stock != sorted([(info['tickets'][0], 8), (info['tickets'][1], 9)]):
                raise RuntimeError('остатки БД не совпадают')
        result = client.get('/api/v1/orders/' + str(oid), headers=headers)
        if result.status_code != 200 or result.json()['status'] != 'new' or result.json()['total_amount'] != '4500.00':
            raise RuntimeError('чтение заказа через API не совпадает')
        print('DB_AND_API_VERIFY=PASS')


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except Exception as exc:
        # Исключения клиентов могут содержать секреты или DSN; детали не печатать.
        print('FIXTURE=FAIL error=' + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
