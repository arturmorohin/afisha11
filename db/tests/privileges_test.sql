-- Проверка разграничения прав на уровне БД (выполнять суперпользователем: роли переключаются через SET ROLE)
\set ON_ERROR_STOP on
SET search_path = afisha, public;
BEGIN;
\o /dev/null
CREATE FUNCTION pg_temp.expect_denied(p_role text, p_sql text, p_msg text) RETURNS void LANGUAGE plpgsql AS $f$
BEGIN
    EXECUTE format('SET LOCAL ROLE %I', p_role);
    EXECUTE p_sql;
    RESET ROLE;
    RAISE EXCEPTION 'ТЕСТ НЕ ПРОЙДЕН: %: запрос выполнился, а должен быть запрещён', p_msg;
EXCEPTION WHEN insufficient_privilege THEN
    RESET ROLE;
    RAISE NOTICE 'OK: % → permission denied', p_msg;
END $f$;
CREATE FUNCTION pg_temp.expect_allowed(p_role text, p_sql text, p_msg text) RETURNS void LANGUAGE plpgsql AS $f$
BEGIN
    EXECUTE format('SET LOCAL ROLE %I', p_role);
    EXECUTE p_sql;
    RESET ROLE;
    RAISE NOTICE 'OK: %', p_msg;
END $f$;

-- Каждая проверка — вызов функции «SELECT pg_temp.expect_allowed(...)» или «SELECT pg_temp.expect_denied(...)»: SELECT без FROM
-- здесь только вызывает функцию (CALL нужен лишь для процедур). Функция переключается на роль, выполняет переданный в
-- тексте запрос и проверяет, что он разрешён или запрещён; сами проверяемые запросы лежат в строках-аргументах.
SELECT pg_temp.expect_allowed('afisha_app', 'SELECT count(*) FROM event', 'afisha_app читает таблицы');
SELECT pg_temp.expect_allowed('afisha_app', 'UPDATE event SET views_count = views_count + 1 WHERE id = 1', 'afisha_app изменяет данные');
SELECT pg_temp.expect_allowed('afisha_app', 'SELECT fn_recommend_events(1, 5)', 'afisha_app вызывает функции');
SELECT pg_temp.expect_allowed('afisha_app', $$INSERT INTO audit_log (action, entity_type) VALUES ('sync', 'api_source')$$, 'afisha_app добавляет записи аудита');
SELECT pg_temp.expect_allowed('afisha_app', 'SELECT fn_run_maintenance()', 'afisha_app запускает служебный проход (резервы, кеш, сессии, корзина)');
SELECT pg_temp.expect_allowed('afisha_app', 'SELECT fn_purge_trash()', 'afisha_app очищает корзину мероприятий');
SELECT pg_temp.expect_denied('afisha_app', 'UPDATE audit_log SET severity = ''info''', 'afisha_app не может изменять аудит');
SELECT pg_temp.expect_denied('afisha_app', 'DELETE FROM audit_log', 'afisha_app не может удалять аудит');
SELECT pg_temp.expect_denied('afisha_app', 'TRUNCATE audit_log', 'afisha_app не может очищать аудит');
SELECT pg_temp.expect_denied('afisha_app', 'UPDATE status_transition SET to_status = ''paid''', 'afisha_app не меняет правила переходов статусов');
SELECT pg_temp.expect_denied('afisha_app', 'INSERT INTO schema_migration (version, name, checksum) VALUES (''X'', ''x'', repeat(''0'', 64))', 'afisha_app не пишет в журнал миграций');
SELECT pg_temp.expect_denied('afisha_app', 'SELECT fn_purge_audit(1)', 'afisha_app не может запускать ротацию аудита');
SELECT pg_temp.expect_denied('afisha_app', 'CREATE TABLE hack (id int)', 'afisha_app не может создавать объекты (DDL)');
SELECT pg_temp.expect_denied('afisha_app', 'DROP TABLE event', 'afisha_app не может удалять таблицы');
SELECT pg_temp.expect_allowed('afisha_readonly', 'SELECT count(*) FROM event', 'afisha_readonly читает таблицы');
SELECT pg_temp.expect_allowed('afisha_readonly', 'SELECT id, login, email FROM user_account', 'afisha_readonly читает несекретные поля пользователей');
SELECT pg_temp.expect_denied('afisha_readonly', 'SELECT password_hash FROM user_account', 'afisha_readonly не видит хэши паролей');
SELECT pg_temp.expect_denied('afisha_readonly', 'SELECT api_key_encrypted FROM api_source', 'afisha_readonly не видит API-ключи');
SELECT pg_temp.expect_denied('afisha_readonly', 'SELECT * FROM user_session', 'afisha_readonly не читает токены сессий целиком');
SELECT pg_temp.expect_denied('afisha_readonly', 'UPDATE event SET title = ''x''', 'afisha_readonly не может изменять данные');
SELECT pg_temp.expect_allowed('afisha_backup', 'SELECT count(*) FROM user_account', 'afisha_backup читает всё для резервной копии');
SELECT pg_temp.expect_denied('afisha_backup', 'DELETE FROM event', 'afisha_backup не может изменять данные');
\o
\echo '=== ПРАВА РАЗГРАНИЧЕНЫ КОРРЕКТНО ==='
ROLLBACK;
