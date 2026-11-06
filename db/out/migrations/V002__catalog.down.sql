-- Афиша 11 · миграция V002 «catalog» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

DROP TABLE IF EXISTS ticket_type CASCADE;
DROP TABLE IF EXISTS user_interest CASCADE;
DROP TABLE IF EXISTS event_interest CASCADE;
DROP TABLE IF EXISTS event CASCADE;
DROP TABLE IF EXISTS venue CASCADE;
