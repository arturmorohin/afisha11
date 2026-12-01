"""АДМ-10: ручной и плановый проход используют одну службу и одну блокировку."""
import threading
import time
from dataclasses import replace

from app.core.context import get_context
from app.jobs import maintenance as scheduler
from app.services import maintenance
from tests.conftest import call, db, make_order, scalar

PATH = "/admin/maintenance/run"


def test_access_and_network(client, admin, make_user, monkeypatch):
    assert call(client, "POST", PATH).status_code == 401
    for role in ("user", "organizer", "moderator"):
        assert call(client, "POST", PATH, make_user(role)).status_code == 403
    assert call(client, "POST", PATH, make_user("admin", two_factor=False)).json()["code"] == "two_factor_setup_required"
    ctx = get_context()
    monkeypatch.setattr(ctx, "settings", replace(ctx.settings, trust_proxy=True, admin_allowed_ips=["10.0.0.0/8"]))
    denied = call(client, "POST", PATH, admin, headers={**admin["h"], "X-Forwarded-For": "203.0.113.21"})
    assert denied.status_code == 403 and denied.json()["code"] == "ip_not_allowed"


def test_repeat_does_not_apply_expiry_twice(client, admin, shop):
    stale = make_order(shop["ivan"]["id"], [(shop["parter"], 1)], "new")
    db(lambda c: c.exec_driver_sql("UPDATE order_header SET expires_at = now() - interval '2 minutes' WHERE id = %s", (stale["id"],)))
    stock = scalar("SELECT quantity_available FROM ticket_type WHERE id = %s", shop["parter"])
    first = call(client, "POST", PATH, admin)
    assert first.status_code == 200, first.text
    assert first.json()["failed"] == 0 and first.json()["steps"]["orders"]["count"] >= 1
    assert scalar("SELECT status::text FROM order_header WHERE id = %s", stale["id"]) == "cancelled"
    assert scalar("SELECT quantity_available FROM ticket_type WHERE id = %s", shop["parter"]) == stock + 1
    count = scalar("SELECT count(*) FROM notification WHERE order_id = %s AND notification_type = 'order_expired'", stale["id"])
    assert count == 1
    second = call(client, "POST", PATH, admin)
    assert second.status_code == 200 and second.json()["failed"] == 0
    assert scalar("SELECT quantity_available FROM ticket_type WHERE id = %s", shop["parter"]) == stock + 1
    assert scalar("SELECT count(*) FROM notification WHERE order_id = %s AND notification_type = 'order_expired'", stale["id"]) == count
    events = db(lambda c: c.exec_driver_sql("""SELECT user_id, action, severity, new_values FROM audit_log
                     WHERE entity_type = 'maintenance' AND user_id = %s ORDER BY id""", (admin["id"],)).fetchall())
    assert len(events) == 2 and all(r[1] == "update" and r[2] == "info" for r in events)


def test_scheduler_and_manual_pass_never_overlap(client, admin, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def step():
        calls.append(1)
        entered.set()
        assert release.wait(10)
        return {"count": 0}
    monkeypatch.setattr(maintenance, "STEPS", [("test", "Тест", step)])
    worker = threading.Thread(target=scheduler.tick_maintenance)
    worker.start()
    try:
        assert entered.wait(10)
        response = call(client, "POST", PATH, admin)
        assert response.status_code == 409 and len(calls) == 1
    finally:
        release.set()
        worker.join(timeout=10)
    assert not worker.is_alive()
    assert call(client, "POST", PATH, admin).status_code == 200 and len(calls) == 2


def test_failure_does_not_leak_details_and_lock_is_released(client, admin, monkeypatch):
    def broken():
        raise ValueError("password=top-secret-from-failing-step")
    monkeypatch.setattr(maintenance, "STEPS", [("broken", "Ошибка", broken), ("ok", "Следующий", lambda: {"count": 1})])
    for _ in range(2):
        response = call(client, "POST", PATH, admin)
        assert response.status_code == 200 and response.json()["failed"] == 1 and response.json()["processed"] == 1
        assert response.json()["steps"]["broken"]["ok"] is False
        assert "top-secret-from-failing-step" not in response.text


def test_real_transactions_continue_after_database_error(client, admin, monkeypatch):
    from app.db import sql as q
    from tests.conftest import uniq
    marker = uniq("maintenance")
    def write(suffix, fail=False):
        def tx(c):
            q.execute(c, "INSERT INTO api_cache (api_source_id, cache_key, request_url, response_body, http_status, expires_at) "
                         "VALUES (1, :key, 'https://example.test', '{}'::jsonb, 200, now() + interval '1 hour')",
                      {"key": (marker + suffix).ljust(64, 'x')})
            if fail:
                q.scalar(c, "SELECT 1 / 0")
        maintenance._step_tx(tx)
        return {"count": 1}
    monkeypatch.setattr(maintenance, "STEPS", [("first", "Первый", lambda: write("a")),
                                                ("bad", "Ошибка", lambda: write("b", True)),
                                                ("last", "Последний", lambda: write("c"))])
    response = call(client, "POST", PATH, admin)
    assert response.status_code == 200 and response.json()["failed"] == 1
    assert [scalar("SELECT count(*) FROM api_cache WHERE cache_key = %s", (marker + suffix).ljust(64, 'x'))
            for suffix in "abc"] == [1, 0, 1]


def test_exception_releases_lock_and_returns_connection_to_pool(client, admin, monkeypatch):
    import pytest
    from app.db.session import get_engine
    from app.services import audit
    engine = get_engine()
    checked_out = engine.pool.checkedout()
    monkeypatch.setattr(maintenance, "STEPS", [])
    def broken_audit(*args, **kwargs):
        raise RuntimeError("audit unavailable")
    monkeypatch.setattr(audit, "write", broken_audit)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        call(client, "POST", PATH, admin)
    assert engine.pool.checkedout() == checked_out
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT pg_try_advisory_lock(1095121109, 135)").scalar() is True
        assert c.exec_driver_sql("SELECT pg_advisory_unlock(1095121109, 135)").scalar() is True


def _assert_invalidated_lock_released(engine, observer, victim_pid, timeout=5.0):
    """Другой backend: старый PID не возвращён в пул и lock вскоре освобождён.

    Закрытие сокета не синхронизировано с обработкой EOF PostgreSQL. Мгновенный
    try-lock не гарантирован; ожидание ограничено и утечки не скрывает.
    """
    assert observer.exec_driver_sql("SELECT pg_backend_pid()").scalar_one() != victim_pid
    with engine.connect() as pooled:
        assert pooled.exec_driver_sql("SELECT pg_backend_pid()").scalar_one() != victim_pid, "backend с сессионной блокировкой вернулся в пул"
    deadline = time.monotonic() + timeout
    while True:
        if observer.exec_driver_sql("SELECT pg_try_advisory_lock(1095121109, 135)").scalar_one():
            assert observer.exec_driver_sql("SELECT pg_advisory_unlock(1095121109, 135)").scalar_one()
            return
        holders = observer.exec_driver_sql("""SELECT pid FROM pg_locks WHERE locktype='advisory'
            AND classid=1095121109 AND objid=135 AND objsubid=2 AND granted""").scalars().all()
        assert not holders or holders == [victim_pid], f"неожиданный владелец блокировки: {holders}"
        assert time.monotonic() < deadline, "старый backend не освободил advisory lock"
        time.sleep(0.01)


def test_connection_loss_stops_following_steps_and_does_not_leak_pool(client, monkeypatch):
    import pytest
    from app.db.session import get_engine
    engine = get_engine()
    calls, victim = [], []
    def disconnect():
        conn = maintenance._pass_connection.get()
        victim.append(conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one())
        conn.invalidate()
        return {"count": 0}
    monkeypatch.setattr(maintenance, "STEPS", [("disconnect", "Разрыв", disconnect),
                                                ("later", "Не выполнять", lambda: calls.append(1) or {"count": 1})])
    with engine.connect() as observer:
        checked_out = engine.pool.checkedout()
        with pytest.raises(Exception):
            maintenance.run_guarded()
        assert not calls and engine.pool.checkedout() == checked_out and len(victim) == 1
        _assert_invalidated_lock_released(engine, observer, victim[0])


def test_unlock_failure_discards_connection_instead_of_pooling_lock(client, monkeypatch):
    import pytest
    from app.db.session import get_engine
    from app.db import sql as q
    engine = get_engine()
    original, victim = q.scalar, []
    def fail_unlock(conn, sql, params=None):
        if "pg_try_advisory_lock" in sql:
            victim.append(conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one())
        if "pg_advisory_unlock" in sql:
            raise RuntimeError("injected unlock error")
        return original(conn, sql, params)
    monkeypatch.setattr(maintenance, "STEPS", [])
    monkeypatch.setattr(q, "scalar", fail_unlock)
    with engine.connect() as observer:
        checked_out = engine.pool.checkedout()
        with pytest.raises(RuntimeError, match="unlock error"):
            maintenance.run_guarded()
        assert engine.pool.checkedout() == checked_out and len(victim) == 1
        _assert_invalidated_lock_released(engine, observer, victim[0])


def test_lock_probe_rejects_recycled_locked_backend(client, monkeypatch):
    import pytest
    from sqlalchemy.engine import Connection
    from app.db.session import get_engine, make_engine
    from app.db import sql as q
    # Отдельный пул: порядок возврата не зависит от соединений других тестов.
    engine = make_engine(get_engine().url, pool_size=2, max_overflow=0)
    monkeypatch.setattr(maintenance, 'get_engine', lambda: engine)
    original, victim = q.scalar, []
    def fail_unlock(conn, sql, params=None):
        if 'pg_try_advisory_lock' in sql:
            victim.append(conn.exec_driver_sql('SELECT pg_backend_pid()').scalar_one())
        if 'pg_advisory_unlock' in sql:
            raise RuntimeError('injected unlock error')
        return original(conn, sql, params)
    monkeypatch.setattr(maintenance, 'STEPS', [])
    monkeypatch.setattr(q, 'scalar', fail_unlock)
    # Нарочно сломанная инвалидизация моделирует возврат заблокированного backend.
    monkeypatch.setattr(Connection, 'invalidate', lambda self, *args, **kwargs: None)
    try:
        with engine.connect() as observer:
            try:
                with pytest.raises(RuntimeError, match='unlock error'):
                    maintenance.run_guarded()
                with pytest.raises(AssertionError, match='вернулся в пул'):
                    _assert_invalidated_lock_released(engine, observer, victim[0])
            finally:
                with engine.connect() as pooled:
                    assert pooled.exec_driver_sql('SELECT pg_backend_pid()').scalar_one() == victim[0]
                    assert pooled.exec_driver_sql('SELECT pg_advisory_unlock(1095121109, 135)').scalar_one()
    finally:
        engine.dispose()


def test_lock_probe_rejects_persistent_holder(client):
    import pytest
    from app.db.session import get_engine
    engine = get_engine()
    with engine.connect() as observer, engine.connect() as holder:
        pid = holder.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
        assert holder.exec_driver_sql("SELECT pg_try_advisory_lock(1095121109, 135)").scalar_one()
        try:
            with pytest.raises(AssertionError, match="не освободил advisory lock"):
                _assert_invalidated_lock_released(engine, observer, pid, timeout=0.05)
        finally:
            assert holder.exec_driver_sql("SELECT pg_advisory_unlock(1095121109, 135)").scalar_one()


def test_acquire_error_after_server_lock_discards_connection(client, monkeypatch):
    import pytest
    from app.db.session import get_engine
    from app.db import sql as q
    engine = get_engine()
    original, victim = q.scalar, []
    def lose_reply(conn, sql, params=None):
        value = original(conn, sql, params)
        if "pg_try_advisory_lock" in sql:
            victim.append(conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one())
            assert value is True
            raise RuntimeError("injected lost reply")
        return value
    monkeypatch.setattr(q, "scalar", lose_reply)
    with engine.connect() as observer:
        checked_out = engine.pool.checkedout()
        with pytest.raises(RuntimeError, match="lost reply"):
            maintenance.run_guarded()
        assert engine.pool.checkedout() == checked_out and len(victim) == 1
        _assert_invalidated_lock_released(engine, observer, victim[0])
