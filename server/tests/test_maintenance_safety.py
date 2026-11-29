"""Блокировки SQL/сервера и безопасность файлов при повторных проходах."""
import asyncio
import io
import os
import threading
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy.exc import DBAPIError

from app.api.dataio import _LockedFileResponse
from app.core import fslocks
from app.core.context import get_settings
from app.db.session import get_engine
from app.jobs import maintenance as scheduler
from app.services import exporter, importer, jobs, maintenance
from tests.conftest import call, db


def age(path, days=10):
    old = time.time() - days * 86400
    os.utime(path, (old, old))


def done_job(user_id, *, old=True):
    return db(lambda c: c.exec_driver_sql("""
        INSERT INTO import_job (user_id, job_type, entity_type, file_format, status, created_at, started_at, finished_at)
        VALUES (%s, 'export', 'event', 'csv', 'done', now() - interval '12 days', now() - interval '11 days',
                CASE WHEN %s THEN now() - interval '10 days' ELSE now() END) RETURNING id
    """, (user_id, old)).scalar())


def old_folder(job_id):
    folder = jobs.job_dir(job_id, create=True)
    (folder / 'result.csv').write_text('content', encoding='utf-8')
    age(folder)
    return folder


def test_direct_sql_and_server_lock_each_other(client, admin, monkeypatch):
    executed = []
    monkeypatch.setattr(maintenance, 'STEPS', [('check', 'check', lambda: executed.append(1) or {'count': 0})])
    with get_engine().connect() as conn:
        with conn.begin():
            assert conn.exec_driver_sql('SELECT fn_run_maintenance()').scalar()['orders_expired'] >= 0
            assert call(client, 'POST', '/admin/maintenance/run', admin).status_code == 409
            scheduler.tick_maintenance()
            assert executed == []
        assert call(client, 'POST', '/admin/maintenance/run', admin).status_code == 200
    entered, release = threading.Event(), threading.Event()
    def held_step():
        entered.set()
        assert release.wait(10)
        return {'count': 0}
    monkeypatch.setattr(maintenance, 'STEPS', [('held', 'held', held_step)])
    worker = threading.Thread(target=scheduler.tick_maintenance)
    worker.start()
    try:
        assert entered.wait(10)
        with get_engine().connect() as conn:
            with pytest.raises(DBAPIError) as err:
                conn.exec_driver_sql('SELECT fn_run_maintenance()')
            assert err.value.orig.sqlstate == '55P03'
    finally:
        release.set()
        worker.join(10)
    assert not worker.is_alive()
    with get_engine().begin() as conn:
        assert conn.exec_driver_sql('SELECT fn_run_maintenance()').scalar()['orders_expired'] >= 0


def test_active_upload_recent_done_and_orphan_are_not_deleted_while_in_use(client, shop):
    recent = old_folder(done_job(shop['org']['id'], old=False))
    orphan = old_folder(2_000_000_100 + (uuid.uuid4().int % 100000))
    with importer.staged_upload(io.BytesIO(b'upload in use')) as upload:
        age(upload, 3)
        with fslocks.job_lock(int(orphan.name)):
            maintenance.purge_files()
            assert upload.read_bytes() == b'upload in use'
            assert orphan.exists() and recent.exists()
        maintenance.purge_files()
        assert upload.exists() and not orphan.exists() and recent.exists()
    assert not upload.exists()
    jobs.remove_files(int(recent.name))


def test_worker_file_lock_survives_terminal_status_and_parallel_cleanup(client, shop, monkeypatch):
    job_id = done_job(shop['org']['id'])
    folder = old_folder(job_id)
    entered, release = threading.Event(), threading.Event()
    def active_worker(_):
        entered.set()
        assert release.wait(10)
        assert (folder / 'result.csv').read_text() == 'content'
    monkeypatch.setattr(exporter, '_run_export_job', active_worker)
    worker = threading.Thread(target=exporter.run_export_job, args=(job_id,))
    worker.start()
    errors = []
    try:
        assert entered.wait(10)
        def clean():
            try:
                maintenance.purge_files()
            except Exception as exc:
                errors.append(exc)
        cleaners = [threading.Thread(target=clean) for _ in range(2)]
        for t in cleaners: t.start()
        for t in cleaners: t.join(10)
        assert all(not t.is_alive() for t in cleaners) and not errors and folder.exists()
    finally:
        release.set()
        worker.join(10)
    assert not worker.is_alive()
    maintenance.purge_files()
    maintenance.purge_files()
    assert not folder.exists()


def test_download_lock_is_held_during_response_and_released(client, shop):
    job_id = done_job(shop['org']['id'])
    folder = old_folder(job_id)
    lock = fslocks.job_lock(job_id)
    lock.acquire()
    response = _LockedFileResponse(folder / 'result.csv', file_lock=lock)
    sending, release = threading.Event(), threading.Event()
    errors = []
    async def receive():
        await asyncio.sleep(100)
        return {'type': 'http.disconnect'}
    async def send(message):
        if message['type'] == 'http.response.body':
            sending.set()
            await asyncio.to_thread(release.wait, 10)
    def serve():
        try:
            asyncio.run(response({'type': 'http', 'method': 'GET', 'headers': [], 'asgi': {'spec_version': '2.4'}}, receive, send))
        except Exception as exc:
            errors.append(exc)
    worker = threading.Thread(target=serve)
    worker.start()
    try:
        assert sending.wait(10)
        maintenance.purge_files()
        assert folder.exists()
    finally:
        release.set()
        worker.join(10)
    assert not worker.is_alive() and not errors
    maintenance.purge_files()
    assert not folder.exists()


def test_file_locks_are_visible_to_another_process(client):
    import subprocess
    import sys
    lock = fslocks.job_lock(123456)
    code = """from filelock import FileLock, Timeout
import sys
try:
    with FileLock(sys.argv[1]).acquire(timeout=0):
        print('acquired')
except Timeout:
    print('busy')
"""
    with lock:
        result = subprocess.run([sys.executable, '-c', code, str(lock.lock_file)], check=True, text=True, capture_output=True)
        assert result.stdout.strip() == 'busy'
    result = subprocess.run([sys.executable, '-c', code, str(lock.lock_file)], check=True, text=True, capture_output=True)
    assert result.stdout.strip() == 'acquired'


def test_download_error_releases_file_lock(client, tmp_path):
    path = tmp_path / 'response.csv'
    path.write_text('content')
    lock = fslocks.job_lock(987654)
    lock.acquire()
    response = _LockedFileResponse(path, file_lock=lock)
    async def receive():
        return {'type': 'http.disconnect'}
    async def send(_message):
        raise RuntimeError('connection closed')
    with pytest.raises(RuntimeError, match='connection closed'):
        asyncio.run(response({'type': 'http', 'method': 'GET', 'headers': [], 'asgi': {'spec_version': '2.4'}}, receive, send))
    with fslocks.job_lock(987654).acquire(timeout=0):
        assert path.read_text() == 'content'


def test_soft_lock_fallback_fails_closed(client, monkeypatch, shop):
    from filelock import SoftFileLock
    folder = old_folder(done_job(shop['org']['id']))
    monkeypatch.setattr(fslocks, 'FileLock', SoftFileLock)
    with pytest.raises(RuntimeError, match='Не поддерживается'):
        fslocks.job_lock(123)
    with pytest.raises(RuntimeError, match='Не поддерживается'):
        maintenance.purge_files()
    assert folder.exists()


def test_unsupported_flock_is_reported_and_does_not_delete(client, monkeypatch, shop):
    import errno
    import sys
    if sys.platform == 'win32':
        pytest.skip('проверка ошибки Unix flock; Windows проверяется отдельно')
    import fcntl
    folder = old_folder(done_job(shop['org']['id']))
    def unsupported(*_args):
        raise OSError(errno.ENOSYS, 'filesystem does not support flock')
    monkeypatch.setattr(fcntl, 'flock', unsupported)
    with pytest.raises(NotImplementedError, match='does not appear to support flock'):
        maintenance.purge_files()
    assert folder.exists()
