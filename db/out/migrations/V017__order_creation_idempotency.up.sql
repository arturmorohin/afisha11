-- Афиша 11 · миграция V017 «order_creation_idempotency» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Успешный ответ создания заказа и резерв фиксируются одной транзакцией.
-- Таблица отдельна от оплаты: один и тот же ключ разных операций не конфликтует.
CREATE TABLE order_creation_idempotency (
    user_id bigint NOT NULL REFERENCES user_account(id) ON DELETE CASCADE,
    key_hash char(64) NOT NULL,
    fingerprint char(64) NOT NULL,
    expires_at timestamptz NOT NULL,
    status_code smallint,
    response_body jsonb,
    PRIMARY KEY (user_id, key_hash),
    CONSTRAINT chk_order_creation_idempotency_response CHECK (
        (status_code IS NULL AND response_body IS NULL) OR (status_code = 201 AND response_body IS NOT NULL)
    )
);
CREATE INDEX idx_order_creation_idempotency_expiry ON order_creation_idempotency (expires_at);
-- Ответ содержит данные заказа и потенциально личные сведения.
REVOKE ALL ON order_creation_idempotency FROM afisha_readonly, PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON order_creation_idempotency TO afisha_app;
