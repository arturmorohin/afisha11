-- Афиша 11 · миграция V017 «order_creation_idempotency» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Удаляет сохранённые ответы; старые процессы не должны работать вместе с новыми.
DROP TABLE order_creation_idempotency;
