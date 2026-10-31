-- Афиша 11 · миграция V006 «system» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

DROP TABLE IF EXISTS status_transition CASCADE;
DROP TABLE IF EXISTS app_setting CASCADE;
DROP TABLE IF EXISTS audit_log CASCADE;
