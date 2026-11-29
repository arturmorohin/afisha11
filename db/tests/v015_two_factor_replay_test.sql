-- Выполнять на расходной базе с применённой V015; все изменения откатываются.
\set ON_ERROR_STOP on
SET search_path=afisha,public;
BEGIN;
DO $test$
DECLARE u bigint; BEGIN
 IF NOT EXISTS (SELECT 1 FROM schema_migration WHERE version='V015') THEN RAISE EXCEPTION 'V015 отсутствует'; END IF;
 IF has_table_privilege('afisha_readonly','two_factor_state','SELECT') OR
    has_table_privilege('afisha_readonly','two_factor_challenge_used','SELECT') THEN
    RAISE EXCEPTION 'аналитику доступно состояние 2FA'; END IF;
 IF NOT has_table_privilege('afisha_app','two_factor_state','INSERT,UPDATE,SELECT,DELETE') OR
    NOT has_table_privilege('afisha_app','two_factor_challenge_used','INSERT,SELECT,DELETE') THEN
    RAISE EXCEPTION 'приложению не хватает прав на состояние 2FA'; END IF;
 INSERT INTO user_account(role_id,login,email,password_hash,full_name)
 VALUES ((SELECT id FROM user_role WHERE code='user'), 'v015_test', 'v015_test@example.test',
 '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA', 'V015 test') RETURNING id INTO u;
 INSERT INTO two_factor_state VALUES (u,12345);
 INSERT INTO two_factor_challenge_used VALUES (u,repeat('a',64), now()+interval '1 minute');
 BEGIN
   INSERT INTO two_factor_state VALUES (u,12346);
   RAISE EXCEPTION 'дубликат состояния принят';
 EXCEPTION WHEN unique_violation THEN NULL; END;
 BEGIN
   INSERT INTO two_factor_challenge_used VALUES (u,repeat('a',64),now());
   RAISE EXCEPTION 'дубликат challenge принят';
 EXCEPTION WHEN unique_violation THEN NULL; END;
 BEGIN
   UPDATE two_factor_state SET last_counter=-1 WHERE user_id=u;
   RAISE EXCEPTION 'отрицательный шаг принят';
 EXCEPTION WHEN check_violation THEN NULL; END;
END
$test$;
ROLLBACK;
\echo '=== V015 2FA STATE AND PRIVILEGES OK ==='
