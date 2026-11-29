"""Адрес клиента за обратным прокси: берётся последняя запись X-Forwarded-For (её дописывает доверенный прокси), а не первая
(её может написать сам клиент). От этого зависят список AFISHA_ADMIN_ALLOWED_IPS, ограничение частоты и адрес в журнале аудита."""
from dataclasses import replace

import pytest
from starlette.datastructures import Headers
from starlette.requests import Request

from app.core.context import get_context
from app.core.deps import client_ip
from app.core.middleware import _client_ip
from app.core.netaddr import last_forwarded

PEER = "198.51.100.7"        # адрес, который видит сам сервер (то есть прокси)


@pytest.mark.parametrize("value, expected", [
    (None, None),
    ("", None),
    ("   ", None),
    (" , ,", None),
    ("203.0.113.9", "203.0.113.9"),
    ("10.0.0.1, 203.0.113.9", "203.0.113.9"),                      # левая запись написана клиентом — ей не верим
    ("10.0.0.1,203.0.113.9 , 192.0.2.44", "192.0.2.44"),
    ("203.0.113.9,", "203.0.113.9"),
])
def test_last_entry_of_forwarded_header(value, expected):
    assert last_forwarded(value) == expected


def request_with(forwarded=None):
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded is not None else []
    return Request({"type": "http", "method": "GET", "path": "/", "query_string": b"", "headers": headers, "client": (PEER, 40000)})


@pytest.fixture()
def proxy(client, monkeypatch):
    """Переключатель доверия к прокси для проверки client_ip."""
    ctx = get_context()

    def switch(enabled):
        monkeypatch.setattr(ctx, "settings", replace(ctx.settings, trust_proxy=enabled))
    return switch


def test_header_is_ignored_unless_proxy_is_trusted(proxy):
    proxy(False)
    assert client_ip(request_with("10.0.0.1")) == PEER
    assert client_ip(request_with()) == PEER


def test_client_cannot_choose_its_own_address(proxy):
    proxy(True)
    # клиент вписал разрешённый адрес 10.0.0.1, а прокси дописал настоящий — 203.0.113.9
    assert client_ip(request_with("10.0.0.1, 203.0.113.9")) == "203.0.113.9"
    assert client_ip(request_with("203.0.113.9")) == "203.0.113.9"
    assert client_ip(request_with("2001:db8::5")) == "2001:db8::5"
    assert client_ip(request_with()) == PEER                         # заголовка нет — адрес соединения


def test_garbage_in_header_gives_no_address(proxy):
    proxy(True)
    assert client_ip(request_with("10.0.0.1, unknown")) is None       # в журнал и в проверки не попадает мусор


def test_rate_limiter_uses_the_same_rule():
    scope = {"client": (PEER, 40000)}
    headers = Headers({"x-forwarded-for": "10.0.0.1, 203.0.113.9"})
    assert _client_ip(scope, headers, True) == "203.0.113.9"
    assert _client_ip(scope, headers, False) == PEER
