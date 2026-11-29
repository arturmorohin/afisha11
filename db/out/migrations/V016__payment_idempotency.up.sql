-- Афиша 11 · миграция V016 «payment_idempotency» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Результат успешной оплаты и запись ключа фиксируются в одной транзакции с заказом.
-- Значения ключа и токена шлюза не сохраняются в открытом виде.
CREATE TABLE payment_idempotency (
    user_id bigint NOT NULL REFERENCES user_account(id) ON DELETE CASCADE,
    key_hash char(64) NOT NULL,
    fingerprint char(64) NOT NULL,
    expires_at timestamptz NOT NULL,
    status_code smallint,
    response_body jsonb,
    PRIMARY KEY (user_id, key_hash),
    CONSTRAINT chk_payment_idempotency_response CHECK (
        (status_code IS NULL AND response_body IS NULL) OR (status_code = 200 AND response_body IS NOT NULL)
    )
);
CREATE INDEX idx_payment_idempotency_expiry ON payment_idempotency (expires_at);
-- Тело ответа содержит персональные данные и билеты; аналитикам доступ не нужен.
REVOKE ALL ON payment_idempotency FROM afisha_readonly, PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON payment_idempotency TO afisha_app;
