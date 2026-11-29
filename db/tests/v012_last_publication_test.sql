-- Проверка согласованного смысла published_at на чистой расходной основной БД V012.
-- psql -v ON_ERROR_STOP=1 -d afisha11 -f tests/v012_last_publication_test.sql
\set ON_ERROR_STOP on
SET search_path = afisha, public;
BEGIN;
DO $test$
DECLARE org bigint; place_id bigint; event_id bigint; last_time timestamptz;
BEGIN
    INSERT INTO user_account (role_id, login, email, password_hash, full_name)
    VALUES ((SELECT id FROM user_role WHERE code = 'organizer'), 'v012_test', 'v012_test@example.test',
            '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA', 'Проверочный организатор') RETURNING id INTO org;
    INSERT INTO venue (city_id, name, address) VALUES ((SELECT min(id) FROM city), 'Площадка V012', 'Адрес V012') RETURNING id INTO place_id;
    INSERT INTO event (organizer_id, venue_id, category_id, title, start_at, end_at)
    VALUES (org, place_id, (SELECT min(id) FROM category), 'Мероприятие V012', now() + interval '2 days', now() + interval '3 days') RETURNING id INTO event_id;
    UPDATE event SET status = 'published' WHERE id = event_id;
    IF (SELECT published_at IS NULL FROM event WHERE id = event_id) THEN RAISE EXCEPTION 'первая публикация без времени'; END IF;
    UPDATE event SET published_at = now() - interval '1 day' WHERE id = event_id;
    SELECT published_at INTO last_time FROM event WHERE id = event_id;
    UPDATE event SET status = 'draft' WHERE id = event_id;
    IF (SELECT published_at FROM event WHERE id = event_id) IS DISTINCT FROM last_time THEN
        RAISE EXCEPTION 'снятие не должно удалять время последней публикации';
    END IF;
    UPDATE event SET status = 'published' WHERE id = event_id;
    IF (SELECT published_at FROM event WHERE id = event_id) <= last_time THEN
        RAISE EXCEPTION 'повторная публикация должна обновить время';
    END IF;
    SELECT published_at INTO last_time FROM event WHERE id = event_id;
    UPDATE event SET status = 'published' WHERE id = event_id;
    IF (SELECT published_at FROM event WHERE id = event_id) IS DISTINCT FROM last_time THEN
        RAISE EXCEPTION 'повтор запроса без перехода не должен менять время';
    END IF;
END
$test$;
ROLLBACK;
\echo '=== V012: ВРЕМЯ ПУБЛИКАЦИИ ПРОВЕРЕНО ==='
