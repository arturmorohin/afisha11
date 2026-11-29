"""Ограниченная диагностика официального набора; не является адаптером проекта."""
import json
import re
import signal
import ssl
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

BASE = 'https://opendata.mkrf.ru/opendata/7705851331-events/'
CAP = 256 * 1024

class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlsplit(newurl)
        if u.scheme != 'https' or u.netloc != 'opendata.mkrf.ru':
            raise ValueError('редирект вне HTTPS-хоста Минкультуры запрещён')
        return super().redirect_request(req, fp, code, msg, headers, newurl)

opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context()), SafeRedirect())
def alarm(*_):
    raise TimeoutError('общий таймаут 25 секунд')
signal.signal(signal.SIGALRM, alarm)

def get(label, url):
    print('\n---', label, '---', flush=True)
    signal.alarm(25)
    try:
        req = Request(url, headers={'User-Agent': 'afisha11-diagnostic/1.0',
                      'Accept-Encoding': 'identity', 'Range': f'bytes=0-{CAP-1}'})
        with opener.open(req, timeout=10) as r:
            print('HTTP:', r.status)
            for h in ('Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges', 'Last-Modified', 'ETag'):
                if r.headers.get(h): print(h + ':', r.headers[h])
            data = r.read(CAP + 1)
            complete = len(data) <= CAP
            if r.status == 206:
                match = re.fullmatch(r'bytes 0-(\d+)/(\d+)', r.headers.get('Content-Range', ''))
                complete = bool(match and int(match.group(2)) == len(data) and int(match.group(1)) + 1 == len(data)) and complete
            print('Получено байт:', len(data), '; полный ответ:', complete)
            return data[:CAP], complete
    except HTTPError as e:
        print('СТОП: HTTP', e.code)
    except Exception as e:
        print('СТОП:', type(e).__name__, str(e)[:250])
    finally:
        signal.alarm(0)
    raise SystemExit(1)

def walk(x, path=''):
    if isinstance(x, dict):
        for k, v in x.items(): yield from walk(v, path + '.' + str(k))
    elif isinstance(x, list):
        yield path, x
        for v in x[:3]: yield from walk(v, path + '[]')
    else: yield path, x

def summary(obj):
    n = 0
    for p, v in walk(obj):
        if re.search(r'author|contact|phone|email|organizer|description|image|gallery', p, re.I): continue
        key = p.rsplit('.', 1)[-1].lower()
        if key in ('id', '_id', 'name', 'title', 'start', 'end', 'startdate', 'enddate',
                   'coordinates', 'sysname', 'address', 'city', 'region') and (
            isinstance(v, (str, int, float)) or (key == 'coordinates' and isinstance(v, list))):
            print(p, '=', str(v)[:120]); n += 1
            if n == 40: break
    if not n: print('Подходящие поля автоматически не распознаны.')

raw, complete = get('Паспорт meta.json', BASE + 'meta.json')
if not complete:
    raise SystemExit('СТОП: паспорт больше лимита; JSON не разбирался.')
try:
    meta = json.loads(raw)
except (ValueError, UnicodeDecodeError):
    raise SystemExit('СТОП: паспорт не распознан как JSON.')
links = []
for p, v in walk(meta):
    if (re.search(r'date|modified|updated|version|format', p, re.I) and isinstance(v, (str, int, float))
            and not str(v).startswith(('https://', 'http://'))):
        print(p, '=', str(v)[:250])
    if isinstance(v, str):
        u = urlsplit(urljoin(BASE, v))
        if (u.scheme == 'https' and u.netloc == 'opendata.mkrf.ru' and not u.query
                and re.search(r'/7705851331-events/data-[^/]+\.(jsons|json|csv)$', u.path, re.I)):
            links.append(u.geturl())
if links:
    url = links[0]
    print('\nСсылка из паспорта (актуальность версии требует проверки):', url)
    data, complete = get('Начало файла данных', url)
    try:
        obj = json.loads(data) if complete else json.loads(data.split(b'\n', 1)[0])
        summary(obj)
    except (ValueError, UnicodeDecodeError):
        print('Образец автоматически не разобран: возможно, файл обрезан, сжат или имеет другой формат.')
else:
    print('Прямая ссылка data-*.json/jsons/csv в паспорте не найдена; файл не запрашивался.')

api, complete = get('Пробный API v1 без ключа, l=5 (маршрут не подтверждён)',
                    'https://opendata.mkrf.ru/v1/events/%24/%24?l=5')
if not complete:
    raise SystemExit('СТОП: ответ API обрезан; JSON не разбирался.')
try:
    summary(json.loads(api))
except (ValueError, UnicodeDecodeError):
    raise SystemExit('СТОП: ответ API не распознан как JSON.')
