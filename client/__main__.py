"""Запуск: python -m client [--server https://...] [--ca-bundle путь]."""
import sys

from .app.launch_options import parse_args


def main():
    args = parse_args()
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    from ux.prototype.app import theme
    from .app.window import Window
    from .app.config import ConfigStore
    app = QApplication(sys.argv[:1])
    theme.setup_fonts(app)
    theme.apply(app, 'light')
    window = Window(args.server, ca_bundle=args.ca_bundle or True,
                    config_store=ConfigStore(args.config_file) if args.config_file else None,
                    vault_namespace=args.vault_namespace, no_save_settings=args.no_save_settings,
                    geometry_settings=QSettings('Afisha11', 'Acceptance-' + args.vault_namespace if args.vault_namespace else 'Desktop'))
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
