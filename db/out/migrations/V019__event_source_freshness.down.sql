-- Афиша 11 · миграция V019 «event_source_freshness» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Без явной выгрузки и согласованной очистки метаданных откат не уничтожает данные.
DO $guard$
BEGIN
    LOCK TABLE event IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM event WHERE source_fetched_at IS NOT NULL OR source_stale IS NOT NULL) THEN
        RAISE EXCEPTION 'V019: откат уничтожил бы метаданные источника; сначала сохраните их и согласуйте очистку';
    END IF;
    ALTER TABLE event DROP COLUMN source_fetched_at, DROP COLUMN source_stale;
END
$guard$;
