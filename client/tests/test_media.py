import socket
import pytest
from client.app.media import MAX_POSTER_BYTES, external_https, fetch_poster, map_tile, map_url


def test_https_validation_and_map_coordinates():
    for value in ('http://example.test/', 'https://u:p@example.test/', 'https://localhost/a',
                  'https://127.0.0.1/', 'https://[::1]/', 'https://example.test:444/', 'https://x/\n', None):
        assert external_https(value) is None
    assert external_https('https://example.test/poster.png')
    assert map_url(63.56, 53.69).startswith('https://www.openstreetmap.org/?mlat=63.560000&mlon=53.690000')
    for a, b in ((None, 2), (91, 1), ('nan', 0), (0, 'inf'), (True, 1)):
        assert map_url(a, b) is None


def dns(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]


class Response:
    status = 200
    headers = {'Content-Type': 'image/png'}
    def __init__(self, payload=b'poster'): self.payload = payload; self.closed = False
    def read(self, n, decode_content=False): return self.payload[:n]
    def close(self): self.closed = True


class Pool:
    def __init__(self, host, response, **kwargs): self.host = host; self.options = kwargs; self.response = response; self.closed = False
    def request(self, *args, **kwargs): self.request_args = args; self.request_options = kwargs; return self.response
    def close(self): self.closed = True


def test_poster_connection_is_pinned_verified_and_has_no_credentials():
    response = Response(); pools = []
    def factory(host, **options):
        pools.append(Pool(host, response, **options)); return pools[-1]
    assert fetch_poster('https://example.test/a.png?x=1', resolver=dns, pool_factory=factory) == b'poster'
    pool = pools[0]
    assert pool.host == '8.8.8.8' and pool.options['server_hostname'] == pool.options['assert_hostname'] == 'example.test'
    assert pool.options['cert_reqs'] == 'CERT_REQUIRED' and pool.request_options['redirect'] is False
    assert pool.request_args == ('GET', '/a.png?x=1') and pool.request_options['headers'] == {'Host': 'example.test', 'Accept': 'image/png, image/jpeg, image/webp', 'Accept-Encoding': 'identity', 'User-Agent': 'Afisha11Desktop/1.0 (https://github.com/arturmorohin/afisha11)'}
    assert pool.closed and response.closed


def test_poster_rejects_private_dns_redirect_type_and_size():
    private = lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.168.1.1', 443))]
    with pytest.raises(ValueError): fetch_poster('https://example.test/a', resolver=private)
    for response in (Response(b'x' * (MAX_POSTER_BYTES + 1)), Response(b''), Response()):
        if response.payload == b'poster' and response is not None:
            if response.headers == {'Content-Type': 'image/png'}: response.headers = {'Content-Type': 'text/html'}
        with pytest.raises(ValueError): fetch_poster('https://example.test/a', resolver=dns, pool_factory=lambda host, **kw: Pool(host, response, **kw))
    redirect = Response(); redirect.status = 302
    with pytest.raises(ValueError): fetch_poster('https://example.test/a', resolver=dns, pool_factory=lambda host, **kw: Pool(host, redirect, **kw))


def test_map_tile_is_fixed_provider_and_bounded():
    url, marker = map_tile(63.56, 53.69)
    assert url.startswith('https://tile.openstreetmap.org/15/')
    assert all(0 <= x < 1 for x in marker)
    assert map_tile(90, 0) is None and map_tile('nan', 1) is None
    url, marker = map_tile(0, 180)
    assert all(0 <= x < 1 for x in marker)
