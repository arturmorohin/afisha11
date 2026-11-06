-- ============================================================================================
-- Афиша 11 · шаг 0: роли кластера, база данных, расширения (выполняет суперпользователь postgres)
--
--   psql -U postgres -v owner_password="..." -v app_password="..." -v readonly_password="..." ^
--        -v backup_password="..." -f 00_init_database.sql  (или целиком: -f install.sql)
--
-- Пароли передаются параметрами и нигде не хранятся в репозитории.
-- Скрипт идемпотентен: повторный запуск обновляет пароли и не пересоздаёт существующее.
-- ============================================================================================
\set ON_ERROR_STOP on

\if :{?owner_password}
\else
  \echo 'Не задан -v owner_password=...'
  \quit
\endif
\if :{?app_password}
\else
  \echo 'Не задан -v app_password=...'
  \quit
\endif
\if :{?readonly_password}
\else
  \echo 'Не задан -v readonly_password=...'
  \quit
\endif
\if :{?backup_password}
\else
  \echo 'Не задан -v backup_password=...'
  \quit
\endif

-- ---- роли (имена в нижнем регистре, snake_case)
SELECT format('CREATE ROLE afisha_owner LOGIN PASSWORD %L', :'owner_password')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'afisha_owner') \gexec
SELECT format('CREATE ROLE afisha_app LOGIN PASSWORD %L', :'app_password')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'afisha_app') \gexec
SELECT format('CREATE ROLE afisha_readonly LOGIN PASSWORD %L', :'readonly_password')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'afisha_readonly') \gexec
SELECT format('CREATE ROLE afisha_backup LOGIN PASSWORD %L', :'backup_password')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'afisha_backup') \gexec

SELECT format('ALTER ROLE afisha_owner PASSWORD %L', :'owner_password') \gexec
SELECT format('ALTER ROLE afisha_app PASSWORD %L', :'app_password') \gexec
SELECT format('ALTER ROLE afisha_readonly PASSWORD %L', :'readonly_password') \gexec
SELECT format('ALTER ROLE afisha_backup PASSWORD %L', :'backup_password') \gexec

-- ограничения ролей: серверная часть и аналитик не могут «зависнуть» на долгих запросах
ALTER ROLE afisha_app SET statement_timeout = '30s';
ALTER ROLE afisha_app SET idle_in_transaction_session_timeout = '60s';
ALTER ROLE afisha_readonly SET statement_timeout = '60s';
ALTER ROLE afisha_app CONNECTION LIMIT 50;
ALTER ROLE afisha_readonly CONNECTION LIMIT 5;
GRANT pg_read_all_data TO afisha_backup;

-- ---- база данных
SELECT 'CREATE DATABASE afisha11 OWNER afisha_owner ENCODING ''UTF8'' TEMPLATE template0'
 WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'afisha11') \gexec

REVOKE ALL ON DATABASE afisha11 FROM PUBLIC;
GRANT CONNECT ON DATABASE afisha11 TO afisha_owner, afisha_app, afisha_readonly, afisha_backup;
ALTER DATABASE afisha11 SET search_path = afisha, public;

\connect afisha11

-- ---- расширения (нужны права суперпользователя): pgcrypto — шифрование секретов и случайные коды,
-- pg_trgm — нечёткий поиск по названиям
CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner, afisha_app, afisha_readonly, afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
