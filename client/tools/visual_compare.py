"""Снимки настоящих Qt-виджетов: прототип и клиент на одном synthetic fixture.

Только диагностический инструмент. Никаких вызовов настоящего HTTP или внешних сервисов.
Запуск: QT_QPA_PLATFORM=offscreen python -m client.tools.visual_compare OUTPUT_DIR
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from PySide6.QtCore import QCoreApplication, QEvent, qVersion
from PySide6.QtWidgets import QApplication
from ux.prototype.app import mock, registry, theme
import ux.prototype.app.screens  # noqa: F401 - реестр страниц прототипа
from ux.prototype.app.context import Ctx
from ux.prototype.app.router import Router
from ux.prototype.app.shell import MainWindow
from ux.prototype.app.state import Session
from client.app.window import Window

DB = mock.db
ZONE = ZoneInfo('Europe/Moscow')


def stamp(value):
    return value.replace(tzinfo=ZONE).isoformat() if value else None


def event_payload(e):
    v = DB.venue(e['venue_id'])
    types = e['types']
    source = None if e['source'] == 'local' else {
        'name': e['source'], 'url': e['source_url'], 'fetched_at': stamp(e['source_updated']), 'stale': False}
    return {'id': e['id'], 'title': e['title'], 'description': e['description'],
            'category_id': e['category_id'], 'category_name': DB.category(e['category_id']),
            'venue_id': e['venue_id'], 'venue_name': v['name'], 'venue_address': v['address'],
            'city_id': v['city_id'], 'city_name': DB.city(v['city_id']),
            'venue': {'id': v['id'], 'name': v['name'], 'address': v['address'],
                      'latitude': v['lat'], 'longitude': v['lon']},
            'start_at': stamp(e['starts_at']), 'end_at': stamp(e['ends_at']), 'status': e['status'],
            'age_limit': e['age'], 'rating_avg': e['rating'], 'rating_count': e['reviews_n'],
            'price_min': str(min(t['price'] for t in types)) if types else None,
            'price_max': str(max(t['price'] for t in types)) if types else None,
            'tickets_available': DB.stock(e), 'image_url': None, 'source': source,
            'organizer': {'name': DB.organizer(e['organizer_id'])},
            'interests': [{'id': i, 'name': DB.interest(i)} for i in e['interests']],
            'reviews': {'rating_avg': e['rating'], 'rating_count': e['reviews_n'],
                        'distribution': {str(k): v for k, v in DB.rating_hist(e['id']).items()}}}


class Vault:
    available = True


class FixtureApi:
    """Используется исключительно в этом сценарии; не является тестом внешней сети."""
    tokens = None
    vault = Vault()

    def request(self, method, path, **kwargs):
        params = kwargs.get('params') or {}
        if path == '/dictionaries':
            return {'cities': [{'id': i, 'name': n, 'timezone': str(ZONE)} for i, n in mock.CITIES],
                    'categories': [{'id': i, 'name': n} for i, n in mock.CATEGORIES],
                    'interests': [{'id': i, 'name': n} for i, n, _ in mock.INTERESTS]}
        if path == '/events':
            events = DB.search_events()
            page = params.get('page', 1); size = 12
            return {'items': [event_payload(e) for e in events[(page-1)*size:page*size]],
                    'page': page, 'page_size': size, 'pages': max(1, -(-len(events)//size)), 'total': len(events)}
        parts = path.strip('/').split('/')
        if len(parts) >= 2 and parts[0] == 'events':
            e = DB.event(int(parts[1]))
            if len(parts) == 2: return event_payload(e)
            if parts[2] == 'ticket-types':
                return {'items': [{'name': t['name'], 'price': str(t['price']), 'quantity_total': t['total'],
                                   'quantity_available': t['total'] - t['sold'],
                                   'sale_status': 'sold_out' if t['total'] == t['sold'] else 'on_sale'} for t in e['types']]}
            if parts[2] == 'reviews':
                page = params.get('page', 1); size = params.get('page_size', 4)
                rows = DB.event_reviews(e['id'])
                items = [{'author': DB.user_name(r['user_id']), 'rating': r['rating'], 'content': r['text'],
                          'created_at': stamp(r['created_at'])} for r in rows[(page-1)*size:page*size]]
                return {'items': items, 'page': page, 'pages': max(1, -(-len(rows)//size)), 'total': len(rows)}
            if parts[2] == 'weather':
                temp, desc = DB.weather(e)
                return {'available': True, 'temperature_max': int(temp.rstrip('°')), 'description': desc,
                        'source': 'Open-Meteo', 'fetched_at': stamp(mock.LAST_SYNC), 'stale': False}
        raise RuntimeError('Unexpected fixture request: ' + path)


class Config:
    def load(self): return ''
    def save(self, _): pass


def wait(app, window):
    deadline = time.monotonic() + 8
    while window.tasks and time.monotonic() < deadline:
        app.processEvents(); QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete); time.sleep(.01)
    if window.tasks: raise RuntimeError('Timed out waiting for client workers')
    for _ in range(20):
        app.processEvents(); QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete); time.sleep(.005)


def grab(app, w, file, size):
    w.show(); app.processEvents(); w.resize(*size)
    for _ in range(20):
        app.processEvents(); QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete); time.sleep(.005)
    if (w.width(), w.height()) != size: raise RuntimeError(f'Wrong widget size: {w.size()} expected {size}')
    pix = w.grab()
    if not pix.save(str(file)): raise RuntimeError(f'Cannot save {file}')
    return {'logical_size': [w.width(), w.height()], 'pixel_size': [pix.width(), pix.height()], 'dpr': pix.devicePixelRatio()}


def main(output):
    out = Path(output); out.mkdir(parents=True, exist_ok=True)
    app = QApplication([]); theme.setup_fonts(app)
    session = Session(); router = Router(session); router.pages.update(registry.PAGES); router.dialogs.update(registry.DIALOGS)
    ctx = Ctx(session, router); session.pending_user = DB.user_by_login('admin')
    proto = MainWindow(ctx)
    client = Window(config_store=Config()); client.api = FixtureApi()
    dictionaries = client.api.request('GET', '/dictionaries')
    client.dictionaries = dictionaries
    client.set_dictionaries(dictionaries)
    client.reg_city.setCurrentIndex(client.reg_city.findData(1))
    client.show(); proto.show(); wait(app, client)
    rows = DB.search_events(); eid = rows[0]['id']
    sizes = [(1024, 768), (1280, 800)]
    records = []
    for mode in ('light', 'dark'):
        theme.apply(app, mode)
        for size in sizes:
            for label, rid, page in [('F01','login',client.login_page), ('F02','register',client.register_page),
                                     ('F03','two_factor',client.code_page), ('F04','password_change',client.password_page),
                                     ('F06','events',client.catalog_page), ('F07','event_details',client.detail_page)]:
                params = {'forced': True} if rid == 'password_change' else ({'event_id': eid} if rid == 'event_details' else {})
                router.current = (rid, params); proto.on_navigated(rid, params)
                if rid == 'events': client.show_catalog()
                elif rid == 'event_details': client.open_event(eid)
                else: client.show_page(page)
                wait(app, client)
                for side, w in [('prototype', proto), ('client', client)]:
                    fn = f'{mode}-{size[0]}x{size[1]}-{label}-{side}.png'
                    records.append({'file': fn, 'theme': mode, 'screen': label, 'side': side, **grab(app, w, out/fn, size)})
            # Сопоставимый длинный текст и табличный режим (изменения только в диагностическом DB).
            first = rows[0]; original = first['title'], first['description']
            first['title'] = 'Длинное название мероприятия с переносом и дополнительными деталями ' * 4
            first['description'] = 'Длинное описание для проверки переноса и высоты. ' * 20
            router.current = ('events', {'mode': 'table'}); proto.on_navigated('events', {'mode': 'table'})
            client.show_catalog(); wait(app, client); client.catalog_page.table_btn.click(); wait(app, client)
            for side, w in [('prototype', proto), ('client', client)]:
                fn = f'{mode}-{size[0]}x{size[1]}-F06-table-long-{side}.png'
                records.append({'file': fn, 'theme': mode, 'screen': 'F06-table-long', 'side': side, **grab(app,w,out/fn,size)})
            router.current = ('event_details', {'event_id': eid}); proto.on_navigated('event_details', {'event_id': eid})
            client.open_event(eid); wait(app, client)
            for side, w in [('prototype', proto), ('client', client)]:
                fn = f'{mode}-{size[0]}x{size[1]}-F07-long-{side}.png'
                records.append({'file': fn, 'theme': mode, 'screen': 'F07-long', 'side': side, **grab(app,w,out/fn,size)})
            for side, w, scroll in [('prototype', proto, proto.scroll), ('client', client, client.page_scroll)]:
                scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
                app.processEvents()
                fn = f'{mode}-{size[0]}x{size[1]}-F07-long-bottom-{side}.png'
                records.append({'file': fn, 'theme': mode, 'screen': 'F07-long-bottom', 'side': side, **grab(app,w,out/fn,size)})
            router.current = ('events', {'mode': 'cards'}); proto.on_navigated('events', {'mode': 'cards'})
            client.show_catalog(); wait(app, client); client.catalog_page.cards_btn.click(); wait(app, client)
            for side, w in [('prototype', proto), ('client', client)]:
                fn = f'{mode}-{size[0]}x{size[1]}-F06-cards-long-{side}.png'
                records.append({'file': fn, 'theme': mode, 'screen': 'F06-cards-long', 'side': side, **grab(app,w,out/fn,size)})
            first['title'], first['description'] = original
    screen = app.primaryScreen()
    info = {'fixture': 'synthetic mock projected to API contract; NO HTTP or external service',
            'git_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
            'git_status': subprocess.check_output(['git', 'status', '--short'], text=True).strip(),
            'qt': qVersion(), 'python': sys.version.split()[0],
            'platform': os.environ.get('QT_QPA_PLATFORM'), 'QT_SCALE_FACTOR': os.environ.get('QT_SCALE_FACTOR', 'default'),
            'available_geometry': [screen.availableGeometry().x(), screen.availableGeometry().y(), screen.availableGeometry().width(), screen.availableGeometry().height()],
            'logical_dpi': screen.logicalDotsPerInch(), 'records': records}
    (out/'manifest.json').write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf8')
    print(f'{len(records)} QWidget screenshots written to {out}')
    client.close(); proto.close()


if __name__ == '__main__':
    main(sys.argv[1])
