"""F40: безопасные журналы, bounded чтение, ротация и администрирование."""
import io
import json
import logging
import os
import tracemalloc
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from app.core import applog, log_access
from app.core.context import get_context
from app.services import audit
from tests.conftest import call, scalar

PATH = '/admin/logs'


@pytest.fixture
def logdir(client, tmp_path, monkeypatch):
    ctx = get_context()
    monkeypatch.setattr(ctx, 'settings', replace(ctx.settings, log_dir=str(tmp_path)))
    return tmp_path


def entry(message, level='INFO', ts='2026-11-28T20:59:59.999999+00:00', **extra):
    return json.dumps({'ts': ts, 'level': level, 'logger': 'test', 'msg': message, **extra}, ensure_ascii=False) + '\n'


def test_access_validation_and_network(client, admin, make_user, monkeypatch, logdir):
    (logdir / 'afisha.log').write_text(entry('test'), encoding='utf-8')
    for method, path, body in [('GET', PATH, None), ('GET', PATH + '/download', None), ('PUT', PATH + '/level', {'level': 'INFO'})]:
        kw = {} if body is None else {'json': body}
        assert call(client, method, path, **kw).status_code == 401
        for role in ('user', 'organizer', 'moderator'):
            assert call(client, method, path, make_user(role), **kw).status_code == 403
        assert call(client, method, path, make_user('admin', two_factor=False), **kw).json()['code'] == 'two_factor_setup_required'
    for params in ({'page': 0}, {'page_size': 101}, {'level': 'NONSENSE'}, {'date_from': 'bad'},
                   {'date_from': '2026-12-02', 'date_to': '2026-12-01'}, {'q': 'x' * 201}):
        assert call(client, 'GET', PATH, admin, params=params).status_code == 422
    for body in ({}, {'level': 'bad'}, {'level': 'INFO', 'unknown': 1}):
        assert call(client, 'PUT', PATH + '/level', admin, json=body).status_code == 422
    ctx = get_context()
    monkeypatch.setattr(ctx, 'settings', replace(ctx.settings, trust_proxy=True, admin_allowed_ips=['10.0.0.0/8']))
    for method, path in [('GET', PATH), ('GET', PATH + '/download'), ('PUT', PATH + '/level')]:
        kw = {'json': {'level': 'INFO'}} if method == 'PUT' else {}
        r = call(client, method, path, admin, headers={**admin['h'], 'X-Forwarded-For': '203.0.113.5'}, **kw)
        assert r.status_code == 403 and r.json()['code'] == 'ip_not_allowed'


def test_allowlist_redaction_filter_and_zip(client, admin, logdir, tmp_path):
    private = ['real@example.com', '+7 (912) 555-12-34', '4111 1111 1111 1111', 'nested-secret-101',
               'api-secret-101', 'top-bearer-101']
    message = ' '.join(private[:3]) + ' api_key=api-secret-101 Authorization: Bearer top-bearer-101'
    (logdir / 'afisha.log').write_text(entry(message, 'ERROR', nested={'password_hash': private[3]}), encoding='utf-8')
    (logdir / 'afisha.log.1').write_text(entry('older normal', 'INFO', ts='2026-11-28T21:00:00+00:00'), encoding='utf-8')
    outside = tmp_path.parent / ('outside-' + tmp_path.name)
    outside.write_text('FORBIDDEN_CONTENT', encoding='utf-8')
    (logdir / 'afisha.log.2').symlink_to(outside)
    (logdir / 'afisha.log.11').write_text('FORBIDDEN_CONTENT', encoding='utf-8')
    r = call(client, 'GET', PATH, admin, params={'filename': '../../' + outside.name})
    assert r.status_code == 200 and r.headers['cache-control'] == 'no-store'
    assert [x['level'] for x in r.json()['items']] == ['ERROR', 'INFO']
    assert 'FORBIDDEN_CONTENT' not in r.text
    for value in private:
        assert value not in r.text
    assert r.json()['items'][0]['nested']['password_hash'] == '***'
    assert call(client, 'GET', PATH, admin, params={'q': private[3]}).json()['total'] == 0
    assert call(client, 'GET', PATH, admin, params={'level': 'WARNING'}).json()['total'] == 1
    assert call(client, 'GET', PATH, admin, params={'date_to': '2026-11-28'}).json()['total'] == 1
    assert call(client, 'GET', PATH, admin, params={'date_from': '2026-11-29'}).json()['total'] == 1
    before = scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'app_log' AND action = 'export' AND user_id = %s", admin['id'])
    r = call(client, 'GET', PATH + '/download', admin, params={'path': '../../' + outside.name})
    assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'app_log' AND action = 'export' AND user_id = %s", admin['id']) == before + 1
    assert r.status_code == 200 and r.headers['content-type'].startswith('application/zip')
    with zipfile.ZipFile(io.BytesIO(r.content)) as archive:
        assert set(archive.namelist()) == {'afisha.log', 'afisha.log.1', 'manifest.json'}
        text = ''.join(archive.read(name).decode() for name in archive.namelist())
        assert 'FORBIDDEN_CONTENT' not in text and 'older normal' in text
        for value in private:
            assert value not in text
        assert json.loads(archive.read('manifest.json'))['order'] == 'newest_first'


def test_bounded_memory_huge_file_and_skips_oversized_record(client, admin, logdir):
    path = logdir / 'afisha.log'
    with path.open('wb') as out:
        out.truncate(32 * 1024 * 1024)  # большая строка без конца и без аллокации такого размера в процессе
    tracemalloc.start()
    result = applog.read_log(str(logdir))
    _current, read_peak = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    archive = applog.zip_logs(str(logdir))
    _current, zip_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert result['truncated'] and result['items'] == []
    with archive:
        with zipfile.ZipFile(archive) as z:
            assert json.loads(z.read('manifest.json'))['truncated'] is True
    assert read_peak < 4 * 1024 * 1024 and zip_peak < 4 * 1024 * 1024
    path.write_text('X' * (log_access.MAX_LINE_BYTES + 1) + '\n' + entry('safe-new'), encoding='utf-8')
    r = call(client, 'GET', PATH, admin)
    assert r.json()['truncated'] and r.json()['oversized_skipped'] == 1
    assert [x['msg'] for x in r.json()['items']] == ['safe-new']


def test_rotation_after_open_reads_snapshot_not_new_or_external(client, admin, logdir, monkeypatch):
    current = logdir / 'afisha.log'
    current.write_text(entry('old current'), encoding='utf-8')
    (logdir / 'afisha.log.1').write_text(entry('old rotated'), encoding='utf-8')
    original = log_access._reverse_lines
    rotated = []
    def rotate(fh, size, budget):
        if not rotated:
            os.rename(current, logdir / 'afisha.log.2')
            current.write_text(entry('new current'), encoding='utf-8')
            rotated.append(True)
        yield from original(fh, size, budget)
    monkeypatch.setattr(log_access, '_reverse_lines', rotate)
    r = call(client, 'GET', PATH, admin)
    assert [x['msg'] for x in r.json()['items']] == ['old current', 'old rotated']
    assert 'new current' not in r.text


def test_level_change_audit_no_change_and_failure(client, admin, logdir, monkeypatch):
    previous = applog.current_level()
    target = 'ERROR' if previous != 'ERROR' else 'INFO'
    before = scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'app_log_level' AND user_id = %s", admin['id'])
    try:
        r = call(client, 'PUT', PATH + '/level', admin, json={'level': target.lower()})
        assert r.status_code == 200 and r.json() == {'level': target, 'scope': 'process'}
        assert applog.current_level() == target
        assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'app_log_level' AND user_id = %s", admin['id']) == before + 1
        assert call(client, 'PUT', PATH + '/level', admin, json={'level': target}).status_code == 200
        assert scalar("SELECT count(*) FROM audit_log WHERE entity_type = 'app_log_level' AND user_id = %s", admin['id']) == before + 1
        monkeypatch.setattr(audit, 'write', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('audit failed')))
        with pytest.raises(RuntimeError, match='audit failed'):
            call(client, 'PUT', PATH + '/level', admin, json={'level': previous})
        assert applog.current_level() == target
    finally:
        applog.set_level(previous)


def test_formatter_scrubs_structured_fields_and_free_text():
    record = logging.LogRecord('afisha.test', logging.INFO, __file__, 1,
                               'password="secret-quoted" user@example.org +7 (912) 555-12-34 4111 1111 1111 1111', (), None)
    record.path = '/test?api_key=path-secret'
    data = applog.JsonFormatter().format(record)
    for secret in ('secret-quoted', 'user@example.org', '+7 (912) 555-12-34', '4111 1111 1111 1111', 'path-secret'):
        assert secret not in data
    assert json.loads(data)['path'].endswith('***')


def test_reverse_reads_across_chunk_boundaries_and_paginates(client, admin, logdir, monkeypatch):
    monkeypatch.setattr(log_access, 'CHUNK_BYTES', 13)
    rows = [entry('message %03d' % i) for i in range(13)]
    (logdir / 'afisha.log').write_text(''.join(rows), encoding='utf-8')
    a = call(client, 'GET', PATH, admin, params={'page_size': 5, 'page': 1}).json()
    b = call(client, 'GET', PATH, admin, params={'page_size': 5, 'page': 2}).json()
    c = call(client, 'GET', PATH, admin, params={'page_size': 5, 'page': 3}).json()
    assert a['total'] == b['total'] == c['total'] == 13
    assert [r['msg'] for r in a['items'] + b['items'] + c['items']] == ['message %03d' % i for i in reversed(range(13))]


def test_export_failure_audit_does_not_return_logs(client, admin, logdir, monkeypatch):
    (logdir / 'afisha.log').write_text(entry('log content'), encoding='utf-8')
    captured = []
    original = applog.zip_logs
    def track(*args):
        f = original(*args)
        captured.append(f)
        return f
    monkeypatch.setattr(applog, 'zip_logs', track)
    monkeypatch.setattr(audit, 'write', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('audit failed')))
    with pytest.raises(RuntimeError, match='audit failed'):
        call(client, 'GET', PATH + '/download', admin)
    assert captured and captured[0].closed


def test_real_rotation_is_readable_and_masks_known_secrets(client, admin, logdir):
    import logging.handlers
    logger = logging.getLogger('test.rotation.local')
    logger.propagate = False
    logger.setLevel(logging.INFO)
    handler = logging.handlers.RotatingFileHandler(logdir / 'afisha.log', maxBytes=300, backupCount=3, encoding='utf-8')
    handler.setFormatter(applog.JsonFormatter())
    handler.addFilter(applog.SecretFilter())
    logger.addHandler(handler)
    try:
        for i in range(12):
            logger.info('rotation %02d password=long-rotation-secret user=person@example.com', i)
    finally:
        logger.removeHandler(handler)
        handler.close()
    assert (logdir / 'afisha.log.1').exists()
    r = call(client, 'GET', PATH, admin, params={'page_size': 100})
    assert r.status_code == 200 and len(r.json()['items']) >= 2
    assert 'rotation 11' in r.json()['items'][0]['msg']
    assert 'long-rotation-secret' not in r.text and 'person@example.com' not in r.text
    result = call(client, 'GET', PATH + '/download', admin)
    with zipfile.ZipFile(io.BytesIO(result.content)) as z:
        combined = b''.join(z.read(n) for n in z.namelist())
        assert b'long-rotation-secret' not in combined and b'person@example.com' not in combined


def test_all_standard_sensitive_keys_masked_recursively(client, admin, logdir):
    values = {'password': 'pw-value', 'password_hash': 'hash-value', 'refresh_token': 'refresh-value',
              'access_token': 'access-value', 'api_key_encrypted': 'encrypted-value',
              'two_factor_secret': 'totp-value', 'two_factor_secret_enc': 'enc-totp-value',
              'gateway_token': 'gateway-value', 'authorization': 'auth-value', 'x-api-key': 'header-value',
              'refreshTokenHash': 'camel-value',
              'email': 'email-value', 'phone': 'phone-value', 'card_number': 'card-value'}
    (logdir / 'afisha.log').write_text(entry('probe', nested=[values]), encoding='utf-8')
    r = call(client, 'GET', PATH, admin)
    assert r.status_code == 200 and set(r.json()['items'][0]['nested'][0].values()) == {'***'}
    zipped = call(client, 'GET', PATH + '/download', admin)
    with zipfile.ZipFile(io.BytesIO(zipped.content)) as z:
        contents = b''.join(z.read(n) for n in z.namelist()).decode()
    for v in values.values():
        assert v not in r.text and v not in contents


def test_unstructured_or_broken_lines_do_not_disclose_fragments(client, admin, logdir):
    (logdir / 'afisha.log').write_text('password="unterminated-hidden\n' +
        json.dumps('{"password":"escaped-hidden"}') + '\n' + entry('structured-ok'), encoding='utf-8')
    r = call(client, 'GET', PATH, admin)
    assert r.status_code == 200 and r.json()['total'] == 3
    assert 'unterminated-hidden' not in r.text and 'escaped-hidden' not in r.text
    assert [x['msg'] for x in r.json()['items']] == ['structured-ok', '[неструктурированная запись скрыта]',
                                                      '[неструктурированная запись скрыта]']
    with zipfile.ZipFile(io.BytesIO(call(client, 'GET', PATH + '/download', admin).content)) as z:
        text = z.read('afisha.log').decode()
        assert 'unterminated-hidden' not in text and 'escaped-hidden' not in text
