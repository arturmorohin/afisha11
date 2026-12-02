-- ============================================================================================
-- Афиша 11 · проверка установки БЕЗ демонстрационных данных (чистая база для боевого запуска)
--
--   psql -U postgres -v owner_password=... -v app_password=... -v readonly_password=... -v backup_password=... \
--        -v no_seed=1 -f install.sql
--   psql -U postgres -d afisha11 -v ON_ERROR_STOP=1 -f tests/clean_install_test.sql
--
-- Что проверяется: миграции V000–V019 применены, справочные данные загружены, демо-учётных записей нет, а вся цепочка
-- «пользователи → площадка → мероприятие → публикация → заказ → оплата → возврат» работает на пустой базе.
-- Тест выполняется в транзакции и откатывается; запускать его нужно ДО создания администратора (tools/create_admin.py).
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

-- ---------------------------------------------------------------- 1. Миграции и состояние чистой базы
DO $t$
BEGIN
    PERFORM pg_temp.assert((SELECT count(*) FROM schema_migration) = 20 AND (SELECT max(version) FROM schema_migration) = 'V019',
        'применены миграции V000–V019 (20 записей в schema_migration)');
    PERFORM pg_temp.assert((SELECT count(*) FROM pg_tables WHERE schemaname = 'afisha') = 34, 'создано 34 таблицы схемы afisha');
    PERFORM pg_temp.assert((SELECT count(*) FROM user_account) = 0 AND (SELECT count(*) FROM event) = 0
                           AND (SELECT count(*) FROM order_header) = 0 AND (SELECT count(*) FROM audit_log) = 0,
        'пользовательских данных нет (тест рассчитан на установку с -v no_seed=1)');
END $t$;

-- ---------------------------------------------------------------- 2. Справочные данные
DO $t$
BEGIN
    PERFORM pg_temp.assert((SELECT count(*) FROM user_role) = 5, 'справочник ролей: 5');
    PERFORM pg_temp.assert((SELECT count(*) FROM status_transition) = 28, 'переходы статусов: 28');
    PERFORM pg_temp.assert((SELECT count(*) FROM app_setting) = 14, 'настройки приложения: 14');
    PERFORM pg_temp.assert((SELECT count(*) FROM api_source) = 3 AND NOT EXISTS (SELECT 1 FROM api_source WHERE code = 'ticketmaster'),
        'внешние источники: kudago, nominatim, open_meteo (демонстрационный ticketmaster не загружается)');
    PERFORM pg_temp.assert((SELECT count(*) FROM city) = 5 AND (SELECT count(*) FROM category) = 9 AND (SELECT count(*) FROM interest) = 16,
        'справочники: 5 городов, 9 категорий, 16 интересов');
    PERFORM pg_temp.assert((SELECT count(*) FROM category WHERE slug = 'other' AND name = 'Другое') = 1,
        'V011 добавляет категорию по умолчанию с кодом other');
    PERFORM pg_temp.assert((SELECT bool_and(api_key_encrypted IS NULL) FROM api_source), 'в справочных данных нет ключей и секретов');
    PERFORM pg_temp.assert(NOT EXISTS (SELECT 1 FROM user_account WHERE login IN ('artur', 'sofia', 'elena', 'maxim', 'admin', 'igor')),
        'демонстрационных учётных записей нет');
END $t$;

-- ---------------------------------------------------------------- 3. Сквозной сценарий на пустой базе
DO $t$
DECLARE
    h text := '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA';
    u_org bigint; u_buy bigint; u_adm bigint; v bigint; e bigint; tt bigint; o bigint; n int; r jsonb; st order_status; before_event jsonb;
BEGIN
    INSERT INTO user_account (role_id, login, email, password_hash, full_name)
    VALUES ((SELECT id FROM user_role WHERE code = 'admin'), 'clean_admin', 'clean_admin@example.com', h, 'Проверочный администратор') RETURNING id INTO u_adm;
    INSERT INTO user_account (role_id, login, email, password_hash, full_name)
    VALUES ((SELECT id FROM user_role WHERE code = 'organizer'), 'clean_org', 'clean_org@example.com', h, 'Проверочный организатор') RETURNING id INTO u_org;
    INSERT INTO user_account (role_id, login, email, password_hash, full_name, birth_date)
    VALUES ((SELECT id FROM user_role WHERE code = 'user'), 'clean_buyer', 'clean_buyer@example.com', h, 'Проверочный покупатель', DATE '1995-01-01') RETURNING id INTO u_buy;
    PERFORM set_config('afisha.user_id', u_org::text, true);

    INSERT INTO venue (city_id, name, address, capacity) VALUES ((SELECT min(id) FROM city), 'Проверочная площадка', 'ул. Проверочная, 1', 500) RETURNING id INTO v;
    INSERT INTO event (organizer_id, venue_id, category_id, title, description, start_at, end_at)
    VALUES (u_org, v, (SELECT min(id) FROM category), 'Проверочное мероприятие', 'Подробное описание проверочного мероприятия', now() + interval '10 days', now() + interval '10 days 3 hours') RETURNING id INTO e;
    INSERT INTO ticket_type (event_id, name, price, quantity_total, quantity_available, max_per_order)
    VALUES (e, 'Стандарт', 1500, 100, 100, 6) RETURNING id INTO tt;
    PERFORM pg_temp.assert((SELECT status = 'draft' AND published_at IS NULL FROM event WHERE id = e), 'мероприятие создано черновиком');

    PERFORM pg_temp.expect_error(format('SELECT fn_create_order(%s, ''[{"ticket_type_id": %s, "quantity": 1}]'')', u_buy, tt),
        'UA002', 'черновик недоступен для покупки');
    SELECT to_jsonb(ev) INTO before_event FROM event ev WHERE id = e;
    PERFORM pg_temp.expect_error(format('UPDATE event SET status = ''finished'' WHERE id = %s', e), 'UA010', 'draft → finished запрещён таблицей переходов');
    PERFORM pg_temp.assert((SELECT to_jsonb(ev) = before_event FROM event ev WHERE id = e), 'draft → finished: строка не изменилась');
    UPDATE event SET status = 'published' WHERE id = e;
    PERFORM pg_temp.assert((SELECT status = 'published' AND published_at IS NOT NULL FROM event WHERE id = e), 'публикация: draft → published, время публикации проставлено');
    PERFORM pg_temp.assert((SELECT count(*) FROM v_event_catalog WHERE id = e) = 1, 'опубликованное мероприятие видно в каталоге (v_event_catalog)');

    PERFORM set_config('afisha.user_id', u_buy::text, true);
    o := fn_create_order(u_buy, format('[{"ticket_type_id": %s, "quantity": 2}]', tt)::jsonb);
    PERFORM pg_temp.assert((SELECT status = 'new' AND total_amount = 3000 AND order_number LIKE 'A11-%' FROM order_header WHERE id = o) AND
                           (SELECT quantity_available = 98 FROM ticket_type WHERE id = tt), 'заказ: резерв 2 билетов, сумма 3000, номер A11-…');
    n := fn_pay_order(o, 'card');
    PERFORM pg_temp.assert(n = 2 AND (SELECT count(DISTINCT ticket_code) FROM v_user_ticket WHERE order_id = o) = 2, 'оплата: выпущено 2 билета с разными кодами');
    PERFORM pg_temp.assert(EXISTS (SELECT 1 FROM notification WHERE user_id = u_buy AND notification_type = 'order_paid'), 'уведомление об оплате создано');
    st := fn_cancel_order(o, 'user');
    PERFORM pg_temp.assert(st = 'refunded' AND (SELECT quantity_available = 100 FROM ticket_type WHERE id = tt),
        'возврат за более чем 24 ч до начала: заказ refunded, остаток восстановлен');

    PERFORM pg_temp.assert((SELECT count(*) FROM audit_log WHERE user_id = u_buy) >= 2, 'аудит записывает действия покупателя');
    PERFORM pg_temp.assert((SELECT users_total = 3 AND events_total = 1 AND events_published = 1 FROM v_admin_dashboard), 'панель администратора считает данные (v_admin_dashboard)');
    PERFORM pg_temp.assert((SELECT count(*) FROM fn_recommend_events(u_buy, 5)) >= 0, 'рекомендации работают без интересов и подписок');
    r := fn_register_login_attempt('clean_buyer', TRUE, '127.0.0.1');
    PERFORM pg_temp.assert((r ->> 'ok')::boolean, 'успешный вход фиксируется (fn_register_login_attempt)');
    r := fn_run_maintenance();
    PERFORM pg_temp.assert(r ? 'orders_expired' AND r ? 'events_finished' AND r ? 'trash_purged', 'служебный проход выполняется: ' || r::text);
END $t$;

\o
\echo '=== УСТАНОВКА БЕЗ ДЕМО-ДАННЫХ РАБОТАЕТ ==='
ROLLBACK;
