-- ============================================================================================
-- Афиша 11 · ПОЛНАЯ УСТАНОВКА БАЗЫ ДАННЫХ одним запуском (PostgreSQL 15+)
--
--   cd db            (в архиве комплекта эта папка называется 01_БД)
--   psql -U postgres -v owner_password="..." -v app_password="..." -v readonly_password="..." \
--        -v backup_password="..." -f install.sql
--
-- Дополнительные параметры:
--   -v no_seed=1      — не загружать демонстрационные данные (чистая база для боевого запуска: справочники
--                       из миграций V010–V011 остаются, учётных записей нет — администратора создаёт tools/create_admin.py);
--
-- Что делает:
--   1. 00_init_database.sql — роли afisha_owner/afisha_app/afisha_readonly/afisha_backup, база afisha11,
--      расширения pgcrypto и pg_trgm, базовые права (от суперпользователя);
--   2. out/afisha11_schema_full.sql — схема afisha: таблицы, индексы, функции, триггеры, представления,
--      права, справочные данные (V000–V016) от имени владельца afisha_owner;
--   3. out/seed_demo.sql — демонстрационные данные и учётные записи; даты сдвигаются на день установки (от суперпользователя).
-- Запуск выполняется из папки db (используются относительные пути).
-- Запускать нужно через psql: команды \set, \if, \ir, \gexec и \connect принадлежат самому psql и не работают в окнах
-- запросов pgAdmin или DBeaver. Команды «SELECT ... \gexec» в 00_init_database.sql собирают и выполняют CREATE ROLE и
-- CREATE DATABASE, только если роли и базы ещё нет; подробности — в комментариях файла и в README (раздел о SELECT без FROM).
-- ============================================================================================
\set ON_ERROR_STOP on

\echo '>>> 1/3 Роли, база данных, расширения'
\ir 00_init_database.sql

\echo '>>> 2/3 Схема и справочные данные afisha (миграции V000–V016)'
SET ROLE afisha_owner;
\ir out/afisha11_schema_full.sql
RESET ROLE;

\if :{?no_seed}
  \echo '>>> 3/3 Демонстрационные данные пропущены (no_seed)'
\else
  \echo '>>> 3/3 Демонстрационные данные'
  \ir out/seed_demo.sql
\endif

\echo '>>> Готово. Проверка: SELECT version, name FROM afisha.schema_migration ORDER BY version;'
