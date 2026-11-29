-- Афиша 11 · миграция V015 «two_factor_replay» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Состояние против повторов не содержит ни TOTP, ни секретов, ни challenge-токенов.
CREATE TABLE two_factor_state (
    user_id bigint PRIMARY KEY REFERENCES user_account(id) ON DELETE CASCADE,
    last_counter bigint NOT NULL CHECK (last_counter >= 0)
);
CREATE TABLE two_factor_challenge_used (
    user_id bigint NOT NULL REFERENCES user_account(id) ON DELETE CASCADE,
    jti char(64) NOT NULL,
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (user_id, jti)
);
CREATE INDEX idx_two_factor_challenge_used_expiry ON two_factor_challenge_used (user_id, expires_at);
-- V009 разрешает чтение всех новых таблиц аналитику по умолчанию; исключаем служебное состояние.
REVOKE ALL ON two_factor_state, two_factor_challenge_used FROM afisha_readonly, PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON two_factor_state, two_factor_challenge_used TO afisha_app;
