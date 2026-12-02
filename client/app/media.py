"""Внешняя афиша и ссылки карточки, без передачи данных сеанса."""
import ipaddress
import math
import socket
from urllib.parse import urlsplit, urlunsplit

import certifi
import urllib3

MAX_POSTER_BYTES = 4 * 1024 * 1024


def external_https(value):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 33 for c in value):
        return None
    try:
        parts = urlsplit(value)
        if (parts.scheme.lower() != 'https' or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.port not in (None, 443)):
            return None
        host = parts.hostname.encode('idna').decode('ascii').lower().rstrip('.')
        if not host or host == 'localhost' or host.endswith('.localhost'):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            pass
        return urlunsplit(('https', parts.netloc, parts.path or '/', parts.query, parts.fragment))
    except (ValueError, UnicodeError):
        return None


def map_url(latitude, longitude):
    try:
        if isinstance(latitude, bool) or isinstance(longitude, bool):
            return None
        lat, lon = float(latitude), float(longitude)
        if not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            return None
        return f'https://www.openstreetmap.org/?mlat={lat:.6f}&mlon={lon:.6f}#map=16/{lat:.6f}/{lon:.6f}'
    except (TypeError, ValueError, OverflowError):
        return None



def map_tile(latitude, longitude, zoom=15):
    """URL одного тайла OSM и положение маркера; полюса Mercator недоступны."""
    if not map_url(latitude, longitude) or not isinstance(zoom, int) or not 0 <= zoom <= 19:
        return None
    lat, lon = float(latitude), float(longitude)
    if abs(lat) > 85.05112878:
        return None
    n = 1 << zoom
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    x = min(max(x, 0.0), math.nextafter(float(n), 0.0))
    y = min(max(y, 0.0), math.nextafter(float(n), 0.0))
    tx, ty = int(x), int(y)
    return f'https://tile.openstreetmap.org/{zoom}/{tx}/{ty}.png', (x - tx, y - ty)

def fetch_poster(value, *, resolver=None, pool_factory=None):
    """Явно разрешённый пользователем запрос; IP закреплён после DNS-проверки.

    Отдельное соединение без cookies, proxy, API-токенов и редиректов. TLS
    проверяет исходный hostname, а не закреплённый IP. Не пишет данные на диск.
    """
    url = external_https(value)
    if not url:
        raise ValueError('Адрес афиши недопустим.')
    parts = urlsplit(url)
    host = parts.hostname.encode('idna').decode('ascii').lower().rstrip('.')
    resolver = resolver or socket.getaddrinfo
    pool_factory = pool_factory or urllib3.HTTPSConnectionPool
    pool = response = None
    try:
        addresses = resolver(host, 443, type=socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(item[4][0]) for item in addresses]
        if not ips or any(not ip.is_global for ip in ips):
            raise ValueError('Адрес афиши не является публичным.')
        pool = pool_factory(str(ips[0]), port=443, cert_reqs='CERT_REQUIRED', ca_certs=certifi.where(),
                            assert_hostname=host, server_hostname=host, retries=False,
                            timeout=urllib3.Timeout(connect=4, read=10))
        path = urlunsplit(('', '', parts.path or '/', parts.query, ''))
        response = pool.request('GET', path, headers={'Host': '[' + host + ']' if ':' in host else host,
                                         'Accept': 'image/png, image/jpeg, image/webp', 'Accept-Encoding': 'identity',
                                         'User-Agent': 'Afisha11Desktop/1.0 (https://github.com/arturmorohin/afisha11)'},
                                redirect=False, preload_content=False, retries=False)
        if response.status != 200:
            raise ValueError('Афиша недоступна.')
        mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
        if mime not in ('image/png', 'image/jpeg', 'image/webp'):
            raise ValueError('Формат афиши не поддерживается.')
        data = response.read(MAX_POSTER_BYTES + 1, decode_content=False)
        if not data or len(data) > MAX_POSTER_BYTES:
            raise ValueError('Афиша пуста или слишком велика.')
        return data
    except (OSError, urllib3.exceptions.HTTPError):
        raise ValueError('Не удалось загрузить афишу по защищённому соединению.') from None
    finally:
        if response is not None:
            response.close()
        if pool is not None:
            pool.close()
