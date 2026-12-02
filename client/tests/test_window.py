"""Компонентные тесты Qt. Запускать на ОС с рабочими библиотеками Qt."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame
from client.app.window import Window
from ux.prototype.app.widgets.basic import ClickableFrame


class Vault:
    available = False


class Api:
    vault = Vault()
    tokens = None
    def request(self, method, path, **kwargs):
        if path == '/dictionaries':
            return {'cities': [{'id': 1, 'name': 'Город', 'timezone': 'Europe/Moscow'}],
                    'categories': [{'id': 2, 'name': 'Музыка'}], 'interests': []}
        if path == '/events':
            return {'page': 1, 'pages': 1, 'total': 1, 'items': [{'id': 17, 'title': 'Тестовый концерт',
                'start_at': '2026-12-15T14:00:00Z', 'city_id': 1, 'city_name': 'Город', 'price_min': '300.00'}]}
        if path == '/events/17/ticket-types':
            return {'event_id': 17, 'items': [{'name': 'Стандарт', 'price': '300', 'quantity_total': 10, 'quantity_available': 3, 'sale_status': 'on_sale'}]}
        if path == '/events/17/reviews':
            return {'items': [], 'page': 1, 'pages': 0, 'total': 0}
        if path == '/events/17/weather':
            return {'available': False, 'message': 'Прогноз пока недоступен'}
        if path == '/events/17':
            return {'id': 17, 'title': 'Тестовый концерт', 'start_at': '2026-12-15T14:00:00Z',
                    'end_at': '2026-12-15T16:00:00Z', 'city_id': 1, 'city_name': 'Город',
                    'venue': {'name': 'Зал', 'address': 'Адрес'}, 'age_limit': 12,
                    'status': 'published', 'description': 'Описание', 'price_min': '300.00',
                    'source': {'name': 'Поставщик', 'fetched_at': None, 'stale': None}}
        raise AssertionError(path)


def test_registration_validation_does_not_lose_input(qtbot, tmp_path):
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win); win.show(); win.api = Api(); win.show_register()
    win.reg_inputs['login'][0].setText('!')
    win.reg_inputs['full_name'][0].setText('Имя')
    win.submit_register()
    assert win.reg_inputs['login'][0].text() == '!'
    assert win.reg_inputs['login'][1].text()
    assert win.reg_inputs['full_name'][1].text()


def test_catalog_and_detail_components(qtbot, tmp_path):
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win); win.show(); win.api = Api(); win.show_catalog()
    qtbot.waitUntil(lambda: win.result_info.text() == 'Найдено: 1', timeout=5000)
    item = win.findChild(ClickableFrame, 'event_card_17')
    assert item is not None and item.title_label.testAttribute(Qt.WA_TransparentForMouseEvents)
    qtbot.mouseClick(item, Qt.LeftButton)
    qtbot.waitUntil(lambda: win.detail_title.text() == 'Тестовый концерт', timeout=5000)
    assert 'Источник: Поставщик' in win.detail_screen.ctx.source_info
    assert 'Получено: Неизвестно' in win.detail_screen.ctx.source_info
    assert 'состояние неизвестно' in win.detail_screen.ctx.source_info
    qtbot.waitUntil(lambda: win.ticket_table.rowCount() == 1, timeout=5000)
    assert win.ticket_table.item(0, 0).text() == 'Стандарт'
    assert win.ticket_table.item(0, 1).text() == '300\u00a0₽'
    assert win.detail_screen.db.review_state == 'Пока нет опубликованных отзывов.'
    assert win.ticket_table.isVisible() and win.ticket_table.rowCount() == 1
    assert 'Доступно 3 из 10' in win.ticket_stock_text.text() and win.ticket_stock_bar.value() == 3
    qtbot.waitUntil(lambda: 'Прогноз пока недоступен' in win.detail_weather.text(), timeout=5000)


def test_repeated_login_and_close_during_mutation(qtbot, tmp_path):
    import threading
    from client.app.config import ConfigStore
    class SlowApi(Api):
        def __init__(self):
            self.started = threading.Event(); self.release = threading.Event(); self.calls = 0
        def login(self, login, password):
            self.calls += 1; self.started.set(); self.release.wait(5)
            return {'two_factor_required': True, 'challenge_token': 'test-challenge'}
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); api = SlowApi(); win.api = api; win.show_login()
    win.login_name.setText('synthetic'); win.login_password.setText('synthetic')
    win.submit_login(); qtbot.waitUntil(api.started.is_set, timeout=3000)
    win.submit_login(); win.show_catalog()
    assert api.calls == 1 and win.stack.currentWidget() is win.login_page
    assert not win.close() and win.isVisible()
    api.release.set()
    qtbot.waitUntil(lambda: win.stack.currentWidget() is win.code_page, timeout=5000)
    assert api.calls == 1


def test_late_result_after_navigation_is_ignored(qtbot, tmp_path):
    import threading
    from client.app.config import ConfigStore
    class SlowApi(Api):
        def __init__(self): self.started = threading.Event(); self.release = threading.Event()
        def request(self, method, path, **kwargs):
            if path == '/dictionaries':
                self.started.set(); self.release.wait(5)
            return super().request(method, path, **kwargs)
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); api = SlowApi(); win.api = api; win.show_catalog()
    qtbot.waitUntil(api.started.is_set, timeout=3000)
    win.show_login(); api.release.set()
    qtbot.waitUntil(lambda: not win.tasks, timeout=5000)
    assert win.stack.currentWidget() is win.login_page
    assert not win.dictionaries


def test_worker_delivers_callbacks_in_gui_thread(qtbot):
    from PySide6.QtCore import QThread
    from PySide6.QtWidgets import QApplication
    from client.app.worker import start
    import threading
    main_id = threading.get_ident()
    called = []
    def work():
        return threading.get_ident()
    def done(worker_id):
        called.append((worker_id, threading.get_ident(), QThread.currentThread() == QApplication.instance().thread()))
    task = start(work, done, lambda e: called.append(e))
    qtbot.waitUntil(lambda: bool(called), timeout=5000)
    assert called[0][0] != main_id and called[0][1] == main_id and called[0][2]
    assert task is not None


def test_server_422_fields_preserve_registration_input(qtbot, tmp_path):
    from client.app.api import Problem
    from client.app.config import ConfigStore
    class Reject(Api):
        def register(self, data):
            raise Problem(422, 'Ошибка', 'Проверьте поля', 'req-safe', fields={'email': 'Адрес занят'})
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Reject(); win.show(); win.show_register()
    values = {'login': 'sample_user', 'email': 'sample@example.test', 'full_name': 'Имя Фамилия', 'password': 'Пароль123'}
    for name, value in values.items(): win.reg_inputs[name][0].setText(value)
    win.reg_confirm.setText(values['password'])
    win.reg_agree.setChecked(True)
    win.submit_register()
    qtbot.waitUntil(lambda: win.reg_inputs['email'][1].text() == 'Адрес занят', timeout=5000)
    assert {name: widgets[0].text() for name, widgets in win.reg_inputs.items()} == values
    assert 'req-safe' in win.notice.text()


def test_gui_errors_and_request_id(qtbot, tmp_path):
    from client.app.api import Problem
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    for status in (401, 403, 422, 500, 0):
        win.show_problem(Problem(status, 'Ошибка', 'Безопасное сообщение', 'safe-id'))
        assert 'Безопасное сообщение' in win.notice.text() and 'safe-id' in win.notice.text()


def test_invalid_totp_and_password_fields_do_not_clear_input(qtbot, tmp_path):
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.code_input.setText('12'); win.submit_code()
    assert win.code_error.text() and win.code_input.text() == '12'
    win.current_password.setText('synthetic'); win.new_password.setText('x'); win.submit_password()
    assert win.new_password_error.text() and win.current_password.text() == 'synthetic' and win.new_password.text() == 'x'


def test_acceptance_mode_rejects_server_change(qtbot, tmp_path):
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json'))
    qtbot.addWidget(win)
    win.vault_namespace = 'a'*32; win.acceptance_url = 'https://127.0.0.1:22450'
    win.server_input.setText('https://other.example.test')
    win.connect_server()
    assert 'адрес сервера менять нельзя' in win.notice.text()


def test_cancelled_queued_delivery_never_updates_widgets(qtbot):
    import threading
    from client.app.worker import Delivery
    cancelled = threading.Event()
    called = []
    delivery = Delivery(lambda value: called.append(('ok', value)),
                        lambda value: called.append(('error', value)),
                        lambda: called.append(('finished', None)), cancelled)
    cancelled.set()
    delivery.deliver_result('old result')
    delivery.deliver_error('old error')
    delivery.deliver_finished()
    assert called == [('finished', None)]


def test_catalog_latest_result_wins_even_if_previous_result_is_already_queued(qtbot, tmp_path):
    import threading
    from client.app.config import ConfigStore
    class SlowCatalog(Api):
        def __init__(self): self.first = threading.Event(); self.release = threading.Event(); self.calls = 0
        def request(self, method, path, **kwargs):
            if path == '/events':
                self.calls += 1
                if self.calls == 1:
                    self.first.set(); self.release.wait(5)
                    title = 'Старый результат'
                else:
                    title = 'Новый результат'
                return {'page': 1, 'pages': 1, 'total': 1, 'items': [{'id': 1, 'title': title}]}
            return super().request(method, path, **kwargs)
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    api = SlowCatalog(); win.api = api; win.dictionaries = {'cities': []}; win.show(); win.show_page(win.catalog_page)
    win.load_events(1); qtbot.waitUntil(api.first.is_set, timeout=3000)
    win.load_events(1); api.release.set()
    qtbot.waitUntil(lambda: not win.tasks, timeout=5000)
    result = win.findChild(ClickableFrame, 'event_card_1')
    assert result and 'Новый результат' in result.title_label.text()


def test_gui_responsive_and_close_during_read(qtbot, tmp_path):
    import threading
    from PySide6.QtCore import QTimer
    from client.app.config import ConfigStore
    started, release, finished, heartbeat = threading.Event(), threading.Event(), threading.Event(), []
    class SlowApi(Api):
        def request(self, method, path, **kwargs):
            started.set()
            try:
                release.wait(5)
                return super().request(method, path, **kwargs)
            finally:
                finished.set()
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = SlowApi(); win.show(); win.show_catalog()
    try:
        qtbot.waitUntil(started.is_set, timeout=3000)
        QTimer.singleShot(0, lambda: heartbeat.append(True))
        qtbot.waitUntil(lambda: bool(heartbeat), timeout=1000)
        assert not finished.is_set() and win.tasks  # запрос ещё работает
        assert win.close() and not win.isVisible()
    finally:
        release.set()
        qtbot.waitUntil(lambda: not win.tasks, timeout=5000)
        if started.is_set():
            assert finished.is_set()


def test_login_network_errors_preserve_form_and_request_id(qtbot, tmp_path):
    from client.app.api import Problem
    from client.app.config import ConfigStore
    class Reject(Api):
        def __init__(self, status): self.status = status
        def login(self, name, password):
            fields = {'login': 'Проверьте логин'} if self.status == 422 else {}
            raise Problem(self.status, 'Ошибка', 'Попробуйте снова', 'test-request', fields=fields)
    for status in (401, 403, 422, 500, 0):
        win = Window(config_store=ConfigStore(tmp_path / f'{status}.json')); qtbot.addWidget(win)
        win.api = Reject(status); win.show(); win.show_login()
        win.login_name.setText('sample'); win.login_password.setText('sample-password')
        win.submit_login()
        qtbot.waitUntil(lambda: not win.tasks, timeout=5000)
        assert win.login_name.text() == 'sample' and win.login_password.text() == 'sample-password'
        assert win.stack.currentWidget() is win.login_page and 'test-request' in win.notice.text()
        if status == 422: assert win.login_name_error.text() == 'Проверьте логин'
        win.close()


def test_revoked_restore_continues_as_guest_without_discarding_catalog(qtbot, tmp_path, monkeypatch):
    from client.app.api import Problem
    from client.app.config import ConfigStore
    class Expired(Api):
        url = 'https://example.test'
        def request(self, method, path, **kwargs):
            if path == '/health': return {'status': 'ok'}
            return super().request(method, path, **kwargs)
        def restore(self): raise Problem(401, 'Сеанс завершён', 'Войдите снова')
    monkeypatch.setattr('client.app.window.Vault', lambda *args: Vault())
    monkeypatch.setattr('client.app.window.ApiClient', lambda *args, **kwargs: Expired())
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); win.server_input.setText('https://example.test'); win.connect_server()
    qtbot.waitUntil(lambda: win.result_info.text() == 'Найдено: 1', timeout=5000)
    assert win.shell_context.session.role == 'guest' and 'отозван' in win.storage_notice.text()


def test_saved_filter_roundtrip_uses_api_and_preserves_inputs_on_error(qtbot, tmp_path, monkeypatch):
    from client.app.config import ConfigStore
    from PySide6.QtWidgets import QMessageBox
    class FilterApi(Api):
        tokens = {'access_token': 'token'}
        def __init__(self): self.filters = []
        def request(self, method, path, **kwargs):
            if path == '/me/filters' and method == 'GET': return self.filters[:]
            if path == '/me/filters' and method == 'POST':
                self.filters.append({'id': 12, **kwargs['payload']}); return self.filters[-1]
            if path == '/me/filters/12' and method == 'DELETE': self.filters.clear(); return None
            return super().request(method, path, **kwargs)
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    api = FilterApi(); win.api = api; win.dictionaries = {'cities': []}; win.show(); win.show_page(win.catalog_page)
    win.search.setText('концерт'); win.catalog_page.f_pto.setValue(3000)
    win.open_save_filter_dialog(); win.filter_dialog.name_edit.setText('Концерты'); win.filter_dialog.save_fn(); qtbot.waitUntil(lambda: win.saved_filters.count() == 2, timeout=5000)
    assert api.filters[0]['filter_params']['price_max'] == '3000'
    win.search.clear(); win.catalog_page.f_pto.setValue(0); win.saved_filters.setCurrentIndex(1); win.apply_filter()
    assert win.search.text() == 'концерт' and win.catalog_page.f_pto.value() == 3000
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.Yes)
    win.delete_filter(); qtbot.waitUntil(lambda: win.saved_filters.count() == 1, timeout=5000)
    assert not api.filters


def test_setup_retry_requires_confirmation(qtbot, tmp_path, monkeypatch):
    from client.app.config import ConfigStore
    from PySide6.QtWidgets import QMessageBox
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    calls = []
    monkeypatch.setattr(win, 'begin_setup', lambda: calls.append('setup'))
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.No)
    win.retry_setup(); assert not calls
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.Yes)
    win.retry_setup(); assert calls == ['setup']


def test_empty_catalog_has_no_fictitious_pages(qtbot, tmp_path):
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); win.render_events({'page': 1, 'pages': 0, 'total': 0, 'items': []})
    assert 'ничего не найдено' in win.result_info.text()
    assert win.pager.total == 0 and win.pager.page == 1 and win.pager.lay.itemAt(0).widget().text() == 'Нет записей'


def test_queued_catalog_read_keeps_its_original_server(qtbot, tmp_path, monkeypatch):
    from client.app.config import ConfigStore
    class NamedApi(Api):
        def __init__(self, name): self.name = name; self.calls = []
        def request(self, method, path, **kwargs): self.calls.append(path); return {'source': self.name}
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    first, second = NamedApi('first'), NamedApi('second')
    win.api = first; pending = []
    monkeypatch.setattr(win, 'run_async', lambda action, *args, **kwargs: pending.append(action))
    win.load_events(1); win.api = second
    assert pending[0]() == {'source': 'first'}
    assert first.calls == ['/events'] and not second.calls


def test_fields_and_catalog_controls_have_readable_accessible_names(qtbot, tmp_path):
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    assert win.server_input.accessibleName() == 'Адрес сервера'
    assert win.login_name.accessibleName() == 'Логин или e-mail'
    assert win.reg_inputs['full_name'][0].accessibleName() == 'Регистрация: имя и фамилия'
    assert win.catalog_page.f_from.accessibleName() == 'Дата с'
    assert win.filters['city_id'].accessibleName() == 'Город'
    assert win.sort.accessibleName() == 'Сортировка'


def test_detail_media_links_and_summary_are_bound_to_event(qtbot, tmp_path, monkeypatch):
    from client.app.config import ConfigStore
    from PySide6.QtWidgets import QMessageBox
    from PySide6.QtGui import QDesktopServices
    import client.app.window as module
    opened = []
    monkeypatch.setattr(QDesktopServices, 'openUrl', lambda url: opened.append(url.toString()) or True)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.Yes)
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); win.api = Api(); win.show_catalog()
    qtbot.waitUntil(lambda: win.result_info.text() == 'Найдено: 1', timeout=5000)
    data = win.api.request('GET', '/events/17')
    data.update(image_url='https://example.test/a.png', source_url='https://example.test/event',
                reviews={'rating_avg': 4.5, 'rating_count': 1, 'distribution': {'1': 0, '2': 0, '3': 0, '4': 0, '5': 1}})
    data['venue'].update(latitude=63.56, longitude=53.69)
    win.show_page(win.detail_page); win.render_detail(data)
    assert win.detail_screen.poster_button.isEnabled() and win.map_button.isEnabled() and win.detail_screen.source_button.isEnabled()
    assert win.detail_screen.db.rating_hist(17)[5] == 1
    win.open_event_map(); win.open_event_source()
    assert opened[0].startswith('https://www.openstreetmap.org/') and opened[1] == 'https://example.test/event'
    win.open_event(17)
    qtbot.waitUntil(lambda: win.detail_title.text() == 'Тестовый концерт', timeout=5000)
    assert not win.map_button.isEnabled() and not win.detail_screen.ctx.source_url and not win.detail_screen.ctx.poster_url


def test_detail_failure_clears_loading_and_poster_failure_is_visible(qtbot, tmp_path, monkeypatch):
    from client.app.api import Problem
    from client.app.config import ConfigStore
    from PySide6.QtWidgets import QMessageBox
    import client.app.window as module
    class Missing(Api):
        def request(self, method, path, **kwargs):
            if path == '/events/404': raise Problem(status=404, title='Не найдено')
            return super().request(method, path, **kwargs)
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); win.api = Missing(); win.open_event(404)
    qtbot.waitUntil(lambda: win.detail_title.text() == 'Мероприятие не найдено', timeout=5000)
    assert win.detail_page.layout().count() == 1
    win.render_detail(win.api.request('GET', '/events/17'))
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.Yes)
    def fail(_): raise ValueError('Не удалось загрузить афишу')
    monkeypatch.setattr(module, 'fetch_poster', fail)
    win.poster_url = 'https://example.test/a.png'; win.load_poster()
    qtbot.waitUntil(lambda: win.notice.text() == 'Не удалось загрузить афишу', timeout=5000)


def test_geometry_round_trip_and_page_scroll(qtbot, tmp_path):
    from PySide6.QtCore import QSettings
    from client.app.config import ConfigStore
    settings = QSettings(str(tmp_path / 'window.ini'), QSettings.IniFormat)
    first = Window(config_store=ConfigStore(tmp_path / 'client.json'), geometry_settings=settings)
    qtbot.addWidget(first); first.show(); first.resize(1200, 800); assert first.close()
    second = Window(config_store=ConfigStore(tmp_path / 'client.json'), geometry_settings=settings)
    qtbot.addWidget(second); second.show()
    screen = second.windowHandle().screen().availableGeometry()
    assert second.minimumWidth() == min(1024, screen.width())
    assert second.minimumHeight() == min(768, screen.height())
    assert second.page_scroll.widget() is second.stack
    assert not settings.value('window/geometry').isEmpty()


def test_map_tile_loading_draws_marker_and_handles_failure(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QMessageBox
    from client.app.config import ConfigStore
    import client.app.window as module
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.Yes)
    image = QImage(256, 256, QImage.Format_ARGB32); image.fill(QColor('lightgray'))
    buf = QBuffer(); assert buf.open(QIODevice.WriteOnly); assert image.save(buf, 'PNG'); payload = bytes(buf.data())
    calls = []
    monkeypatch.setattr(module, 'fetch_poster', lambda url: calls.append(url) or payload)
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); win.api = Api(); win.show_page(win.detail_page)
    data = win.api.request('GET', '/events/17'); data['venue'].update(latitude=63.56, longitude=53.69)
    win.render_detail(data); win.load_event_map()
    qtbot.waitUntil(lambda: win.map_image.image is not None, timeout=5000)
    assert calls[0].startswith('https://tile.openstreetmap.org/')
    assert win.map_image.accessibleDescription() == 'Карта площадки загружена'
    monkeypatch.setattr(module, 'fetch_poster', lambda _: b'broken')
    win.load_event_map()
    qtbot.waitUntil(lambda: 'неподдерживаемый размер' in win.map_image.text(), timeout=5000)


def test_catalog_table_sort_csv_and_keyboard_search(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from client.app.config import ConfigStore
    import csv
    class Recording(Api):
        def __init__(self): self.queries = []
        def request(self, method, path, **kwargs):
            if path == '/events': self.queries.append(kwargs.get('params', {}))
            data = super().request(method, path, **kwargs)
            if path == '/events': data['items'][0]['title'] = '=1+2'
            return data
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); api = Recording(); win.api = api; win.show_catalog()
    qtbot.waitUntil(lambda: win.result_info.text() == 'Найдено: 1', timeout=5000)
    win.catalog_page.set_mode('table'); win.event_table.selectRow(0)
    path = tmp_path / 'events.csv'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *args: (str(path), 'CSV (*.csv)'))
    win.export_selected_events()
    with path.open(encoding='utf-8-sig', newline='') as stream: rows = list(csv.reader(stream))
    assert rows[1][0] == "'=1+2"
    win.event_table.clearSelection(); win.export_selected_events()
    assert path.is_file()
    win.results_current = False; win.export_selected_events()
    assert 'Обновите каталог' in win.notice.text()
    win.results_current = True
    assert 'page_size' not in api.queries[-1]  # значение по умолчанию выбирает сервер
    win.sort_event_column(0)
    qtbot.waitUntil(lambda: any(q.get('sort') == 'title' for q in api.queries), timeout=5000)
    win.search.setFocus(); qtbot.keyClicks(win.search, 'jazz')
    qtbot.waitUntil(lambda: any(q.get('q') == 'jazz' for q in api.queries), timeout=5000)
    win.event_table.row_activated.emit(win.event_table.view[0])
    qtbot.waitUntil(lambda: win.detail_title.text() == 'Тестовый концерт', timeout=5000)


def test_debounced_filter_validation_does_not_steal_focus(qtbot, tmp_path):
    from client.app.config import ConfigStore
    from PySide6.QtCore import QDate
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); win.api = Api(); win.show_catalog()
    qtbot.waitUntil(lambda: win.result_info.text() == 'Найдено: 1', timeout=5000)
    win.catalog_page.f_from.setDate(QDate(2030, 3, 20))
    win.catalog_page.f_to.setDate(QDate(2030, 3, 1))
    win.search.setFocus()
    qtbot.waitUntil(lambda: 'Начало периода позже конца' in win.notice.text(), timeout=3000)
    assert win.search.hasFocus()


def test_filter_action_rows_can_wrap(qtbot, tmp_path):
    from client.app.config import ConfigStore
    from PySide6.QtWidgets import QDateEdit, QSpinBox
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Api(); win.resize(1024, 768); win.show(); win.show_catalog()
    qtbot.waitUntil(lambda: bool(win.catalog_page.isVisible()), timeout=5000)
    assert isinstance(win.catalog_page.f_from, QDateEdit) and isinstance(win.catalog_page.f_pfrom, QSpinBox)
    assert win.catalog_page.f_from.calendarPopup()


def test_review_pages_fetch_from_original_event(qtbot, tmp_path):
    from client.app.config import ConfigStore
    class Reviews(Api):
        def __init__(self): self.calls = []
        def request(self, method, path, **kwargs):
            if path == '/events/17/reviews':
                page = kwargs.get('params', {}).get('page', 1); self.calls.append(page)
                return {'items': [{'rating': 5, 'content': f'Отзыв {page}'}], 'page': page, 'pages': 2, 'total': 2}
            return super().request(method, path, **kwargs)
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); win.api = Reviews(); win.open_event(17)
    qtbot.waitUntil(lambda: win.review_pages == 2, timeout=5000)
    assert win.detail_screen.db.reviews[0]['content'] == 'Отзыв 1'
    win.load_reviews(2); qtbot.waitUntil(lambda: win.review_page == 2, timeout=5000)
    assert win.detail_screen.db.reviews[0]['content'] == 'Отзыв 2' and win.api.calls == [1, 2]


def test_large_dpi_small_logical_screen_is_scrollable(qtbot, tmp_path):
    from PySide6.QtCore import QRect
    from client.app.config import ConfigStore
    class Screen:
        def availableGeometry(self): return QRect(0, 0, 960, 540)
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.update_screen_bounds(Screen())
    assert win.minimumWidth() == 960 and win.minimumHeight() == 540
    assert win.width() <= 960 and win.height() <= 540 and win.page_scroll.widget() is win.stack


def test_explicit_no_save_never_touches_config_and_shows_notice(qtbot, monkeypatch):
    class ForbiddenConfig:
        def load(self): raise AssertionError('must not read')
        def save(self, url): raise AssertionError('must not write')
    class Connected(Api):
        url = 'https://example.test'
        def request(self, method, path, **kwargs):
            return {'status': 'ok'} if path == '/health' else super().request(method, path, **kwargs)
        def restore(self): return None
    monkeypatch.setattr('client.app.window.Vault', lambda *args: Vault())
    monkeypatch.setattr('client.app.window.ApiClient', lambda *args, **kwargs: Connected())
    win = Window('https://example.test', ca_bundle='explicit-ca.pem', config_store=ForbiddenConfig(), no_save_settings=True)
    qtbot.addWidget(win); win.show()
    assert 'не читается и не сохраняется' in win.storage_notice.text()
    qtbot.waitUntil(lambda: win.result_info.text() == 'Найдено: 1', timeout=5000)
    assert 'не читается и не сохраняется' in win.storage_notice.text()
    assert 'сеанс только до закрытия' in win.storage_notice.text()


def test_prototype_event_cards_wrap_and_grid_does_not_overlap(qtbot, tmp_path):
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.resize(1024, 768); win.show(); win.api = Api(); win.show_page(win.catalog_page)
    long_title = 'Очень длинное название мероприятия с несколькими словами ' * 5
    items = [{'id': i, 'title': long_title + str(i), 'city_name': 'Город', 'price_min': '10'} for i in range(1, 7)]
    win.render_events({'page': 1, 'pages': 1, 'total': len(items), 'items': items})
    qtbot.waitUntil(lambda: bool(all(win.result_layout.itemAt(i).widget().isVisible() for i in range(len(items)))), timeout=5000)
    qtbot.waitUntil(lambda: not win.result_layout.itemAt(0).geometry().intersects(win.result_layout.itemAt(1).geometry()), timeout=5000)
    for index in range(len(items)):
        item = win.result_layout.itemAt(index); widget = item.widget()
        assert isinstance(widget, ClickableFrame)
        assert widget.height() >= widget.heightForWidth(widget.width())
        assert widget.title_label.height() >= widget.title_label.heightForWidth(widget.title_label.width())
        for other in range(index):
            assert not item.geometry().intersects(win.result_layout.itemAt(other).geometry())
    win.resize(1280, 800)
    qtbot.waitUntil(lambda: win.result_layout.cols(win.results.width()) >= 2, timeout=5000)
    assert win.result_layout.count() == len(items)


def test_auth_and_detail_use_separate_prototype_sections(qtbot, tmp_path):
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win); win.show(); win.api = Api()
    win.show_login()
    assert not win.side.isVisible() and not win.topbar.isVisible()
    assert win.login_page.findChild(QFrame) is not None
    win.open_event(17)
    qtbot.waitUntil(lambda: win.detail_title.text() == 'Тестовый концерт', timeout=5000)
    assert win.side.isVisible() and win.topbar.isVisible()
    assert win.detail_description.text() == 'Описание'
    assert 'Источник: Поставщик' in win.detail_screen.ctx.source_info
    assert win.detail_screen.detail_price.text() == '300\u00a0₽'


def test_auth_views_derive_from_prototype_and_use_live_navigation(qtbot, tmp_path):
    from client.app.config import ConfigStore
    from PySide6.QtWidgets import QLabel
    from client.app.prototype_views import (LiveLoginScreen, LiveRegisterScreen,
                                             LiveTwoFactorScreen, LivePasswordChangeScreen)
    from ux.prototype.app.widgets.basic import Field, StrengthBar
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Api(); win.show(); win.show_login()
    login = win.login_page.findChild(LiveLoginScreen)
    register = win.register_page.findChild(LiveRegisterScreen)
    code = win.code_page.findChild(LiveTwoFactorScreen)
    password = win.password_page.findChild(LivePasswordChangeScreen)
    assert all((login, register, code, password))
    assert all(screen.maximumWidth() == 560 for screen in (login, register, code, password))
    assert len(login.findChildren(Field)) == 2
    assert len(register.findChildren(Field)) == 6 and register.findChild(StrengthBar)
    assert code.findChild(Field) and password.findChild(StrengthBar)
    qtbot.mouseClick(login.binds['login.register'], Qt.LeftButton)
    assert win.stack.currentWidget() is win.register_page
    qtbot.mouseClick(register.binds['register.to_login'], Qt.LeftButton)
    assert win.stack.currentWidget() is win.login_page
    assert not any('Демо-доступ' in x.text() for x in login.findChildren(QLabel))


def test_live_catalog_and_details_are_prototype_adaptations(qtbot, tmp_path):
    from client.app.config import ConfigStore
    from client.app.prototype_views import LiveEventsScreen, LiveEventDetailsScreen
    from ux.prototype.app.screens.catalog import EventsScreen, EventDetailsScreen
    from ux.prototype.app.widgets.table import DataTable
    from ux.prototype.app.widgets.basic import Field
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Api(); win.show(); win.show_catalog()
    assert isinstance(win.catalog_page, LiveEventsScreen)
    assert LiveEventsScreen.build is EventsScreen.build and LiveEventDetailsScreen.build is EventDetailsScreen.build
    assert len(win.catalog_page.findChildren(Field)) == 5
    assert win.catalog_page.binds['events.save_filter']
    qtbot.waitUntil(lambda: win.result_info.text() == 'Найдено: 1', timeout=5000)
    win.open_event(17)
    qtbot.waitUntil(lambda: bool(hasattr(win, 'ticket_table') and win.ticket_table.rowCount() == 1), timeout=5000)
    assert isinstance(win.detail_screen, LiveEventDetailsScreen)
    assert isinstance(win.ticket_table, DataTable)
    assert [win.ticket_table.item(0, i).text() for i in range(3)] == ['Стандарт', '300\u00a0₽', '3']
    assert win.ticket_table.view[0]['state'][0] == 'В продаже'
    assert win.ticket_table.contextMenuPolicy() == Qt.NoContextMenu
    win.shell_context.router.go('events')
    assert win.stack.currentWidget() is win.catalog_page


def test_ticket_table_long_content_wraps_and_can_scroll(qtbot):
    from client.app.prototype_views import TicketTable
    table = TicketTable(); qtbot.addWidget(table)
    table.resize(420, 300); table.show()
    long = 'Очень длинное название билетной категории с подробным описанием ' * 8
    table.set_ticket_rows([(long, '1234.00 ₽', '42', 'Продажа не началась')])
    qtbot.waitUntil(lambda: table.rowHeight(0) > 44, timeout=5000)
    assert table.item(0, 0).text() == long and table.item(0, 0).toolTip() == long
    assert table.horizontalScrollBarPolicy() == Qt.ScrollBarAsNeeded
    assert table.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded
    assert table.rowHeight(0) <= table.height() or table.verticalScrollBar().maximum() > 0
    table.set_ticket_rows([(str(i) + long, '12.00 ₽', '1', 'В продаже') for i in range(40)])
    qtbot.waitUntil(lambda: table.height() == 720, timeout=5000)
    assert table.verticalScrollBar().maximum() > 0
    table.set_ticket_rows([('A', '300.00 ₽', '11', 'В продаже'), ('B', '12.00 ₽', '3', 'В продаже')])
    table.sort_by(1)
    assert table.item(0, 0).text() == 'B'
    table.sort_by(2)
    assert table.item(0, 0).text() == 'B'


def test_both_themes_block_one_layout_and_long_detail(qtbot, tmp_path):
    from PySide6.QtWidgets import QApplication
    from client.app.config import ConfigStore
    from ux.prototype.app import theme
    from ux.prototype.app.screens.common import TwoCol
    from ux.prototype.app.widgets.basic import Field
    app = QApplication.instance()
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Api(); win.show()
    try:
        for name in ('light', 'dark'):
            theme.apply(app, name)
            for width in (1024, 1280):
                win.resize(width, 768)
                for page in (win.configure_page, win.login_page, win.register_page, win.code_page,
                             win.password_page, win.setup_page):
                    assert win.show_page(page)
                    qtbot.waitUntil(lambda: bool(page.isVisible()), timeout=5000)
                    for field in page.findChildren(Field):
                        qtbot.waitUntil(lambda: bool(field.widget.width() > 0 and field.widget.height() >= field.widget.minimumSizeHint().height()), timeout=5000)
                win.show_page(win.catalog_page)
                long = 'Длинное название мероприятия и площадки ' * 8
                win.render_events({'page': 1, 'pages': 1, 'total': 1,
                                   'items': [{'id': 1, 'title': long, 'venue_name': long}]})
                qtbot.waitUntil(lambda: bool(win.result_layout.itemAt(0).widget().isVisible()), timeout=5000)
                card = win.result_layout.itemAt(0).widget()
                qtbot.waitUntil(lambda: bool(card.width() > 100 and card.title_label.height() >= card.title_label.heightForWidth(card.title_label.width())), timeout=5000)
                win.catalog_page.set_mode('table')
                assert win.event_table.item(0, 0).text() == long
                assert win.event_table.item(0, 0).toolTip() == long
                win.catalog_page.set_mode('cards')
                win.show_page(win.detail_page)
                win.render_detail({'id': 17, 'title': long, 'description': long,
                                   'venue': {'name': long, 'address': long},
                                   'organizer': {'name': long}, 'status': 'cancelled'})
                from PySide6.QtWidgets import QLabel
                address = next(x for x in win.detail_screen.findChildren(QLabel) if x.text().endswith(long) and x is not win.detail_description and x is not win.detail_title)
                qtbot.waitUntil(lambda: address.height() >= address.heightForWidth(address.width()), timeout=5000)
                assert win.detail_screen.e['status'] == 'cancelled'
                qtbot.waitUntil(lambda: win.detail_title.height() >= win.detail_title.heightForWidth(win.detail_title.width()), timeout=5000)
                assert win.detail_description.text() == long
                assert isinstance(win.detail_page.findChild(TwoCol), TwoCol)
                qtbot.waitUntil(lambda: not win.tasks, timeout=5000)
    finally:
        theme.apply(app, 'light')


def test_api_pager_navigation_and_failure_restore(qtbot, tmp_path):
    from client.app.api import Problem
    from client.app.config import ConfigStore
    class Paging(Api):
        def request(self, method, path, **kwargs):
            if path != '/events': return super().request(method, path, **kwargs)
            page = kwargs['params']['page']
            if page == 3: raise Problem(status=503, title='Недоступно')
            return {'page': page, 'pages': 4, 'page_size': 1, 'total': 4,
                    'items': [{'id': page, 'title': f'Мероприятие {page}'}]}
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Paging(); win.show(); win.show_catalog()
    qtbot.waitUntil(lambda: bool(win.pager.page == 1 and hasattr(win.pager, 'next_btn') and win.pager.next_btn.isEnabled()), timeout=5000)
    assert 'Показано 1–1 из 4' in win.pager.lay.itemAt(0).widget().text()
    qtbot.mouseClick(win.pager.next_btn, Qt.LeftButton)
    qtbot.waitUntil(lambda: bool(win.page == 2 and win.pager.isEnabled()), timeout=5000)
    assert 'Показано 2–2 из 4' in win.pager.lay.itemAt(0).widget().text()
    qtbot.mouseClick(win.pager.next_btn, Qt.LeftButton)
    qtbot.waitUntil(lambda: 'Не удалось загрузить каталог' in win.result_info.text(), timeout=5000)
    assert win.pager.page == 2 and win.pager.isEnabled() and not win.results_current


def test_unbroken_long_text_does_not_force_detail_or_card_width(qtbot, tmp_path):
    from client.app.config import ConfigStore
    from PySide6.QtWidgets import QLabel
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Api(); win.show(); win.resize(1024, 768); win.show_page(win.catalog_page)
    long = 'Ж' * 600
    win.render_events({'page': 1, 'pages': 1, 'total': 1,
                       'items': [{'id': 1, 'title': long, 'venue_name': long}]})
    card = win.result_layout.itemAt(0).widget()
    qtbot.waitUntil(lambda: bool(card.isVisible()), timeout=5000)
    qtbot.waitUntil(lambda: card.width() < 1024, timeout=5000)
    qtbot.waitUntil(lambda: card.title_label.height() >= card.title_label.heightForWidth(card.title_label.width()), timeout=5000)
    assert card.title_label.text() == long
    from PySide6.QtWidgets import QPushButton
    venue_button = next(w for w in card.findChildren(QPushButton) if w.text() == long)
    assert long in venue_button.toolTip() and not venue_button.isEnabled()
    win.show_page(win.detail_page)
    win.render_detail({'id': 17, 'title': long, 'description': long, 'venue': {'name': long, 'address': long}})
    qtbot.waitUntil(lambda: win.detail_title.text() == long, timeout=5000)
    qtbot.waitUntil(lambda: bool(win.detail_title.isVisible() and 50 < win.detail_title.width() < 1024), timeout=5000)
    qtbot.waitUntil(lambda: win.detail_title.height() >= win.detail_title.heightForWidth(win.detail_title.width()), timeout=5000)
    qtbot.waitUntil(lambda: win.detail_description.height() >= win.detail_description.heightForWidth(win.detail_description.width()), timeout=5000)
    assert win.detail_description.text() == long
    qtbot.waitUntil(lambda: not win.tasks, timeout=5000)


def test_password_confirmations_are_local_and_preserve_api_payload(qtbot, tmp_path):
    from client.app.config import ConfigStore
    class Capture(Api):
        def __init__(self): self.sent = []
        def register(self, data):
            self.sent.append(('register', dict(data)))
            return {'user': {'login': data['login']}}
        def request(self, method, path, **kwargs):
            if path == '/auth/password':
                self.sent.append(('password', kwargs['payload']))
                return {}
            return super().request(method, path, **kwargs)
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.show(); api = Capture(); win.api = api; win.show_register()
    values = {'login': 'sample_user', 'email': 'sample@example.test', 'full_name': 'Имя Фамилия', 'password': 'Пароль123'}
    for name, value in values.items(): win.reg_inputs[name][0].setText(value)
    win.reg_agree.setChecked(True)
    win.reg_confirm.setText('Не совпадает'); win.submit_register()
    assert win.reg_confirm_error.text() and api.sent == []
    win.reg_confirm.setText(values['password']); win.submit_register()
    qtbot.waitUntil(lambda: bool(api.sent), timeout=5000)
    assert api.sent[0] == ('register', values)
    qtbot.waitUntil(lambda: not win.tasks, timeout=5000)
    win.show_page(win.password_page)
    win.current_password.setText('Старый123'); win.new_password.setText('Новый123')
    win.confirm_password.setText('Другой123'); win.submit_password()
    assert win.confirm_password_error.text() and len(api.sent) == 1
    win.confirm_password.setText('Новый123'); win.submit_password()
    qtbot.waitUntil(lambda: len(api.sent) == 2, timeout=5000)
    assert api.sent[1] == ('password', {'current_password': 'Старый123', 'new_password': 'Новый123'})
    qtbot.waitUntil(lambda: not win.tasks, timeout=5000)


def test_auth_uses_prototype_build_and_consent_is_not_bypassed(qtbot, tmp_path):
    from client.app.config import ConfigStore
    from client.app.prototype_views import (LiveLoginScreen, LiveRegisterScreen,
                                             LiveTwoFactorScreen, LivePasswordChangeScreen)
    from ux.prototype.app.screens.auth import LoginScreen, RegisterScreen, TwoFactorScreen, PasswordChangeScreen
    for adapted, original in ((LiveLoginScreen, LoginScreen), (LiveRegisterScreen, RegisterScreen),
                              (LiveTwoFactorScreen, TwoFactorScreen), (LivePasswordChangeScreen, PasswordChangeScreen)):
        assert adapted.build is original.build
    class Capture(Api):
        def __init__(self): self.sent = []
        def register(self, payload): self.sent.append(dict(payload)); return {'user': {}}
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    api = Capture(); win.api = api; win.show(); win.show_register()
    for name, value in {'login':'sample_user', 'email':'sample@example.test',
                        'full_name':'Имя Фамилия', 'password':'Пароль123'}.items():
        win.reg_inputs[name][0].setText(value)
    win.reg_confirm.setText('Пароль123')
    win.submit_register()
    assert not api.sent and win.reg_agree_error.isVisible()
    win.reg_city.addItem('Город из справочника', 42); win.reg_city.setCurrentIndex(1)
    win.reg_agree.setChecked(True); win.submit_register()
    qtbot.waitUntil(lambda: bool(api.sent), timeout=5000)
    assert api.sent[0]['city_id'] == 42


def test_live_shell_is_prototype_without_mock_routes_or_connection_in_sidebar(qtbot, tmp_path):
    from client.app.config import ConfigStore
    from ux.prototype.app.shell import MainWindow
    from PySide6.QtWidgets import QPushButton
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Api(); win.show(); win.show_catalog()
    assert isinstance(win.shell, MainWindow)
    assert win.shell.side_lay is not None and win.shell.crumb_lay is not None
    qtbot.waitUntil(lambda: any(b.isVisible() and b.text() == 'Каталог мероприятий'
                                for b in win.side.findChildren(QPushButton)), timeout=5000)
    texts = [b.text() for b in win.side.findChildren(QPushButton) if b.isVisible()]
    assert 'Каталог мероприятий' in texts and 'Подключение' not in texts
    assert all('демо' not in t.lower() for t in texts)
    assert win.shell_context.router.go('venues') is None
    assert win.stack.currentWidget() is win.catalog_page
    win.show_configuration()
    assert win.stack.currentWidget() is win.configure_page


def test_catalog_uses_original_build_and_api_calendar_filters(qtbot, tmp_path):
    from PySide6.QtCore import QDate
    from client.app.config import ConfigStore
    from client.app.prototype_views import LiveEventsScreen
    from ux.prototype.app.screens.catalog import EventsScreen
    assert LiveEventsScreen.build is EventsScreen.build
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Api(); win.show(); win.show_page(win.catalog_page)
    screen = win.catalog_page
    screen.f_from.setDate(QDate(2027, 1, 2)); screen.f_to.setDate(QDate(2027, 1, 5))
    screen.f_pfrom.setValue(500); screen.f_pto.setValue(3000)
    screen.f_age.setCurrentIndex(screen.f_age.findData(12)); screen.f_free.setChecked(True)
    params = win.catalog_params(2)
    assert params['date_from'] == '2027-01-02' and params['date_to'] == '2027-01-05'
    assert params['price_min'] == '500' and params['price_max'] == '3000'
    assert params['age_max'] == '12' and params['has_tickets'] == 'true'
    assert screen.f_from.calendarPopup()


def test_auth_scroll_ignores_hidden_detail_height(qtbot, tmp_path):
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Api(); win.show(); win.resize(1280, 800); win.open_event(17)
    qtbot.waitUntil(lambda: not win.tasks, timeout=5000)
    win.show_register()
    qtbot.waitUntil(lambda: win.page_scroll.verticalScrollBar().maximum() == 0, timeout=5000)
    assert win.page_scroll.viewport().width() == win.page_scroll.width()


def test_navigation_resets_scroll_for_new_page(qtbot, tmp_path):
    from client.app.config import ConfigStore
    win = Window(config_store=ConfigStore(tmp_path / 'client.json')); qtbot.addWidget(win)
    win.api = Api(); win.show(); win.open_event(17)
    qtbot.waitUntil(lambda: not win.tasks, timeout=5000)
    win.render_detail({'id': 17, 'title': 'Тест', 'description': 'Описание ' * 1000})
    qtbot.waitUntil(lambda: win.page_scroll.verticalScrollBar().maximum() > 100, timeout=5000)
    win.page_scroll.verticalScrollBar().setValue(100)
    win.show_catalog()
    assert win.page_scroll.verticalScrollBar().value() == 0
