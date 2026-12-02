"""Компонентные тесты Qt. Запускать на ОС с рабочими библиотеками Qt."""
from PySide6.QtCore import Qt
from client.app.window import Window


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
    item = win.findChild(type(win.prev), 'event_17')
    assert item is not None
    qtbot.mouseClick(item, Qt.LeftButton)
    qtbot.waitUntil(lambda: win.detail_title.text() == 'Тестовый концерт', timeout=5000)
    assert 'Источник: Поставщик' in win.detail_text.text()
    assert 'Получено: Неизвестно' in win.detail_text.text()
    assert 'состояние неизвестно' in win.detail_text.text()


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
