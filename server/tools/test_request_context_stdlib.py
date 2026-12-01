"""Изолированный probe частей request-ID на стандартной библиотеке.

Выполняет AST исходных функций и middleware с подставными ASGI/HTTP-объектами.
Не проверяет FastAPI, Starlette, SQL, JSONFormatter или реальный HTTP и не
заменяет tests/test_pt53_pt54_acceptance.py.
"""
import ast
import asyncio
import contextvars
import logging
from pathlib import Path
import re
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
import unittest
import uuid

SERVER = Path(__file__).resolve().parents[1]


def definitions(path, names, env):
    module = ast.parse(path.read_text(encoding='utf8'), filename=str(path))
    selected = [node for node in module.body if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in names]
    if {node.name for node in selected} != names:
        raise AssertionError('Не найдены исходные определения')
    code = ast.Module(body=selected, type_ignores=[])
    exec(compile(code, str(path), 'exec'), env)


class Response:
    def __init__(self, content, status_code, media_type, headers=None):
        self.content, self.status_code, self.media_type, self.headers = content, status_code, media_type, headers or {}


class Headers:
    def __init__(self, scope):
        self.values = {k.decode().lower(): v.decode() for k, v in scope.get('headers', [])}

    def get(self, key):
        return self.values.get(key.lower())


class RequestContextProbe(unittest.TestCase):
    def test_unhandled_exception_keeps_scope_id_and_http_log(self):
        records = []
        class Capture(logging.Handler):
            def emit(self, record):
                records.append(record)
        logger = logging.Logger('probe', logging.INFO)
        logger.addHandler(Capture())
        rid_var = contextvars.ContextVar('probe_rid', default=None)
        user_var = contextvars.ContextVar('probe_uid', default=None)
        ctx = SimpleNamespace(settings=SimpleNamespace(trust_proxy=False), limiter=SimpleNamespace(enabled=False),
                              auth_limiter=SimpleNamespace(enabled=False))
        env = dict(ASGIApp=object, Scope=object, Receive=object, Send=object, Message=object,
                   Headers=Headers, MutableHeaders=object, JSONResponse=Response, Optional=Optional, logging=logging, time=time, uuid=uuid,
                   get_context=lambda: ctx, valid_request_id=lambda x: bool(x and re.fullmatch('[A-Za-z0-9._-]{8,64}', x)),
                   mask_secrets=lambda x: x, _client_ip=lambda *_: None, request_id_var=rid_var, user_id_var=user_var,
                   log=logger, API_PREFIX='/api/v1', UPLOAD_PREFIX='/api/v1/import/', MAX_UPLOAD_BYTES=1,
                   UPLOAD_SLACK=1, MAX_BODY_BYTES=2, UNLIMITED_PREFIXES=(), AUTH_LIMITED=set(), SECURITY_HEADERS={})
        definitions(SERVER / 'app/core/middleware.py', {'RequestContextMiddleware'}, env)
        async def fail(_scope, _receive, _send):
            raise RuntimeError('synthetic')
        async def receive():
            return {'type': 'http.request'}
        async def send(_message):
            raise AssertionError('исключение было до ответа')
        scope = {'type': 'http', 'method': 'GET', 'path': '/api/v1/app/update',
                 'headers': [(b'x-request-id', b'probe-request-id')]}
        with self.assertRaises(RuntimeError):
            asyncio.run(env['RequestContextMiddleware'](fail)(scope, receive, send))
        self.assertEqual(scope['state']['request_id'], 'probe-request-id')
        self.assertEqual([(r.request_id, r.status) for r in records], [('probe-request-id', 500)])
        self.assertIsNone(rid_var.get())

    def test_problem_builder_preserves_ua001_and_500_request_id(self):
        env = dict(Optional=Optional, List=List, Dict=Dict, Any=Any, Request=object, JSONResponse=Response,
                   ERROR_BASE_URL='https://afisha11.local/errors/', PROBLEM_JSON='application/problem+json',
                   HTTP_TITLES={500: 'Внутренняя ошибка сервера', 409: 'Конфликт данных'})
        definitions(SERVER / 'app/core/errors.py', {'ApiError', 'problem_body', 'problem_response'}, env)
        request = SimpleNamespace(state=SimpleNamespace(request_id='probe-request-id'))
        for status, code, title, detail in (
            (409, 'UA001', 'Недостаточно билетов', 'Недостаточно билетов «Стандарт»: осталось 4'),
            (500, 'internal_error', 'Внутренняя ошибка сервера', 'Произошла внутренняя ошибка; сообщите номер запроса администратору'),
        ):
            response = env['problem_response'](request, env['ApiError'](status, code, title, detail))
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.media_type, 'application/problem+json')
            self.assertEqual(response.headers['X-Request-ID'], 'probe-request-id')
            self.assertEqual(response.content, {'type': 'https://afisha11.local/errors/' + code, 'title': title,
                                                'status': status, 'code': code, 'detail': detail,
                                                'request_id': 'probe-request-id'})


if __name__ == '__main__':
    unittest.main()
