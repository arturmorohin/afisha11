-- Афиша 11 · миграция V016 «payment_idempotency» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Удаляет сохранённые ответы и прекращает защиту межпроцессных повторов.
-- Старые процессы нельзя запускать вместе с новыми; см. инструкцию обновления.
DROP TABLE payment_idempotency;
