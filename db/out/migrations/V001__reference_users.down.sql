-- Афиша 11 · миграция V001 «reference_users» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

DROP TABLE IF EXISTS user_session CASCADE;
DROP TABLE IF EXISTS user_account CASCADE;
DROP TABLE IF EXISTS api_source CASCADE;
DROP TABLE IF EXISTS interest CASCADE;
DROP TABLE IF EXISTS category CASCADE;
DROP TABLE IF EXISTS city CASCADE;
DROP TABLE IF EXISTS user_role CASCADE;
DROP TYPE IF EXISTS sync_status;
DROP TYPE IF EXISTS job_status;
DROP TYPE IF EXISTS review_status;
DROP TYPE IF EXISTS ticket_status;
DROP TYPE IF EXISTS order_status;
DROP TYPE IF EXISTS event_status;
