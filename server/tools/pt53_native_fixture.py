#!/usr/bin/env python3
"""Fixture для штатных Swagger/ReDoc; токены и пароли не печатаются."""
import json
import os
from pathlib import Path
import secrets
import sys
import time

import httpx
import psycopg

EXPECTED = 'Проверенный профиль ПТ-53'
INITIAL = 'Исходный профиль ПТ-53'

class ExpectedChangeMissing(Exception):
    pass


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ('create', 'verify', 'automatic'):
        raise SystemExit('usage: pt53_native_fixture.py create|verify|automatic WORK')
    mode, check = sys.argv[1], Path(sys.argv[2]) / 'check'
    transport = httpx.HTTPTransport(uds=str(check / 'app.sock'))
    with httpx.Client(transport=transport, base_url='http://localhost', timeout=10) as c:
        if mode == 'create':
            for _ in range(60):
                try:
                    if c.get('/api/v1/health/ready').status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(.5)
            else:
                raise RuntimeError('server unavailable')
            docs = c.get('/api/v1/docs')
            redoc = c.get('/api/v1/redoc')
            schema = c.get('/api/v1/openapi.json')
            if docs.status_code != 200 or redoc.status_code != 200 or schema.status_code != 200:
                raise RuntimeError('docs or schema HTTP')
            if 'cdn.jsdelivr.net/npm/swagger-ui-dist' not in docs.text or '/__stand/' in docs.text:
                raise RuntimeError('not stock Swagger HTML')
            if 'cdn.jsdelivr.net/npm/redoc@' not in redoc.text:
                raise RuntimeError('not stock ReDoc HTML')
            spec = schema.json()
            snapshot = Path(__file__).resolve().parents[1] / 'openapi.json'
            if spec != json.loads(snapshot.read_text(encoding='utf8')):
                raise RuntimeError('snapshot mismatch')
            if {'HTTPBearer': []} not in spec['paths']['/api/v1/me']['patch']['security']:
                raise RuntimeError('Bearer missing')
            print('STOCK_HTML_AND_OPENAPI=PASS (browser/CDN NOT RUN)')
            password = 'Aa9' + secrets.token_urlsafe(18)
            login = 'native' + secrets.token_hex(6)
            r = c.post('/api/v1/auth/register', json={'login': login, 'password': password,
                'email': login + '@example.test', 'full_name': INITIAL})
            if r.status_code != 201:
                raise RuntimeError('register HTTP '+str(r.status_code))
            uid = r.json()['user']['id']
            with psycopg.connect(dbname='afisha_check') as conn:
                conn.execute('SET search_path=afisha,public')
                row = conn.execute('SELECT full_name FROM user_account WHERE id=%s',(uid,)).fetchone()
                if row != (INITIAL,):
                    raise RuntimeError('initial state mismatch')
            (check / 'fixture.json').write_text(json.dumps({'buyer': uid}),encoding='utf8')
            (check / 'credentials.txt').write_text('login='+login+'\npassword='+password+'\n',encoding='utf8')
            print('FIXTURE_READY=PASS')
            return
        info = json.loads((check/'fixture.json').read_text(encoding='utf8'))
        credentials = dict(line.split('=',1) for line in (check/'credentials.txt').read_text().splitlines())
        login = c.post('/api/v1/auth/login',json=credentials)
        if login.status_code != 200:
            raise RuntimeError('login HTTP '+str(login.status_code))
        headers = {'Authorization': 'Bearer '+login.json()['access_token']}
        if mode == 'automatic':
            result = c.patch('/api/v1/me',json={'full_name':EXPECTED},headers=headers)
            if result.status_code != 200 or result.json()['full_name'] != EXPECTED:
                raise RuntimeError('patch HTTP '+str(result.status_code))
            print('AUTOMATIC_HTTP=PASS (browser NOT RUN)')
        with psycopg.connect(dbname='afisha_check') as conn:
            conn.execute('SET search_path=afisha,public')
            row=conn.execute('SELECT full_name FROM user_account WHERE id=%s',(info['buyer'],)).fetchone()
            if row == (INITIAL,):
                raise ExpectedChangeMissing()
            if row != (EXPECTED,):
                raise RuntimeError('database unexpected value')
        result = c.get('/api/v1/me',headers=headers)
        if result.status_code != 200 or result.json()['id'] != info['buyer'] or result.json()['full_name'] != EXPECTED:
            raise RuntimeError('independent API mismatch')
        print('DB_AND_API_VERIFY=PASS')

if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except Exception as exc:
        print('FIXTURE=FAIL error='+type(exc).__name__,file=sys.stderr)
        raise SystemExit(1)
