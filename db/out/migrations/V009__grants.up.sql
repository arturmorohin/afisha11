-- Афиша 11 · миграция V009 «grants» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- ============================================================================================
-- Права на уровне БД (принцип наименьших привилегий). Роли создаёт 00_init_database.sql:
--   afisha_owner    — владелец объектов, применяет миграции (DDL)
--   afisha_app      — учётная запись серверной части FastAPI (только DML и вызов функций)
--   afisha_readonly — аналитик / отчёты (только чтение, без секретных столбцов)
--   afisha_backup   — резервное копирование (pg_read_all_data)
-- ============================================================================================
GRANT USAGE ON SCHEMA afisha TO afisha_app, afisha_readonly, afisha_backup;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA afisha TO afisha_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA afisha TO afisha_app;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA afisha TO afisha_app;

-- журнал аудита: только добавление и чтение; менять и удалять нельзя
REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM afisha_app;
-- служебные справочники правил: приложение только читает, меняет владелец миграциями
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON schema_migration, status_transition FROM afisha_app;
-- ротация аудита — только владелец / планировщик обслуживания
REVOKE EXECUTE ON FUNCTION fn_purge_audit(integer) FROM PUBLIC, afisha_app;

GRANT SELECT ON ALL TABLES IN SCHEMA afisha TO afisha_readonly;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA afisha TO afisha_readonly;
-- аналитик не видит хэши паролей, секреты 2FA, токены и API-ключи
REVOKE SELECT ON api_source FROM afisha_readonly;
GRANT SELECT (id, code, name, base_url, auth_type, user_agent, timeout_sec, retry_count, retry_delay_ms, rate_limit_per_sec, cache_ttl_sec, auto_sync_enabled, sync_interval_min, last_sync_at, last_status, docs_url, is_enabled, created_at, updated_at) ON api_source TO afisha_readonly;
REVOKE SELECT ON user_account FROM afisha_readonly;
GRANT SELECT (id, role_id, city_id, login, email, full_name, phone, birth_date, locale, notification_prefs, two_factor_enabled, is_active, must_change_password, failed_login_count, locked_until, last_login_at, password_changed_at, created_at, updated_at, deleted_at) ON user_account TO afisha_readonly;
REVOKE SELECT ON user_session FROM afisha_readonly;
GRANT SELECT (id, user_id, device_info, ip_address, created_at, last_seen_at, expires_at, revoked_at, revoked_reason) ON user_session TO afisha_readonly;

-- права по умолчанию для объектов, которые будут созданы следующими миграциями
ALTER DEFAULT PRIVILEGES IN SCHEMA afisha GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO afisha_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA afisha GRANT USAGE, SELECT ON SEQUENCES TO afisha_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA afisha GRANT EXECUTE ON FUNCTIONS TO afisha_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA afisha GRANT SELECT ON TABLES TO afisha_readonly;
