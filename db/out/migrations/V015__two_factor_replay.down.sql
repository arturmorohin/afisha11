-- Афиша 11 · миграция V015 «two_factor_replay» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- При откате состояние одноразовости будет утрачено; старые процессы запускать только после истечения challenge.
DROP TABLE two_factor_challenge_used;
DROP TABLE two_factor_state;
