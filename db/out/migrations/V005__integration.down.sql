-- Афиша 11 · миграция V005 «integration» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

DROP TABLE IF EXISTS saved_filter CASCADE;
DROP TABLE IF EXISTS import_job CASCADE;
DROP TABLE IF EXISTS data_template CASCADE;
DROP TABLE IF EXISTS sync_operation CASCADE;
DROP TABLE IF EXISTS api_request_log CASCADE;
DROP TABLE IF EXISTS api_cache CASCADE;
