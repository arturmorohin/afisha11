"""Опциональный воспроизводимый порядок для диагностики зависимостей тестов.

Пример: pytest -p tests.order_seed_plugin --order-seed=20261128
Это не делает общую тестовую БД изолированной и не предназначено для pytest-xdist.
"""
import hashlib


def pytest_addoption(parser):
    parser.addoption("--order-seed", default=None, help="Переупорядочить тесты по стабильному хешу seed и nodeid")


def pytest_collection_modifyitems(config, items):
    seed = config.getoption("--order-seed")
    if seed is not None:
        def order(item):
            return hashlib.sha256((seed + "\0" + item.nodeid).encode("utf-8")).digest(), item.nodeid
        items.sort(key=order)
