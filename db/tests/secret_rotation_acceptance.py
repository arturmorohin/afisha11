#!/usr/bin/env python3
"""Проверка offline-ротации в двух временных БД тестового кластера (PGHOST и pg_* в PATH)."""
import argparse
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import uuid

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'db/tools'))
import rotate_secret_key as rotation  # noqa: E402

spec = importlib.util.spec_from_file_location('backup_acceptance', ROOT / 'db/tests/backup_restore_acceptance.py')
acc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acc)


class FailAfterUserUpdate:
    def __init__(self, conn):
        self.conn = conn
    def __getattr__(self, name):
        return getattr(self.conn, name)
    def execute(self, statement, *args, **kwargs):
        if isinstance(statement, str) and 'UPDATE afisha.api_source SET api_key_encrypted' in statement:
            raise RuntimeError('injected failure after first table')
        return self.conn.execute(statement, *args, **kwargs)


def secret_state(conn, key):
    return conn.execute("""SELECT (SELECT pgp_sym_decrypt(two_factor_secret_enc,%s) FROM afisha.user_account WHERE login='backup_buyer'),
        (SELECT pgp_sym_decrypt(api_key_encrypted,%s) FROM afisha.api_source WHERE code='nominatim')""", (key,key)).fetchone()


def run_interactive(source, reference, dump, old, new):
    # PTY нужен только для локального приёмочного теста, ключи не попадают в argv.
    import pty
    import select
    import time
    pid, fd = pty.fork()
    if pid == 0:
        env = os.environ.copy()
        env['AFISHA_OWNER_DSN'] = 'postgresql://afisha_owner@/' + source + '?host=' + env['PGHOST']
        os.execve(sys.executable, [sys.executable, str(ROOT / 'db/tools/rotate_secret_key.py'),
                                  '--backup', str(dump), '--backup-db', reference], env)
    captured = bytearray()
    try:
        for prompt, answer in [('ROTATE:', 'ROTATE'), ('Старый ключ:', old), ('Новый ключ:', new), ('Повторите новый ключ:', new)]:
            deadline = time.monotonic() + 30
            marker = prompt.encode('utf-8')
            while marker not in captured:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                    raise RuntimeError('Нет ожидаемого приглашения команды ротации')
                captured.extend(os.read(fd, 4096))
            os.write(fd, (answer + '\n').encode('utf-8'))
        while True:
            ready = select.select([fd], [], [], 30)[0]
            if not ready:
                raise RuntimeError('Таймаут команды ротации')
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            captured.extend(chunk)
        _, status = os.waitpid(pid, 0)
        if os.waitstatus_to_exitcode(status) != 0:
            raise RuntimeError('Команда ротации завершилась с ошибкой; её вывод не раскрывается')
        assert old.encode() not in captured and new.encode() not in captured
    finally:
        os.close(fd)


def login_after_rotation(source, new):
    script = r"""
from fastapi.testclient import TestClient
from app.core import security
from app.main import create_app
with TestClient(create_app()) as client:
    response=client.post('/api/v1/auth/login', json={'login':'backup_buyer','password':'Test12345'})
    assert response.status_code == 200 and response.json().get('two_factor_required')
    response=client.post('/api/v1/auth/2fa/verify', json={'challenge_token':response.json()['challenge_token'],
                         'code':security.totp_at('JBSWY3DPEHPK3PXP')})
    assert response.status_code == 200
    access=response.json()['access_token']
    assert client.get('/api/v1/me', headers={'Authorization':'Bearer '+access}).status_code == 200
"""
    with tempfile.TemporaryDirectory(prefix='a11-key-login-') as directory:
        env = os.environ.copy()
        env.update({'AFISHA_DB_DSN': f'postgresql+psycopg://afisha_app@/{source}?host={env["PGHOST"]}',
                    'AFISHA_SECRET_KEY': new, 'AFISHA_JWT_SECRET': 'discardable-jwt-key-for-tests-012345',
                    'AFISHA_SCHEDULER': '0', 'AFISHA_RATE_LIMIT': '0', 'AFISHA_AUTH_RATE_LIMIT': '0',
                    'AFISHA_ENV': 'dev', 'AFISHA_NO_AUTOAPP': '1', 'AFISHA_LOG_DIR': directory,
                    'AFISHA_DATA_DIR': directory + '/data'})
        acc.cmd(sys.executable, '-c', script, cwd=ROOT / 'server', env=env)
        logs = Path(directory, 'afisha.log').read_text(encoding='utf-8')
        assert new not in logs and 'JBSWY3DPEHPK3PXP' not in logs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--admin-user', default='postgres')
    a = ap.parse_args()
    if not os.environ.get('PGHOST'):
        ap.error('PGHOST должен указывать на тестовый PostgreSQL')
    suffix = uuid.uuid4().hex[:10]
    source, reference = 'a11_keys_' + suffix, 'a11_keybak_' + suffix
    old, new = 'test-only-key', 'new-test-only-key-0123456789'
    created = []
    with tempfile.TemporaryDirectory(prefix='a11-key-backup-') as directory:
        try:
            with acc.connect(a.admin_user, 'postgres') as c:
                c.autocommit = True
                c.execute(sql.SQL("CREATE DATABASE {} OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'").format(sql.Identifier(source)))
                created.append(source)
                c.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO afisha_app, afisha_readonly, afisha_backup').format(sql.Identifier(source)))
                c.execute(sql.SQL('ALTER DATABASE {} SET search_path=afisha,public').format(sql.Identifier(source)))
            acc.cmd('psql','-U',a.admin_user,'-d',source,'-v','ON_ERROR_STOP=1','-c','CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; GRANT USAGE ON SCHEMA public TO afisha_owner, afisha_app, afisha_readonly, afisha_backup; GRANT CREATE ON SCHEMA public TO afisha_owner')
            schema = 'SET ROLE afisha_owner;\n' + (ROOT / 'db/out/afisha11_schema_full.sql').read_text(encoding='utf-8')
            acc.cmd('psql','-U',a.admin_user,'-d',source,'-v','ON_ERROR_STOP=1', input=schema)
            acc.cmd('psql','-U',a.admin_user,'-d',source,'-f',str(ROOT / 'db/tests/backup_consistent_fixture.sql'))
            common = [sys.executable, str(ROOT / 'db/tools/backup.py')]
            options = ['--db', source, '--dir', directory, '--admin-user', a.admin_user]
            acc.cmd(*(common+['backup']+options))
            acc.cmd(*(common+['verify']+options))
            dump = next(Path(directory).glob('*.dump'))
            with acc.connect(a.admin_user, 'postgres') as c:
                if c.execute('SELECT 1 FROM pg_database WHERE datname=%s', (reference,)).fetchone():
                    raise RuntimeError('Случайное имя базы занято')
            created.append(reference)
            acc.cmd(*(common+['restore']+options+['--target-db',reference]))
            before = acc.inspect_database(a.admin_user, source)
            with acc.connect(a.admin_user, 'postgres') as admin:
                admin.execute(sql.SQL('COMMENT ON DATABASE {} IS {}').format(sql.Identifier(reference), sql.Literal('wrong provenance')))
            with psycopg.connect(user='afisha_owner',dbname=source,autocommit=True) as src, \
                 psycopg.connect(user='afisha_owner',dbname=reference,autocommit=True) as ref:
                try:
                    rotation.rotate(src, ref, old, new, str(dump))
                    raise AssertionError('Контрольная база с неверной отметкой принята')
                except rotation.RotationError:
                    pass
            import json
            meta = json.loads(Path(str(dump) + '.json').read_text(encoding='utf-8'))
            with acc.connect(a.admin_user, 'postgres') as admin:
                admin.execute(sql.SQL('COMMENT ON DATABASE {} IS {}').format(sql.Identifier(reference), sql.Literal('afisha11-backup-sha256:' + meta['sha256'])))
            with psycopg.connect(user='afisha_owner',dbname=source,autocommit=True) as src, \
                 psycopg.connect(user='afisha_owner',dbname=reference,autocommit=True) as ref:
                try:
                    rotation.rotate(src, ref, 'wrong-test-key', new, str(dump))
                    raise AssertionError('Неверный ключ принят')
                except psycopg.Error:
                    pass
                assert acc.inspect_database(a.admin_user, source) == before
                try:
                    rotation.rotate(FailAfterUserUpdate(src), ref, old, new, str(dump))
                    raise AssertionError('Инъекция сбоя не выполнена')
                except RuntimeError as e:
                    assert str(e) == 'injected failure after first table'
                assert acc.inspect_database(a.admin_user, source) == before
                src.execute('SET log_parameter_max_length_on_error=1')
                try:
                    rotation.rotate(src, ref, old, new, str(dump))
                    raise AssertionError('Небезопасное журналирование принято')
                except rotation.RotationError:
                    pass
                src.execute('SET log_parameter_max_length_on_error=0')
                assert acc.inspect_database(a.admin_user, source) == before
                run_interactive(source, reference, dump, old, new)
                assert secret_state(src, new) == ('JBSWY3DPEHPK3PXP','TEST-ONLY-API-KEY')
                assert secret_state(ref, old) == ('JBSWY3DPEHPK3PXP','TEST-ONLY-API-KEY')
                audit = str(src.execute('SELECT old_values,new_values FROM afisha.audit_log').fetchall())
                for secret in (old, new, 'JBSWY3DPEHPK3PXP', 'TEST-ONLY-API-KEY'):
                    assert secret not in audit
                after = acc.inspect_database(a.admin_user, source)
                try:
                    rotation.rotate(src, ref, new, old + '-different', str(dump))
                    raise AssertionError('Несовпадающий backup принят')
                except rotation.RotationError:
                    pass
                assert acc.inspect_database(a.admin_user, source) == after
                try:
                    secret_state(src, old)
                    raise AssertionError('Старый ключ принят для новых шифротекстов')
                except psycopg.Error:
                    pass
            login_after_rotation(source, new)
            print('Вход с TOTP после смены ключа прошёл')
            print('Неверный ключ, unsafe logging и ошибка после обновления первой таблицы отклонены с откатом')
            print('2FA/API перешифрованы, исходная копия работает со старым ключом, аудит без тестовых секретов')
        finally:
            with acc.connect(a.admin_user,'postgres') as c:
                c.autocommit = True
                for name in reversed(created):
                    c.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))

if __name__ == '__main__':
    main()
