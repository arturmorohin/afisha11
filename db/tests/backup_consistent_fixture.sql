-- Только для пустой расходной БД после чистой установки. Заказы создаются штатными функциями.
\set ON_ERROR_STOP on
SET search_path=afisha,public;
BEGIN;
DO $test$
DECLARE
 org bigint; buyer bigint; venue_id bigint; event_id bigint; type_id bigint; paid_id bigint; reserved_id bigint;
BEGIN
 INSERT INTO user_account (role_id, login, email, password_hash, full_name)
 VALUES ((SELECT id FROM user_role WHERE code='organizer'), 'backup_org', 'backup_org@example.test',
 '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA', 'Backup organiser') RETURNING id INTO org;
 INSERT INTO user_account (role_id, login, email, password_hash, full_name, two_factor_secret_enc, two_factor_enabled)
 VALUES ((SELECT id FROM user_role WHERE code='user'), 'backup_buyer', 'backup_buyer@example.test',
 '$argon2id$v=19$m=8192,t=1,p=1$dGVzdG9ubHlzYWx0MTIzNA$SabFnUq1R3/OUpvPdTOWgg', 'Backup buyer', pgp_sym_encrypt('JBSWY3DPEHPK3PXP','test-only-key'), true) RETURNING id INTO buyer;
 UPDATE api_source SET auth_type='api_key', api_key_encrypted=pgp_sym_encrypt('TEST-ONLY-API-KEY', 'test-only-key') WHERE code='nominatim';
 INSERT INTO venue(city_id,name,address,capacity,is_ready) VALUES ((SELECT min(id) FROM city), 'Backup venue', 'Test address', 100, true) RETURNING id INTO venue_id;
 INSERT INTO event(organizer_id,venue_id,category_id,title,start_at,end_at)
 VALUES(org,venue_id,(SELECT min(id) FROM category),'Backup event',now()+interval '10 days',now()+interval '10 days 3 hours') RETURNING id INTO event_id;
 INSERT INTO ticket_type(event_id,name,price,quantity_total,quantity_available,max_per_order)
 VALUES(event_id,'Standard',100,10,10,6) RETURNING id INTO type_id;
 UPDATE event SET status='published' WHERE id=event_id;
 paid_id := fn_create_order(buyer,jsonb_build_array(jsonb_build_object('ticket_type_id',type_id,'quantity',1)));
 PERFORM fn_pay_order(paid_id,'card');
 reserved_id := fn_create_order(buyer,jsonb_build_array(jsonb_build_object('ticket_type_id',type_id,'quantity',2)));
 IF (SELECT quantity_available FROM ticket_type WHERE id=type_id) <> 7 THEN RAISE EXCEPTION 'Неконсистентный остаток'; END IF;
 IF (SELECT count(*) FROM order_header WHERE id IN (paid_id,reserved_id) AND status IN ('new','paid')) <> 2 THEN RAISE EXCEPTION 'Неправильные статусы'; END IF;
END $test$;
COMMIT;
