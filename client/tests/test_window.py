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


def test_registration_validation_does_not_lose_input(qtbot):
    win = Window(); qtbot.addWidget(win); win.show(); win.api = Api(); win.show_register()
    win.reg_inputs['login'][0].setText('!')
    win.reg_inputs['full_name'][0].setText('Имя')
    win.submit_register()
    assert win.reg_inputs['login'][0].text() == '!'
    assert win.reg_inputs['login'][1].text()
    assert win.reg_inputs['full_name'][1].text()


def test_catalog_and_detail_components(qtbot):
    win = Window(); qtbot.addWidget(win); win.show(); win.api = Api(); win.show_catalog()
    qtbot.waitUntil(lambda: win.result_info.text() == 'Найдено: 1', timeout=5000)
    item = win.findChild(type(win.prev), 'event_17')
    assert item is not None
    qtbot.mouseClick(item, Qt.LeftButton)
    qtbot.waitUntil(lambda: win.detail_title.text() == 'Тестовый концерт', timeout=5000)
    assert 'Источник: Поставщик' in win.detail_text.text()
    assert 'Получено: Неизвестно' in win.detail_text.text()
    assert 'состояние неизвестно' in win.detail_text.text()
