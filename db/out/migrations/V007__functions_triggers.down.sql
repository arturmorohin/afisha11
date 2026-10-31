-- Афиша 11 · миграция V007 «functions_triggers» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Удаление всех функций схемы вместе с зависимыми триггерами
DO $do$
DECLARE
    r record;
BEGIN
    FOR r IN SELECT p.oid::regprocedure AS sig
               FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
              WHERE n.nspname = 'afisha' LOOP
        EXECUTE 'DROP FUNCTION IF EXISTS ' || r.sig || ' CASCADE';
    END LOOP;
END
$do$;
