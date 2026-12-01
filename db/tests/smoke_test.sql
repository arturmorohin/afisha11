-- ============================================================================================
-- Афиша 11 · сценарные тесты бизнес-логики БД (всё выполняется в транзакции и откатывается)
--   psql -U postgres -d afisha11 -v ON_ERROR_STOP=1 -f tests/smoke_test.sql
-- Каждый блок печатает «OK: …»; при расхождении тест падает с понятным сообщением.
-- ============================================================================================
\set ON_ERROR_STOP on
SET search_path = afisha, public;
BEGIN;
\o /dev/null
CREATE FUNCTION pg_temp.assert(p_cond boolean, p_msg text) RETURNS void LANGUAGE plpgsql AS $f$
BEGIN
    IF p_cond IS NOT TRUE THEN RAISE EXCEPTION 'ТЕСТ НЕ ПРОЙДЕН: %', p_msg; END IF;
    RAISE NOTICE 'OK: %', p_msg;
END $f$;

CREATE FUNCTION pg_temp.expect_error(p_sql text, p_state text, p_msg text) RETURNS void LANGUAGE plpgsql AS $f$
BEGIN
    EXECUTE p_sql;
    RAISE EXCEPTION 'ТЕСТ НЕ ПРОЙДЕН: ожидалась ошибка % (%), но запрос выполнился', p_state, p_msg;
EXCEPTION WHEN OTHERS THEN
    IF SQLSTATE = p_state THEN
        RAISE NOTICE 'OK: % → ошибка % «%»', p_msg, SQLSTATE, SQLERRM;
    ELSE
        RAISE EXCEPTION 'ТЕСТ НЕ ПРОЙДЕН: %: ожидали %, получили % (%)', p_msg, p_state, SQLSTATE, SQLERRM;
    END IF;
END $f$;

-- pg_temp.assert и pg_temp.expect_error — вспомогательные проверки: они создаются во временной схеме сеанса и после
-- теста в базе не остаются. Внутри блоков DO их вызывают через PERFORM, а отдельной командой — «SELECT pg_temp.expect_error(...)»:
-- в PostgreSQL функцию вызывают оператором SELECT без FROM (CALL нужен только для процедур), а возвращаемое значение не нужно.

-- ---------------------------------------------------------------- 1. Покупка билетов
DO $t$
DECLARE o bigint; before_n int; after_n int; n int;
BEGIN
    PERFORM set_config('afisha.user_id', '1', true);
    SELECT quantity_available INTO before_n FROM ticket_type WHERE id = 2;
    o := fn_create_order(1, '[{"ticket_type_id": 2, "quantity": 2}]');
    SELECT quantity_available INTO after_n FROM ticket_type WHERE id = 2;
    PERFORM pg_temp.assert(after_n = before_n - 2, 'создание заказа резервирует билеты (остаток ' || before_n || ' → ' || after_n || ')');
    PERFORM pg_temp.assert((SELECT status = 'new' AND total_amount = 7000 AND expires_at > now() FROM order_header WHERE id = o),
                           'заказ создан в статусе new, сумма 7000, резерв активен');
    n := fn_pay_order(o, 'card');
    PERFORM pg_temp.assert(n = 2 AND (SELECT count(*) FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id WHERE oi.order_id = o) = 2,
                           'оплата выпускает 2 билета');
    PERFORM pg_temp.assert((SELECT status = 'paid' FROM order_header WHERE id = o), 'статус заказа paid');
    PERFORM pg_temp.assert(EXISTS (SELECT 1 FROM notification WHERE order_id = o AND notification_type = 'order_paid'), 'пользователь получил уведомление об оплате');
    PERFORM fn_cancel_order(o, 'user');
    PERFORM pg_temp.assert((SELECT status = 'refunded' FROM order_header WHERE id = o)
        AND (SELECT quantity_available FROM ticket_type WHERE id = 2) = before_n
        AND NOT EXISTS (SELECT 1 FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id WHERE oi.order_id = o AND t.status = 'valid'),
        'возврат: paid → refunded, остаток восстановлен, билеты аннулированы');
END $t$;

SELECT pg_temp.expect_error($$SELECT fn_create_order(1, '[{"ticket_type_id": 2, "quantity": 7}]')$$, 'UA004', 'лимит билетов в заказе (max_per_order = 6)');
SELECT pg_temp.expect_error($$SELECT fn_create_order(1, '[]')$$, 'UA009', 'пустая корзина');
SELECT pg_temp.expect_error($$SELECT fn_create_order(1, '[{"ticket_type_id": 2, "quantity": 1}, {"ticket_type_id": 4, "quantity": 1}]')$$, 'UA009', 'билеты разных мероприятий в одном заказе');
SELECT pg_temp.expect_error($$SELECT fn_create_order(6, '[{"ticket_type_id": 2, "quantity": 1}]')$$, 'UA040', 'заблокированный пользователь не может покупать');
SELECT pg_temp.expect_error($$SELECT fn_create_order(1, '[{"ticket_type_id": 8, "quantity": 1}]')$$, 'UA002', 'отменённое мероприятие недоступно для покупки');
SELECT pg_temp.expect_error($$SELECT fn_create_order(1, '[{"ticket_type_id": 15, "quantity": 1}]')$$, 'UA002', 'черновик недоступен для покупки');

DO $t$
BEGIN
    UPDATE ticket_type SET quantity_available = 1 WHERE id = 2;
    PERFORM pg_temp.expect_error($$SELECT fn_create_order(1, '[{"ticket_type_id": 2, "quantity": 2}]')$$, 'UA001', 'нехватка билетов');
    UPDATE venue SET is_ready = FALSE WHERE id = 1;
    PERFORM pg_temp.expect_error($$SELECT fn_create_order(1, '[{"ticket_type_id": 2, "quantity": 1}]')$$, 'UA005', 'площадка не готова');
END $t$;

-- несовершеннолетний пользователь и мероприятие 18+
DO $t$
DECLARE u bigint; e bigint; tt bigint;
BEGIN
    INSERT INTO user_account (role_id, login, email, password_hash, full_name, birth_date)
    VALUES (2, 'minor_test', 'minor@example.com', '$argon2id$v=19$m=65536,t=3,p=4$test$test', 'Тест Несовершеннолетний', current_date - interval '15 years')
    RETURNING id INTO u;
    INSERT INTO event (organizer_id, venue_id, category_id, title, description, start_at, end_at, age_limit, status)
    VALUES (3, 5, 4, 'Тест: 18+', 'Подробное описание мероприятия для проверки', now() + interval '5 days', now() + interval '5 days 3 hours', 18, 'published') RETURNING id INTO e;
    INSERT INTO ticket_type (event_id, name, price, quantity_total, quantity_available) VALUES (e, 'Тест', 100, 10, 10) RETURNING id INTO tt;
    PERFORM pg_temp.expect_error(format($$SELECT fn_create_order(%s, '[{"ticket_type_id": %s, "quantity": 1}]')$$, u, tt), 'UA011', 'возрастное ограничение 18+ для пользователя 15 лет');
END $t$;

-- срок возврата: мероприятие через 2 часа — возврат запрещён
DO $t$
DECLARE e bigint; tt bigint; o bigint;
BEGIN
    INSERT INTO event (organizer_id, venue_id, category_id, title, description, start_at, end_at, status)
    VALUES (3, 2, 6, 'Тест: скоро начнётся', 'Подробное описание мероприятия для проверки', now() + interval '2 hours', now() + interval '5 hours', 'published') RETURNING id INTO e;
    INSERT INTO ticket_type (event_id, name, price, quantity_total, quantity_available) VALUES (e, 'Тест', 100, 10, 10) RETURNING id INTO tt;
    o := fn_create_order(1, jsonb_build_array(jsonb_build_object('ticket_type_id', tt, 'quantity', 1)));
    PERFORM fn_pay_order(o, 'sbp');
    PERFORM pg_temp.expect_error(format('SELECT fn_cancel_order(%s, ''user'')', o), 'UA008', 'возврат позднее чем за 24 ч до начала запрещён');
END $t$;

-- истечение резерва
DO $t$
DECLARE o bigint; n int; s order_status;
BEGIN
    PERFORM fn_expire_orders();      -- резерв демо-заказа №7 длится 15 минут после установки: к моменту теста он мог истечь
    UPDATE ticket_type SET quantity_available = 1000 WHERE id = 2;
    UPDATE venue SET is_ready = TRUE WHERE id = 1;
    o := fn_create_order(2, '[{"ticket_type_id": 2, "quantity": 1}]');
    UPDATE order_header SET expires_at = now() - interval '1 minute' WHERE id = o;
    PERFORM pg_temp.expect_error(format('SELECT fn_pay_order(%s)', o), 'UA007', 'оплата после истечения резерва');
    n := fn_expire_orders();
    SELECT status INTO s FROM order_header WHERE id = o;
    PERFORM pg_temp.assert(n >= 1 AND s = 'cancelled', 'fn_expire_orders отменяет заказы с истёкшим резервом (отменено: ' || n || ')');
END $t$;

-- ---------------------------------------------------------------- 2. Машина состояний
SELECT pg_temp.expect_error($$UPDATE event SET status = 'published' WHERE id = 4$$, 'UA010', 'finished → published запрещён');
SELECT pg_temp.expect_error($$UPDATE order_header SET status = 'paid', paid_at = now() WHERE id = 8$$, 'UA010', 'cancelled → paid запрещён');
DO $t$
DECLARE before_review jsonb;
BEGIN
    SELECT to_jsonb(r) INTO before_review FROM review r WHERE id = 5 AND status = 'rejected';
    PERFORM pg_temp.assert(before_review IS NOT NULL, 'исходный отзыв rejected существует');
    PERFORM pg_temp.expect_error($$UPDATE review SET status = 'approved' WHERE id = 5 AND status = 'rejected'$$, 'UA010', 'rejected → approved минуя pending запрещён');
    PERFORM pg_temp.assert((SELECT to_jsonb(r) = before_review FROM review r WHERE id = 5), 'rejected → approved: строка не изменилась');
END $t$;
SELECT pg_temp.expect_error($$UPDATE ticket SET status = 'valid', used_at = NULL WHERE status = 'used'$$, 'UA010', 'used → valid запрещён');

-- ---------------------------------------------------------------- 3. Аудит
DO $t$
DECLARE a record; h text;
BEGIN
    PERFORM set_config('afisha.user_id', '3', true);
    PERFORM set_config('afisha.ip', '10.0.0.5', true);
    UPDATE event SET title = 'Осенний рок-концерт' WHERE id = 1;
    SELECT * INTO a FROM audit_log WHERE entity_type = 'event' AND entity_id = 1 ORDER BY id DESC LIMIT 1;
    PERFORM pg_temp.assert(a.user_id = 3 AND a.action = 'update' AND a.old_values ->> 'title' = 'Осенний концерт'
        AND a.new_values ->> 'title' = 'Осенний рок-концерт' AND host(a.ip_address) = '10.0.0.5',
        'аудит: автор, действие, старое и новое значение, IP');
    UPDATE user_account SET password_hash = '$argon2id$v=19$m=65536,t=3,p=4$new$newnewnew' WHERE id = 1;
    SELECT new_values::text INTO h FROM audit_log WHERE entity_type = 'user_account' AND entity_id = 1 ORDER BY id DESC LIMIT 1;
    PERFORM pg_temp.assert(h LIKE '%***изменено***%' AND h NOT LIKE '%argon2%', 'аудит: хэш пароля не попадает в журнал');
END $t$;
SELECT pg_temp.expect_error($$UPDATE audit_log SET severity = 'info' WHERE id = 1$$, 'UA030', 'аудит нельзя изменять');
SELECT pg_temp.expect_error($$DELETE FROM audit_log$$, 'UA030', 'аудит нельзя удалять');
SELECT pg_temp.expect_error($$TRUNCATE audit_log$$, 'UA030', 'аудит нельзя очищать');

-- ---------------------------------------------------------------- 4. Отзывы и рейтинг
SELECT pg_temp.expect_error($$INSERT INTO review (user_id, event_id, rating, content) VALUES (2, 1, 5, 'Хочу оценить мероприятие, на которое не покупал билет')$$, 'UA020', 'отзыв без купленного билета');
SELECT pg_temp.expect_error($$INSERT INTO review (user_id, event_id, rating, content) VALUES (1, 1, 5, 'Мероприятие ещё не началось, но оценка уже готова')$$, 'UA021', 'отзыв до начала мероприятия');
DO $t$
DECLARE r numeric; c int;
BEGIN
    PERFORM set_config('afisha.user_id', '4', true);
    UPDATE review SET status = 'approved', reject_reason = NULL WHERE id = 4;
    SELECT rating_avg, rating_count INTO r, c FROM event WHERE id = 4;
    PERFORM pg_temp.assert(r = 4.00 AND c = 2, 'одобрение отзыва пересчитывает рейтинг: (5 + 3) / 2 = ' || r);
    PERFORM pg_temp.assert((SELECT moderated_by = 4 AND moderated_at IS NOT NULL FROM review WHERE id = 4), 'штамп модератора проставлен автоматически');
    PERFORM pg_temp.assert(EXISTS (SELECT 1 FROM notification WHERE user_id = 2 AND notification_type = 'review_moderated' AND event_id = 4 ORDER BY id DESC LIMIT 1), 'автор уведомлён о решении');
    UPDATE review SET rating = 1, content = 'После лекции передумал: материал оказался слишком базовым для меня.' WHERE id = 1;
    PERFORM pg_temp.assert((SELECT status = 'pending' FROM review WHERE id = 1), 'правка одобренного отзыва отправляет его на повторную модерацию');
    SELECT rating_avg, rating_count INTO r, c FROM event WHERE id = 4;
    PERFORM pg_temp.assert(r = 3.00 AND c = 1, 'рейтинг пересчитан без отзыва на модерации: ' || r);
END $t$;

-- ---------------------------------------------------------------- 5. Мероприятия: публикация, корзина, отмена
DO $t$
DECLARE n_before int; n_after int;
BEGIN
    SELECT count(*) INTO n_before FROM notification WHERE user_id = 1 AND notification_type = 'new_event';
    UPDATE event SET status = 'published' WHERE id = 9;
    SELECT count(*) INTO n_after FROM notification WHERE user_id = 1 AND notification_type = 'new_event';
    PERFORM pg_temp.assert(n_after = n_before + 1, 'публикация уведомляет подписчика организатора (artur подписан на elena)');
    PERFORM pg_temp.assert((SELECT published_at IS NOT NULL FROM event WHERE id = 9), 'published_at проставляется при публикации');
END $t$;
SELECT pg_temp.expect_error($$SELECT fn_soft_delete_event(2, 3)$$, 'UA050', 'нельзя удалить мероприятие с активными заказами');
SELECT pg_temp.expect_error($$UPDATE event SET status = 'draft' WHERE id = 2$$, 'UA050', 'нельзя снять с публикации мероприятие с заказами');
DO $t$
BEGIN
    PERFORM fn_soft_delete_event(12, 3);
    PERFORM pg_temp.assert(EXISTS (SELECT 1 FROM v_event_trash WHERE id = 12 AND deleted_by = 3) AND NOT EXISTS (SELECT 1 FROM v_event_catalog WHERE id = 12), 'мягкое удаление: мероприятие в корзине и пропало из каталога');
    PERFORM fn_restore_event(12);
    PERFORM pg_temp.assert(EXISTS (SELECT 1 FROM v_event_catalog WHERE id = 12), 'восстановление из корзины');
    PERFORM pg_temp.assert(EXISTS (SELECT 1 FROM audit_log WHERE entity_type = 'event' AND entity_id = 12 AND action = 'delete')
                       AND EXISTS (SELECT 1 FROM audit_log WHERE entity_type = 'event' AND entity_id = 12 AND action = 'restore'), 'аудит фиксирует удаление и восстановление');
END $t$;
DO $t$
DECLARE o1 order_status; o7 order_status;
BEGIN
    UPDATE event SET status = 'cancelled' WHERE id = 3;     -- у мероприятия 3 есть оплаченный заказ 10
    SELECT status INTO o1 FROM order_header WHERE id = 10;
    PERFORM pg_temp.assert(o1 = 'refunded' AND (SELECT quantity_available FROM ticket_type WHERE id = 5) = 5000
        AND NOT EXISTS (SELECT 1 FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id WHERE oi.order_id = 10 AND t.status = 'valid'),
        'отмена мероприятия возвращает оплаченные заказы, билеты и остаток');
    PERFORM pg_temp.assert(EXISTS (SELECT 1 FROM notification WHERE order_id = 10 AND notification_type = 'event_cancelled'), 'покупатель уведомлён об отмене');
END $t$;

-- ---------------------------------------------------------------- 6. Рекомендации
DO $t$
DECLARE n int; top record;
BEGIN
    SELECT count(*) INTO n FROM fn_recommend_events(1, 20);
    PERFORM pg_temp.assert(n > 0, 'fn_recommend_events вернула ' || n || ' рекомендаций для artur');
    SELECT * INTO top FROM fn_recommend_events(1, 5) LIMIT 1;
    PERFORM pg_temp.assert(top.score > 0 AND top.reason ? 'interests', 'у рекомендации есть балл и обоснование: ' || top.reason::text);
    PERFORM pg_temp.assert(NOT EXISTS (SELECT 1 FROM fn_recommend_events(1, 50) r JOIN order_item oi ON TRUE
         JOIN order_header o ON o.id = oi.order_id AND o.user_id = 1 AND o.status IN ('new','paid','completed')
         JOIN ticket_type tt ON tt.id = oi.ticket_type_id AND tt.event_id = r.event_id), 'уже купленные мероприятия не рекомендуются');
    n := fn_refresh_recommendations(1);
    PERFORM pg_temp.assert(n > 0 AND (SELECT count(*) FROM recommendation WHERE user_id = 1) >= n, 'кеш рекомендаций пересчитан: ' || n || ' записей');
    UPDATE recommendation SET is_dismissed = TRUE WHERE user_id = 1 AND event_id = (SELECT event_id FROM fn_recommend_events(1, 1));
    PERFORM fn_refresh_recommendations(1);
    PERFORM pg_temp.assert((SELECT count(*) FROM recommendation WHERE user_id = 1 AND is_dismissed) >= 1, '«Не интересно» сохраняется при пересчёте');
END $t$;

-- ---------------------------------------------------------------- 7. Вход и блокировка
DO $t$
DECLARE r jsonb; i int;
BEGIN
    FOR i IN 1..4 LOOP
        r := fn_register_login_attempt('sofia', FALSE, '10.1.1.1');
    END LOOP;
    PERFORM pg_temp.assert((r ->> 'locked')::boolean = FALSE, '4 неудачные попытки — блокировки ещё нет');
    r := fn_register_login_attempt('sofia', FALSE, '10.1.1.1');
    PERFORM pg_temp.assert((r ->> 'locked')::boolean = TRUE, '5-я неудачная попытка блокирует вход');
    r := fn_register_login_attempt('sofia', NULL, '10.1.1.1');
    PERFORM pg_temp.assert((r ->> 'locked')::boolean = TRUE AND r ->> 'reason' = 'locked', 'предварительная проверка видит блокировку до проверки пароля');
    UPDATE user_account SET locked_until = now() - interval '1 second' WHERE login = 'sofia';
    r := fn_register_login_attempt('SOFIA@example.com', TRUE, '10.1.1.1');
    PERFORM pg_temp.assert((r ->> 'ok')::boolean AND (SELECT failed_login_count = 0 AND last_login_at > now() - interval '1 minute' FROM user_account WHERE login = 'sofia'),
        'успешный вход (по e-mail без учёта регистра) сбрасывает счётчик');
    r := fn_register_login_attempt('igor', TRUE);
    PERFORM pg_temp.assert(r ->> 'reason' = 'blocked', 'заблокированный администратором пользователь не входит');
    PERFORM pg_temp.assert((SELECT count(*) FROM audit_log WHERE action = 'login_failed' AND severity = 'security') >= 2, 'попытки взлома фиксируются в аудите (severity = security)');
END $t$;

-- ---------------------------------------------------------------- 8. Кеш внешнего API
DO $t$
DECLARE k char(64) := encode(digest('test-key', 'sha256'), 'hex'); g record;
BEGIN
    PERFORM fn_api_cache_put('kudago', k, 'https://kudago.com/public-api/v1.4/events/', '{"page": 1}', '{"count": 1}', 200);
    SELECT * INTO g FROM fn_api_cache_get('kudago', k);
    PERFORM pg_temp.assert(g.out_state = 'fresh' AND g.out_body ->> 'count' = '1', 'кеш: свежий ответ');
    PERFORM pg_temp.assert((SELECT hit_count = 1 AND size_bytes > 0 FROM api_cache WHERE cache_key = k), 'кеш: счётчик обращений и размер');
    PERFORM fn_api_cache_put('kudago', k, 'https://kudago.com/public-api/v1.4/events/', '{"page": 1}', NULL, 503, 'HTTP 503');
    SELECT * INTO g FROM fn_api_cache_get('kudago', k);
    PERFORM pg_temp.assert(g.out_state = 'stale' AND g.out_body ->> 'count' = '1', 'кеш: при ошибке API отдаётся устаревший ответ (работа при недоступном API)');
    UPDATE api_cache SET status = 'invalidated' WHERE cache_key = k;
    PERFORM pg_temp.assert(NOT EXISTS (SELECT 1 FROM fn_api_cache_get('kudago', k)), 'кеш: инвалидированная запись не отдаётся');
    PERFORM pg_temp.assert(fn_purge_api_cache(7) >= 1, 'очистка кеша удаляет инвалидированные записи');
END $t$;

-- ---------------------------------------------------------------- 9. Целостность и обслуживание
SELECT pg_temp.expect_error($$INSERT INTO subscription (user_id, category_id, venue_id) VALUES (1, 2, 3)$$, '23514', 'подписка допускает ровно один объект');
SELECT pg_temp.expect_error($$INSERT INTO user_account (role_id, login, email, password_hash, full_name) VALUES (2, 'plain', 'plain@example.com', 'password123', 'Без хэша')$$, '23514', 'пароль в открытом виде не принимается (CHECK argon2)');
SELECT pg_temp.expect_error($$INSERT INTO event (venue_id, category_id, title, start_at, end_at) VALUES (1, 1, 'Без организатора', now(), now() + interval '1 hour')$$, '23514', 'мероприятие без организатора и без источника API недопустимо');
SELECT pg_temp.expect_error($$UPDATE ticket_type SET quantity_available = quantity_total + 1 WHERE id = 1$$, '23514', 'остаток не может превышать общее количество');
SELECT pg_temp.expect_error($$INSERT INTO favorite (user_id, event_id) VALUES (1, 1)$$, '23505', 'дубликат избранного (UNIQUE)');
DO $t$
DECLARE c jsonb; events_before jsonb; interests_before jsonb; subs_before jsonb; audit_before jsonb;
        control_id bigint; violated text; failed boolean := false;
BEGIN
    SELECT to_jsonb(x) INTO c FROM category x WHERE id = 1;
    SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY id), '[]') INTO events_before FROM event x WHERE category_id = 1;
    SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY id), '[]') INTO interests_before FROM interest x WHERE category_id = 1;
    SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY id), '[]') INTO subs_before FROM subscription x WHERE category_id = 1;
    PERFORM pg_temp.assert(c IS NOT NULL AND jsonb_array_length(events_before) > 0, 'категория имеет связанные мероприятия');
    -- Та же операция для категории без ссылок: положительный контроль.
    INSERT INTO category (name, slug) VALUES ('ПТ37 контроль ' || pg_backend_pid(), 'pt37-control-' || pg_backend_pid()) RETURNING id INTO control_id;
    DELETE FROM category WHERE id = control_id;
    PERFORM pg_temp.assert(NOT EXISTS (SELECT 1 FROM category WHERE id = control_id), 'несвязанная категория удаляется');
    SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY id), '[]') INTO audit_before FROM audit_log x;
    BEGIN
        DELETE FROM category WHERE id = 1;
    EXCEPTION WHEN foreign_key_violation THEN
        GET STACKED DIAGNOSTICS violated = CONSTRAINT_NAME;
        failed := true;
    END;
    -- У категории могут быть и интересы; обе связи запрещают удаление.
    PERFORM pg_temp.assert(failed AND violated IN ('fk_event_category', 'fk_interest_category'), '23503 вызван RESTRICT связанной категории: ' || COALESCE(violated, 'нет'));
    PERFORM pg_temp.assert((SELECT to_jsonb(x) = c FROM category x WHERE id = 1), 'связанная категория не изменилась');
    PERFORM pg_temp.assert((SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY id), '[]') = events_before FROM event x WHERE category_id = 1), 'связанные мероприятия не изменились');
    PERFORM pg_temp.assert((SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY id), '[]') = interests_before FROM interest x WHERE category_id = 1), 'связанные интересы не изменились');
    PERFORM pg_temp.assert((SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY id), '[]') = subs_before FROM subscription x WHERE category_id = 1), 'подписки не изменились');
    PERFORM pg_temp.assert((SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY id), '[]') = audit_before FROM audit_log x), 'аудит не изменился');
END $t$;
DO $t$
DECLARE r jsonb;
BEGIN
    r := fn_run_maintenance();
    PERFORM pg_temp.assert(r ? 'orders_expired' AND r ? 'events_finished', 'fn_run_maintenance выполняется: ' || r::text);
END $t$;

-- ---------------------------------------------------------------- 10. Справочные данные (миграция V010)
DO $t$
DECLARE n int;
BEGIN
    PERFORM pg_temp.assert((SELECT count(*) FROM user_role WHERE code IN ('guest', 'user', 'organizer', 'moderator', 'admin')) = 5,
        'справочники: пять ролей (guest, user, organizer, moderator, admin)');
    PERFORM pg_temp.assert((SELECT permissions ? 'all' FROM user_role WHERE code = 'admin'), 'права администратора заданы ключом all');
    PERFORM pg_temp.assert((SELECT count(*) FROM status_transition) = 28, 'справочники: 28 допустимых переходов статусов');
    SELECT count(DISTINCT entity_type) INTO n FROM status_transition;
    PERFORM pg_temp.assert(n = 6, 'справочники: переходы описаны для шести сущностей (' || n || ')');
    PERFORM pg_temp.assert((SELECT count(*) FROM app_setting) >= 14, 'справочники: не менее 14 настроек приложения');
    PERFORM pg_temp.assert(fn_setting_int('max_tickets_per_order', 0) = 10 AND fn_setting_int('trash_keep_days', 0) = 30
                           AND fn_setting_int('order_reservation_minutes', 0) = 15, 'настройки: 10 билетов в заказе, 30 суток в корзине, резерв 15 минут');
    PERFORM pg_temp.assert((SELECT setting_value ->> 'system' = 'false' AND setting_value ->> 'new_event' = 'true'
                              FROM app_setting WHERE setting_key = 'notification_defaults'), 'настройки: типы уведомлений по умолчанию');
    PERFORM pg_temp.assert((SELECT count(*) FROM api_source WHERE code IN ('kudago', 'nominatim', 'open_meteo')) = 3, 'справочники: три внешних источника API');
    PERFORM pg_temp.assert((SELECT count(*) FROM city) >= 5 AND (SELECT count(*) FROM category) >= 8 AND (SELECT count(*) FROM interest) >= 16,
        'справочники: города, категории и интересы');
END $t$;

-- ---------------------------------------------------------------- 11. Лимит билетов в одном заказе
DO $t$
DECLARE o bigint;
BEGIN
    PERFORM set_config('afisha.user_id', '1', true);
    PERFORM pg_temp.expect_error($$SELECT fn_create_order(1, '[{"ticket_type_id": 13, "quantity": 10}, {"ticket_type_id": 14, "quantity": 1}]')$$,
        'UA004', 'в заказе не более 10 билетов суммарно по всем типам (10 + 1)');
    PERFORM pg_temp.expect_error($$SELECT fn_create_order(1, '[{"ticket_type_id": 2, "quantity": 4}, {"ticket_type_id": 2, "quantity": 3}]')$$,
        'UA004', 'повторы одного типа суммируются: 4 + 3 превышают лимит типа билета (6)');
    o := fn_create_order(1, '[{"ticket_type_id": 13, "quantity": 10}]');
    PERFORM pg_temp.assert((SELECT sum(quantity) FROM order_item WHERE order_id = o) = 10, 'ровно 10 билетов в заказе допускается');
    o := fn_create_order(1, '[{"ticket_type_id": 2, "quantity": 2}, {"ticket_type_id": 2, "quantity": 3}]');
    PERFORM pg_temp.assert((SELECT count(*) = 1 AND max(quantity) = 5 FROM order_item WHERE order_id = o),
        'повторы одного типа объединяются в одну позицию заказа (2 + 3 = 5)');
    UPDATE app_setting SET setting_value = '3' WHERE setting_key = 'max_tickets_per_order';
    PERFORM pg_temp.expect_error($$SELECT fn_create_order(1, '[{"ticket_type_id": 13, "quantity": 4}]')$$,
        'UA004', 'лимит заказа берётся из настройки max_tickets_per_order (3)');
    UPDATE app_setting SET setting_value = '10' WHERE setting_key = 'max_tickets_per_order';
END $t$;

-- ---------------------------------------------------------------- 12. Корзина мероприятий и окончательная очистка
DO $t$
DECLARE e_old bigint; e_new bigint; n int;
BEGIN
    INSERT INTO event (venue_id, category_id, organizer_id, title, start_at, end_at)
    VALUES (1, 1, 3, 'Тест корзины: удалено давно', now() + interval '10 days', now() + interval '11 days') RETURNING id INTO e_old;
    INSERT INTO event (venue_id, category_id, organizer_id, title, start_at, end_at)
    VALUES (1, 1, 3, 'Тест корзины: удалено недавно', now() + interval '10 days', now() + interval '11 days') RETURNING id INTO e_new;
    PERFORM fn_soft_delete_event(e_old, 3);
    PERFORM fn_soft_delete_event(e_new, 3);
    PERFORM pg_temp.assert((SELECT count(*) FROM v_event_trash WHERE id IN (e_old, e_new)) = 2, 'удалённые мероприятия видны в корзине (v_event_trash)');
    UPDATE event SET deleted_at = now() - interval '40 days' WHERE id = e_old;
    UPDATE event SET deleted_at = now() - interval '5 days'  WHERE id = e_new;
    UPDATE event SET deleted_at = now() - interval '40 days', deleted_by = 3 WHERE id = 4;
    n := fn_purge_trash();
    PERFORM pg_temp.assert(n >= 1 AND NOT EXISTS (SELECT 1 FROM event WHERE id = e_old), 'корзина: мероприятие старше 30 суток без заказов удалено окончательно');
    PERFORM pg_temp.assert(EXISTS (SELECT 1 FROM event WHERE id = e_new), 'корзина: недавно удалённое мероприятие осталось');
    PERFORM pg_temp.assert(EXISTS (SELECT 1 FROM event WHERE id = 4), 'корзина: мероприятие с оформленными заказами не удаляется, даже если срок вышел');
    n := fn_purge_trash(3);
    PERFORM pg_temp.assert(n >= 1 AND NOT EXISTS (SELECT 1 FROM event WHERE id = e_new), 'корзина: срок хранения можно задать параметром (3 суток)');
    PERFORM fn_restore_event(4);
    PERFORM pg_temp.assert((SELECT deleted_at IS NULL FROM event WHERE id = 4), 'мероприятие восстанавливается из корзины');
    PERFORM pg_temp.assert(fn_run_maintenance() ? 'trash_purged', 'служебный проход возвращает число удалённых из корзины (trash_purged)');
END $t$;

-- ---------------------------------------------------------------- 13. Ограничения логина и отзыва
SELECT pg_temp.expect_error($$INSERT INTO user_account (role_id, login, email, password_hash, full_name) VALUES (2, 'ab', 'ab@example.com', '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA', 'Короткий логин')$$,
    '23514', 'логин короче 3 символов отклоняется (CHECK)');
SELECT pg_temp.expect_error($$INSERT INTO user_account (role_id, login, email, password_hash, full_name) VALUES (2, 'bad login!', 'bad@example.com', '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA', 'Недопустимые символы')$$,
    '23514', 'логин допускает только латиницу, цифры и _ (CHECK)');
SELECT pg_temp.expect_error($$INSERT INTO user_account (role_id, login, email, password_hash, full_name) VALUES (2, 'aaaaaaaaaaaaaaaaaaaaa', 'long@example.com', '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA', 'Логин в 21 символ')$$,
    '22001', 'логин длиннее 20 символов отклоняется (VARCHAR(20))');
SELECT pg_temp.expect_error($$UPDATE review SET content = 'коротко' WHERE id = 1$$, '23514', 'текст отзыва короче 20 символов отклоняется (CHECK)');
SELECT pg_temp.expect_error($$UPDATE review SET content = repeat('а', 1001) WHERE id = 1$$, '23514', 'текст отзыва длиннее 1000 символов отклоняется (CHECK)');
DO $t$
BEGIN
    UPDATE review SET content = repeat('а', 1000) WHERE id = 1;
    UPDATE review SET content = repeat('б', 20) WHERE id = 1;
    INSERT INTO user_account (role_id, login, email, password_hash, full_name)
    VALUES (2, 'abc', 'abc@example.com', '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA', 'Логин из 3 символов'),
           (2, repeat('u', 20), 'u20@example.com', '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA', 'Логин из 20 символов');
    PERFORM pg_temp.assert(TRUE, 'граничные значения принимаются: отзыв из 20 и 1000 символов, логин из 3 и 20 символов');
END $t$;

\o
\echo '=== ВСЕ ТЕСТЫ ПРОЙДЕНЫ ==='
ROLLBACK;
