-- Афиша 11 · миграция V018 «event_text_contract» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Один DO сохраняет атомарность и при непосредственном запуске psql.
DO $migration$
BEGIN
    ALTER TABLE event
        DROP CONSTRAINT chk_event_title_raw_length,
        DROP CONSTRAINT chk_event_local_title_length,
        DROP CONSTRAINT chk_event_local_description_length,
        DROP CONSTRAINT chk_event_external_title_length;
    PERFORM fn_v018_change_title_type('character varying(200)');
    DROP FUNCTION fn_v018_change_title_type(text);
    DROP FUNCTION fn_event_strip(text);
END
$migration$;
