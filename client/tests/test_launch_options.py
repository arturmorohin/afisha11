"""Режим выбирается явно и не принимает адрес из среды вместо --server."""
import pytest
from client.app.launch_options import parse_args


def test_no_save_requires_explicit_server_and_ca(monkeypatch):
    monkeypatch.setenv('AFISHA_SERVER_URL', 'https://environment.test')
    for args in (['--no-save-settings'], ['--no-save-settings', '--ca-bundle', 'ca.pem'],
                 ['--no-save-settings', '--server', 'https://example.test'],
                 ['--no-save-settings', '--server', 'https://example.test', '--ca-bundle', 'ca.pem', '--config-file', 'x']):
        with pytest.raises(SystemExit): parse_args(args)
    args = parse_args(['--no-save-settings', '--server', 'https://example.test', '--ca-bundle', 'ca.pem', '--vault-namespace', 'a'*32])
    assert args.no_save_settings and args.server == 'https://example.test' and args.ca_bundle == 'ca.pem'
    assert parse_args([]).server == 'https://environment.test'
