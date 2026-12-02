"""Небольшие проверки без GUI; не печатает секреты и не трогает чужой keyring."""
import argparse
import sys
import requests
from client.app.api import Vault


def main():
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['api', 'vault-available', 'vault-clean', 'geometry-clean'])
    p.add_argument('--url', required=True)
    p.add_argument('--namespace', required=True)
    p.add_argument('--ca')
    args = p.parse_args()
    if args.action == 'api':
        if not args.ca:
            raise ValueError('CA required')
        with requests.Session() as session:
            session.trust_env = False
            ready = session.get(args.url + '/api/v1/health/ready', verify=args.ca, timeout=5)
            ready.raise_for_status()
            assert ready.json()['schema_version'] == 'V019'
            events = session.get(args.url + '/api/v1/events', params={'page_size': 1}, verify=args.ca, timeout=5)
            events.raise_for_status()
            assert events.json()['total'] > 0
            try:
                session.get(args.url + '/api/v1/health', verify=True, timeout=5)
            except requests.exceptions.SSLError:
                pass
            else:
                raise ValueError('untrusted CA unexpectedly accepted')
        print('API=PASS')
    elif args.action == 'geometry-clean':
        import re
        if not re.fullmatch(r'[a-f0-9]{32}', args.namespace): raise ValueError('invalid namespace')
        from PySide6.QtCore import QSettings
        settings = QSettings('Afisha11', 'Acceptance-' + args.namespace)
        settings.clear(); settings.sync()
        if settings.status() != QSettings.NoError: return 1
        print('GEOMETRY_CLEAN=PASS')
    else:
        vault = Vault(args.url, args.namespace)
        if not vault.available:
            print('KEYRING=UNAVAILABLE')
            return 2
        if args.action == 'vault-clean':
            if not vault.clear() or vault.load() is not None or not vault.available:
                print('KEYRING_CLEAN=FAIL')
                return 1
            print('KEYRING_CLEAN=PASS')
        else:
            print('KEYRING_AVAILABLE=PASS')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        # Ошибка может содержать секреты и пути: в REPORT только категория.
        print('PROBE=FAIL', file=sys.stderr)
        sys.exit(1)
