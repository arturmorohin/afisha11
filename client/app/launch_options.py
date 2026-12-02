"""Параметры запуска без зависимости от Qt."""
import argparse
import os
import re


def parse_args(argv=None):
    p = argparse.ArgumentParser(description='Афиша 11 — настольный клиент')
    p.add_argument('--server', default=None)
    p.add_argument('--ca-bundle', default=None, help='Путь к доверенному корневому сертификату')
    p.add_argument('--config-file', default=None, help='Отдельный файл настроек для расходной проверки')
    p.add_argument('--vault-namespace', default=None, help='32 hex символа пространства расходной проверки')
    p.add_argument('--no-save-settings', action='store_true', help='Явный режим без чтения и сохранения настроек')
    args = p.parse_args(argv)
    if args.no_save_settings:
        if not args.server or not args.ca_bundle or args.config_file is not None:
            p.error('--no-save-settings требует явные --server и --ca-bundle и несовместим с --config-file')
    elif args.server is None:
        args.server = os.environ.get('AFISHA_SERVER_URL', '')
    if args.vault_namespace is not None and (
            not re.fullmatch(r'[a-f0-9]{32}', args.vault_namespace) or not args.server
            or (not args.config_file and not args.no_save_settings)):
        p.error('Тестовому keyring требуются 32 hex namespace, --server и изоляция настроек')
    return args
