"""Запуск: python -m client [--server https://...] [--ca-bundle путь]."""
import argparse
import os
import sys

from PySide6.QtWidgets import QApplication
from ux.prototype.app import theme
from .app.window import Window


def main():
    parser = argparse.ArgumentParser(description='Афиша 11 — настольный клиент')
    parser.add_argument('--server', default=os.environ.get('AFISHA_SERVER_URL', ''))
    parser.add_argument('--ca-bundle', default=None, help='Путь к доверенному корневому сертификату')
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    theme.setup_fonts(app)
    theme.apply(app, 'light')
    window = Window(args.server, ca_bundle=args.ca_bundle or True)
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
