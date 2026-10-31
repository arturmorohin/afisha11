-- Афиша 11 · миграция V004 «social» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

DROP TABLE IF EXISTS recommendation CASCADE;
DROP TABLE IF EXISTS review CASCADE;
DROP TABLE IF EXISTS notification CASCADE;
DROP TABLE IF EXISTS subscription CASCADE;
