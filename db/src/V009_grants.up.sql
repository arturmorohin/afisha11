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
-- {{COLUMN_GRANTS}}

-- права по умолчанию для объектов, которые будут созданы следующими миграциями
ALTER DEFAULT PRIVILEGES IN SCHEMA afisha GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO afisha_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA afisha GRANT USAGE, SELECT ON SEQUENCES TO afisha_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA afisha GRANT EXECUTE ON FUNCTIONS TO afisha_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA afisha GRANT SELECT ON TABLES TO afisha_readonly;
