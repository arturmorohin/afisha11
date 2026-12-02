-- Афиша 11 · миграция V019 «event_source_freshness» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Только проверенные сведения о конкретном ответе. Старые строки остаются NULL.
ALTER TABLE event ADD COLUMN source_fetched_at timestamptz;
ALTER TABLE event ADD COLUMN source_stale boolean;
COMMENT ON COLUMN event.source_fetched_at IS 'Время получения ответа поставщика, из которого применены данные события; NULL если неизвестно';
COMMENT ON COLUMN event.source_stale IS 'true: последняя попытка обновления области события завершилась ошибкой; false: событие заново получено; NULL: неизвестно';
