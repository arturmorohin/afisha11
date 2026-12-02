"""Запуск: python -m client [--server https://...] [--ca-bundle путь]."""
import argparse
import os
import sys

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from ux.prototype.app import theme
from .app.window import Window
from .app.config import ConfigStore


def main():
    parser = argparse.ArgumentParser(description='Афиша 11 — настольный клиент')
    parser.add_argument('--server', default=os.environ.get('AFISHA_SERVER_URL', ''))
    parser.add_argument('--ca-bundle', default=None, help='Путь к доверенному корневому сертификату')
    parser.add_argument('--config-file', default=None, help='Отдельный файл настроек для расходной проверки')
    parser.add_argument('--vault-namespace', default=None, help='32 hex символа пространства расходной проверки')
    args = parser.parse_args()
    if args.vault_namespace is not None:
        import re
        if not re.fullmatch(r'[a-f0-9]{32}', args.vault_namespace) or not args.config_file or not args.server:
            parser.error('Тестовому keyring требуются 32 hex namespace, --server и отдельный --config-file')
    app = QApplication(sys.argv[:1])
    theme.setup_fonts(app)
    theme.apply(app, 'light')
    window = Window(args.server, ca_bundle=args.ca_bundle or True,
                    config_store=ConfigStore(args.config_file) if args.config_file else None,
                    vault_namespace=args.vault_namespace,
                    geometry_settings=QSettings('Afisha11', 'Acceptance-' + args.vault_namespace if args.vault_namespace else 'Desktop'))
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
