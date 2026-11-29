-- При откате состояние одноразовости будет утрачено; старые процессы запускать только после истечения challenge.
DROP TABLE two_factor_challenge_used;
DROP TABLE two_factor_state;
