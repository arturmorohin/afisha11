-- ============================================================================================
-- Афиша 11 · демонстрационные данные (4–13 записей в каждой таблице, согласованы по внешним ключам)
-- Выполняется суперпользователем после схемы. Пользовательские триггеры на время загрузки
-- отключаются (рейтинги, остатки и признаки пересчитываются явно в конце), FK и CHECK работают.
-- Демо-пароли: artur / Artur#2026, sofia / Sofia#2026, elena / Elena#2026,
--              maxim / Maxim#2026, admin / Admin#2026, igor / Igor#2026 (заблокирован)
-- ============================================================================================
SET search_path = afisha, public;
BEGIN;

-- Даты ниже записаны относительно 22.10.2026; sd() сдвигает их на число суток до дня установки.
CREATE FUNCTION pg_temp.sd(p_ts timestamptz) RETURNS timestamptz LANGUAGE sql STABLE AS
$$ SELECT p_ts + (CURRENT_DATE - DATE '2026-10-22') * interval '1 day' $$;

DO $do$ DECLARE r record; BEGIN
  FOR r IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'afisha' AND c.relkind = 'r' LOOP
    EXECUTE format('ALTER TABLE afisha.%I DISABLE TRIGGER USER', r.relname);
  END LOOP;
END $do$;

-- ---------------------------------------------------------------- справочники
-- Роли, города, категории, интересы, внешние API-источники, настройки и переходы статусов уже загружены миграцией
-- V010 (out/migrations/V010__reference_data.up.sql). Ниже — только то, что нужно для демонстрации.

-- ---------------------------------------------------------------- api_source: состояние синхронизации и пример источника с ключом
UPDATE api_source SET last_sync_at = pg_temp.sd('2026-10-21 09:00+03'), last_status = 'ok' WHERE code = 'kudago';
UPDATE api_source SET last_sync_at = pg_temp.sd('2026-10-20 12:30+03'), last_status = 'ok' WHERE code = 'nominatim';
UPDATE api_source SET last_sync_at = pg_temp.sd('2026-10-21 18:00+03'), last_status = 'ok' WHERE code = 'open_meteo';
INSERT INTO api_source (id, code, name, base_url, auth_type, api_key_encrypted, user_agent, timeout_sec, retry_count,
                        retry_delay_ms, rate_limit_per_sec, cache_ttl_sec, auto_sync_enabled, sync_interval_min,
                        last_sync_at, last_status, docs_url, is_enabled) VALUES
(4, 'ticketmaster', 'Ticketmaster Discovery API (билетный API, нужен ключ)', 'https://app.ticketmaster.com/discovery/v2', 'api_key',
    pgp_sym_encrypt('DEMO-KEY-NOT-REAL', 'change_me_secret'), 'Afisha11/1.0', 10, 3, 500, 5.00, 3600, FALSE, 720, NULL, 'never',
    'https://developer.ticketmaster.com/products-and-docs/apis/discovery-api/v2/', FALSE);


-- ---------------------------------------------------------------- user_account
INSERT INTO user_account (id, role_id, city_id, login, email, password_hash, full_name, phone, birth_date, locale,
                          notification_prefs, two_factor_enabled, two_factor_secret_enc, is_active, must_change_password,
                          last_login_at, created_at) VALUES
(1, 2, 1, 'artur', 'artur@example.com', '$argon2id$v=19$m=65536,t=3,p=4$eMtTfBlldTMKjSvm7GtuJQ$cAGF0rG81TQc270BGHkuX8MUY3mBNHsLZSUQYXYe2P0', 'Морохин Артур', '+79990000001', '1999-05-14', 'ru',
    '{"new_event": true, "order": true, "review": true, "system": true}', FALSE, NULL, TRUE, FALSE, pg_temp.sd('2026-10-21 20:15+03'), pg_temp.sd('2026-09-01 10:00+03')),
(2, 2, 2, 'sofia', 'sofia@example.com', '$argon2id$v=19$m=65536,t=3,p=4$tjw/QJ227+u9BZJYJYCn0g$10cSmtNhXCUKvfXsG33ef7BaILeKx/4KuUUWbM+hf0o', 'Соколова Софья', '+79990000002', '1998-11-02', 'ru',
    '{"new_event": true, "order": true, "review": true, "system": false}', FALSE, NULL, TRUE, FALSE, pg_temp.sd('2026-10-21 18:40+03'), pg_temp.sd('2026-09-02 11:00+03')),
(3, 3, 1, 'elena', 'elena@example.com', '$argon2id$v=19$m=65536,t=3,p=4$rgQT251OxAL+BhiEIUljCQ$Z0zG1UJE/XAziUtAGm/gOKBjWvuRqWIpF5eJ28R7UC0', 'Крылова Елена', '+79990000003', '1990-03-21', 'ru',
    '{"new_event": false, "order": true, "review": true, "system": true}', FALSE, NULL, TRUE, FALSE, pg_temp.sd('2026-10-21 12:05+03'), pg_temp.sd('2026-09-02 12:00+03')),
(4, 4, 1, 'maxim', 'maxim@example.com', '$argon2id$v=19$m=65536,t=3,p=4$1zjjVOawhO4rO5BhepvTEQ$9zmGF1XNixJSdT7GNxoinHkrNzxecRu1AjeyKWhy/oc', 'Орлов Максим', '+79990000004', '1995-07-30', 'ru',
    '{"new_event": true, "order": true, "review": true, "system": true}', FALSE, NULL, TRUE, FALSE, pg_temp.sd('2026-10-20 09:30+03'), pg_temp.sd('2026-09-03 09:00+03')),
(5, 5, 1, 'admin', 'admin@example.com', '$argon2id$v=19$m=65536,t=3,p=4$e9/ZSg24Yw0Phr0zNU1tSg$A8g5KVCcvWexegpJMLVFv7tqNGgRMXgTFkfQMO6KpcI', 'Администратор системы', NULL, NULL, 'ru',
    '{"new_event": false, "order": false, "review": false, "system": true}', TRUE, pgp_sym_encrypt('JBSWY3DPEHPK3PXP', 'change_me_secret'), TRUE, FALSE,
    pg_temp.sd('2026-10-22 08:00+03'), pg_temp.sd('2026-09-01 09:00+03')),
(6, 2, 3, 'igor', 'igor@example.com', '$argon2id$v=19$m=65536,t=3,p=4$6OTE+ApA9gzTKnFKoxy7qg$7HyV3Dv9JTxvcghSN+51kMIO4JaXJ/aS6x1Z4bP4Bso', 'Петров Игорь', '+79990000006', '2001-01-15', 'en',
    '{"new_event": true, "order": true, "review": true, "system": true}', FALSE, NULL, FALSE, TRUE, pg_temp.sd('2026-10-05 14:00+03'), pg_temp.sd('2026-09-10 15:00+03'));

INSERT INTO user_session (id, user_id, refresh_token_hash, device_info, ip_address, created_at, last_seen_at, expires_at, revoked_at, revoked_reason) VALUES
(1, 1, encode(digest('demo-refresh-1', 'sha256'), 'hex'), 'Afisha11 Desktop · Windows 11', '192.168.1.10', pg_temp.sd('2026-10-21 20:15+03'), pg_temp.sd('2026-10-21 21:10+03'), pg_temp.sd('2026-11-20 20:15+03'), NULL, NULL),
(2, 1, encode(digest('demo-refresh-2', 'sha256'), 'hex'), 'Afisha11 Desktop · Ubuntu 24.04', '192.168.1.11', pg_temp.sd('2026-10-15 10:00+03'), pg_temp.sd('2026-10-15 12:00+03'), pg_temp.sd('2026-11-14 10:00+03'), pg_temp.sd('2026-10-15 12:30+03'), 'logout'),
(3, 3, encode(digest('demo-refresh-3', 'sha256'), 'hex'), 'Afisha11 Desktop · Windows 10', '192.168.1.20', pg_temp.sd('2026-10-21 12:05+03'), pg_temp.sd('2026-10-21 16:00+03'), pg_temp.sd('2026-11-20 12:05+03'), NULL, NULL),
(4, 5, encode(digest('demo-refresh-4', 'sha256'), 'hex'), 'Afisha11 Desktop · Windows 11', '192.168.1.30', pg_temp.sd('2026-10-22 08:00+03'), pg_temp.sd('2026-10-22 08:10+03'), pg_temp.sd('2026-10-23 08:00+03'), NULL, NULL),
(5, 6, encode(digest('demo-refresh-5', 'sha256'), 'hex'), 'Afisha11 Desktop · Windows 10', '192.168.1.40', pg_temp.sd('2026-10-05 14:00+03'), pg_temp.sd('2026-10-05 14:20+03'), pg_temp.sd('2026-11-04 14:00+03'), pg_temp.sd('2026-10-06 09:00+03'), 'admin');

-- ---------------------------------------------------------------- venue
INSERT INTO venue (id, city_id, api_source_id, external_id, name, address, latitude, longitude, capacity, phone, website_url, description, is_ready, geocoded_at) VALUES
(1, 1, 1, 'kg-v-101', 'Крокус Сити Холл', 'Красногорск, Международная ул., 20', 55.826800, 37.387300, 6200, '+74957279999', 'https://crocus-hall.ru', 'Крупнейшая концертная площадка Подмосковья', TRUE, pg_temp.sd('2026-10-20 12:30+03')),
(2, 1, 1, 'kg-v-102', 'ВТБ Арена', 'Москва, Ленинградский пр-т, 36', 55.791600, 37.559400, 12500, NULL, 'https://vtbarena.ru', 'Многофункциональная арена для спорта и концертов', TRUE, pg_temp.sd('2026-10-20 12:31+03')),
(3, 1, NULL, NULL, 'Театр на Таганке', 'Москва, ул. Земляной Вал, 76/21', 55.742100, 37.652800, 500, '+74959122217', 'https://taganka.theater', 'Драматический театр', TRUE, pg_temp.sd('2026-10-20 12:32+03')),
(4, 1, NULL, NULL, 'Московская консерватория, Большой зал', 'Москва, Большая Никитская ул., 13', 55.756500, 37.603500, 1500, '+74956295088', 'https://mosconsv.ru', 'Концертный зал с органом', TRUE, NULL),
(5, 1, NULL, NULL, 'Лекторий «Знание»', 'Москва, Никитский бул., 7', 55.752300, 37.598500, 300, NULL, NULL, 'Площадка для лекций, стендапа и кинопоказов', TRUE, NULL),
(6, 2, NULL, NULL, 'БКЗ «Октябрьский»', 'Санкт-Петербург, Лиговский пр-т, 6', 59.929600, 30.360100, 3800, '+78127187400', 'https://bkz-oktyabrsky.ru', 'Большой концертный зал', TRUE, NULL),
(7, 2, 1, 'kg-v-107', 'Ледовый дворец', 'Санкт-Петербург, пр. Пятилеток, 1', 59.903600, 30.468700, 12300, NULL, NULL, 'Ледовая арена, домашняя площадка СКА', TRUE, NULL),
(8, 3, 1, 'kg-v-108', 'Татнефть Арена', 'Казань, ул. Побежимова, 1а', 55.829100, 49.151500, 9000, NULL, NULL, 'Многофункциональная арена', TRUE, NULL),
(9, 1, NULL, NULL, 'Центральный выставочный зал «Манеж»', 'Москва, Манежная пл., 1', NULL, NULL, 2000, NULL, NULL, 'Закрыт на подготовку экспозиции; адрес ещё не геокодирован', FALSE, NULL);

-- ---------------------------------------------------------------- event
INSERT INTO event (id, organizer_id, venue_id, category_id, api_source_id, external_id, source_url, title, description,
                   start_at, end_at, age_limit, image_url, status, views_count, published_at, created_at) VALUES
(1, 3, 1, 1, NULL, NULL, NULL, 'Осенний концерт', 'Большой концерт отечественных рок-исполнителей', pg_temp.sd('2026-11-14 19:00+03'), pg_temp.sd('2026-11-14 22:00+03'), 6, 'https://example.com/img/autumn.jpg', 'published', 420, pg_temp.sd('2026-09-20 10:00+03'), pg_temp.sd('2026-09-15 12:00+03')),
(2, 3, 3, 2, NULL, NULL, NULL, 'Гамлет', 'Театральная постановка по трагедии Шекспира', pg_temp.sd('2026-11-07 19:00+03'), pg_temp.sd('2026-11-07 22:00+03'), 12, 'https://example.com/img/hamlet.jpg', 'published', 310, pg_temp.sd('2026-09-18 10:00+03'), pg_temp.sd('2026-09-15 12:10+03')),
(3, 3, 2, 6, NULL, NULL, NULL, 'Финал кубка', 'Финальный матч сезона', pg_temp.sd('2026-11-22 16:00+03'), pg_temp.sd('2026-11-22 19:00+03'), 6, 'https://example.com/img/final.jpg', 'published', 900, pg_temp.sd('2026-09-25 10:00+03'), pg_temp.sd('2026-09-16 09:00+03')),
(4, 3, 5, 5, NULL, NULL, NULL, 'Открытая лекция о базах данных', 'Практическое применение реляционных СУБД', pg_temp.sd('2026-10-05 18:00+03'), pg_temp.sd('2026-10-05 20:00+03'), 12, NULL, 'finished', 150, pg_temp.sd('2026-09-10 10:00+03'), pg_temp.sd('2026-09-05 11:00+03')),
(5, 3, 4, 1, NULL, NULL, NULL, 'Ночной джаз', 'Камерный концерт джазового ансамбля', pg_temp.sd('2026-11-28 20:00+03'), pg_temp.sd('2026-11-28 23:00+03'), 18, NULL, 'cancelled', 80, pg_temp.sd('2026-09-22 10:00+03'), pg_temp.sd('2026-09-20 10:00+03')),
(6, 3, 5, 4, NULL, NULL, NULL, 'Стендап-вечер: новые голоса', 'Выступления начинающих комиков', pg_temp.sd('2026-10-12 20:00+03'), pg_temp.sd('2026-10-12 22:30+03'), 18, NULL, 'finished', 210, pg_temp.sd('2026-09-12 10:00+03'), pg_temp.sd('2026-09-08 10:00+03')),
(7, 3, 6, 2, NULL, NULL, NULL, 'Мюзикл «Чикаго»', 'Бродвейский мюзикл на русском языке', pg_temp.sd('2026-12-05 19:00+03'), pg_temp.sd('2026-12-05 22:00+03'), 12, 'https://example.com/img/chicago.jpg', 'published', 530, pg_temp.sd('2026-10-01 10:00+03'), pg_temp.sd('2026-09-25 14:00+03')),
(8, 3, 7, 6, NULL, NULL, NULL, 'Хоккей: СКА — Динамо', 'Матч регулярного чемпионата КХЛ', pg_temp.sd('2026-11-18 19:30+03'), pg_temp.sd('2026-11-18 22:00+03'), 6, NULL, 'published', 640, pg_temp.sd('2026-10-02 10:00+03'), pg_temp.sd('2026-09-26 09:00+03')),
(9, 3, 9, 3, NULL, NULL, NULL, 'Выставка «Современное искусство России»', 'Экспозиция работ молодых художников', pg_temp.sd('2026-12-01 10:00+03'), pg_temp.sd('2026-12-01 20:00+03'), 0, NULL, 'draft', 0, NULL, pg_temp.sd('2026-10-10 15:00+03')),
(10, 3, 5, 5, NULL, NULL, NULL, 'Конференция «Данные 2026»', 'Доклады об инженерии данных и аналитике', pg_temp.sd('2026-11-26 10:00+03'), pg_temp.sd('2026-11-26 18:00+03'), 12, NULL, 'published', 95, pg_temp.sd('2026-10-12 10:00+03'), pg_temp.sd('2026-10-08 12:00+03')),
(11, NULL, 8, 8, 1, 'kg-2001', 'https://kudago.com/kzn/event/zima-v-kazani-rock/', 'Рок-фестиваль «Зима в Казани»', 'Зимний рок-фестиваль на крупной арене', pg_temp.sd('2026-12-12 15:00+03'), pg_temp.sd('2026-12-12 23:00+03'), 12, 'https://example.com/img/rockfest.jpg', 'published', 260, pg_temp.sd('2026-10-15 10:00+03'), pg_temp.sd('2026-10-15 09:00+03')),
(12, NULL, 5, 7, 1, 'kg-2002', 'https://kudago.com/msk/event/retrospektiva-avtorskogo-kino/', 'Авторское кино: ретроспектива', 'Показ классики авторского кино', pg_temp.sd('2026-11-10 19:00+03'), pg_temp.sd('2026-11-10 22:00+03'), 16, NULL, 'published', 120, pg_temp.sd('2026-10-15 10:05+03'), pg_temp.sd('2026-10-15 09:05+03')),
(13, 3, 4, 1, NULL, NULL, NULL, 'Осенний джаз-фестиваль', 'Вечер джазовой музыки в Большом зале консерватории', pg_temp.sd('2026-10-09 19:00+03'), pg_temp.sd('2026-10-09 22:00+03'), 6, NULL, 'finished', 340, pg_temp.sd('2026-09-14 10:00+03'), pg_temp.sd('2026-09-10 12:00+03'));

INSERT INTO event_interest (id, event_id, interest_id) VALUES
(1, 1, 1), (2, 2, 5), (3, 3, 13), (4, 4, 10), (5, 5, 2), (6, 6, 9), (7, 7, 6), (8, 8, 14),
(9, 9, 8), (10, 10, 10), (11, 10, 12), (12, 11, 1), (13, 11, 16), (14, 12, 15), (15, 13, 2), (16, 13, 3);

INSERT INTO user_interest (id, user_id, interest_id, weight, created_at) VALUES
(1, 1, 1, 5, pg_temp.sd('2026-09-01 10:05+03')), (2, 1, 10, 4, pg_temp.sd('2026-09-01 10:06+03')), (3, 1, 13, 3, pg_temp.sd('2026-09-01 10:07+03')),
(4, 2, 6, 5, pg_temp.sd('2026-09-02 11:05+03')), (5, 2, 5, 4, pg_temp.sd('2026-09-02 11:06+03')), (6, 2, 2, 3, pg_temp.sd('2026-09-02 11:07+03')),
(7, 3, 5, 3, pg_temp.sd('2026-09-02 12:05+03')), (8, 4, 9, 4, pg_temp.sd('2026-09-03 09:05+03')), (9, 6, 9, 2, pg_temp.sd('2026-09-10 15:05+03'));

-- ---------------------------------------------------------------- ticket_type (остаток пересчитывается в конце)
INSERT INTO ticket_type (id, event_id, name, description, price, quantity_total, quantity_available, max_per_order) VALUES
(1, 1, 'VIP', 'Первые ряды партера, велком-дринк', 8500.00, 100, 100, 4),
(2, 1, 'Стандарт', 'Места в амфитеатре', 3500.00, 1000, 1000, 6),
(3, 2, 'Партер', NULL, 4200.00, 300, 300, 6),
(4, 2, 'Балкон', NULL, 2500.00, 200, 200, 6),
(5, 3, 'Трибуна', NULL, 2500.00, 5000, 5000, 10),
(6, 3, 'Сектор А', 'Ближайший к игрокам', 4000.00, 2000, 2000, 6),
(7, 4, 'Базовый', NULL, 900.00, 250, 250, 2),
(8, 5, 'Стандарт', NULL, 3000.00, 500, 500, 6),
(9, 6, 'Входной', NULL, 1500.00, 300, 300, 6),
(10, 7, 'Партер', NULL, 6000.00, 800, 800, 6),
(11, 7, 'Амфитеатр', NULL, 3500.00, 1500, 1500, 6),
(12, 7, 'VIP-ложа', 'Ложа на 4 персоны', 12000.00, 50, 50, 2),
(13, 8, 'Трибуна', NULL, 1800.00, 6000, 6000, 10),
(14, 8, 'VIP', NULL, 7000.00, 200, 200, 4),
(15, 9, 'Единый', NULL, 600.00, 1000, 1000, 10),
(16, 10, 'Участник', 'Очное участие с обедом', 2900.00, 400, 400, 3),
(17, 10, 'Онлайн-доступ', 'Трансляция докладов', 0.00, 1000, 1000, 1),
(18, 11, 'Фан-зона', NULL, 2000.00, 4000, 4000, 6),
(19, 11, 'VIP', NULL, 6500.00, 300, 300, 4),
(20, 12, 'Билет', NULL, 500.00, 150, 150, 4),
(21, 13, 'Стандарт', NULL, 2200.00, 600, 600, 4);

-- ---------------------------------------------------------------- order_header / order_item / ticket
INSERT INTO order_header (id, order_number, user_id, status, total_amount, payment_method, expires_at, created_at, paid_at, cancelled_at, completed_at, cancel_reason) VALUES
(1, 'A11-100001', 1, 'paid', 17000.00, 'card', NULL, pg_temp.sd('2026-10-10 12:00+03'), pg_temp.sd('2026-10-10 12:03+03'), NULL, NULL, NULL),
(2, 'A11-100002', 1, 'paid', 2500.00, 'sbp', NULL, pg_temp.sd('2026-10-11 09:00+03'), pg_temp.sd('2026-10-11 09:02+03'), NULL, NULL, NULL),
(3, 'A11-100003', 2, 'paid', 15500.00, 'card', NULL, pg_temp.sd('2026-10-12 18:00+03'), pg_temp.sd('2026-10-12 18:04+03'), NULL, NULL, NULL),
(4, 'A11-100004', 1, 'completed', 900.00, 'card', NULL, pg_temp.sd('2026-09-20 10:00+03'), pg_temp.sd('2026-09-20 10:02+03'), NULL, pg_temp.sd('2026-10-05 21:00+03'), NULL),
(5, 'A11-100005', 2, 'completed', 3000.00, 'sbp', NULL, pg_temp.sd('2026-09-25 11:00+03'), pg_temp.sd('2026-09-25 11:03+03'), NULL, pg_temp.sd('2026-10-12 23:00+03'), NULL),
(6, 'A11-100006', 1, 'completed', 4400.00, 'card', NULL, pg_temp.sd('2026-09-28 14:00+03'), pg_temp.sd('2026-09-28 14:05+03'), NULL, pg_temp.sd('2026-10-09 23:00+03'), NULL),
(7, 'A11-100007', 2, 'new', 3500.00, NULL, now() + interval '15 minutes', now(), NULL, NULL, NULL, NULL),
(8, 'A11-100008', 6, 'cancelled', 5000.00, NULL, NULL, pg_temp.sd('2026-10-03 16:00+03'), NULL, pg_temp.sd('2026-10-03 16:20+03'), NULL, 'reservation_expired'),
(9, 'A11-100009', 2, 'refunded', 3000.00, 'card', NULL, pg_temp.sd('2026-09-23 09:00+03'), pg_temp.sd('2026-09-23 09:05+03'), pg_temp.sd('2026-10-01 10:00+03'), NULL, 'event_cancelled'),
(10, 'A11-100010', 1, 'paid', 7500.00, 'card', NULL, pg_temp.sd('2026-10-15 19:00+03'), pg_temp.sd('2026-10-15 19:03+03'), NULL, NULL, NULL),
(11, 'A11-100011', 2, 'completed', 900.00, 'card', NULL, pg_temp.sd('2026-09-21 12:00+03'), pg_temp.sd('2026-09-21 12:02+03'), NULL, pg_temp.sd('2026-10-05 21:00+03'), NULL),
(12, 'A11-100012', 2, 'completed', 2200.00, 'sbp', NULL, pg_temp.sd('2026-09-29 13:00+03'), pg_temp.sd('2026-09-29 13:02+03'), NULL, pg_temp.sd('2026-10-09 23:00+03'), NULL),
(13, 'A11-100013', 1, 'completed', 1500.00, 'card', NULL, pg_temp.sd('2026-09-30 13:00+03'), pg_temp.sd('2026-09-30 13:02+03'), NULL, pg_temp.sd('2026-10-12 23:00+03'), NULL);

INSERT INTO order_item (id, order_id, ticket_type_id, quantity, unit_price) VALUES
(1, 1, 1, 2, 8500.00), (2, 2, 4, 1, 2500.00), (3, 3, 10, 2, 6000.00), (4, 3, 11, 1, 3500.00),
(5, 4, 7, 1, 900.00), (6, 5, 9, 2, 1500.00), (7, 6, 21, 2, 2200.00), (8, 7, 2, 1, 3500.00),
(9, 8, 5, 2, 2500.00), (10, 9, 8, 1, 3000.00), (11, 10, 5, 3, 2500.00), (12, 11, 7, 1, 900.00),
(13, 12, 21, 1, 2200.00), (14, 13, 9, 1, 1500.00);

-- билеты: по одному на каждую единицу оплаченных позиций; на завершённые мероприятия — использованные
INSERT INTO ticket (order_item_id, ticket_code, holder_name, seat_label, status, issued_at, used_at)
SELECT oi.id, upper(substr(md5('A11-' || oi.id || '-' || g), 1, 16)), u.full_name,
       CASE WHEN tt.event_id IN (2, 7) THEN 'Р' || (3 + oi.id) || '-М' || g END,
       CASE WHEN o.status = 'completed' THEN 'used' WHEN o.status = 'refunded' THEN 'cancelled' ELSE 'valid' END::ticket_status,
       o.paid_at,
       CASE WHEN o.status = 'completed' THEN e.start_at END
  FROM order_item oi
  JOIN order_header o ON o.id = oi.order_id
  JOIN user_account u ON u.id = o.user_id
  JOIN ticket_type tt ON tt.id = oi.ticket_type_id
  JOIN event e ON e.id = tt.event_id
  CROSS JOIN LATERAL generate_series(1, oi.quantity) AS g
 WHERE o.status IN ('paid', 'completed', 'refunded')
 ORDER BY oi.id, g;

INSERT INTO favorite (id, user_id, event_id, created_at) VALUES
(1, 1, 1, pg_temp.sd('2026-09-20 11:00+03')), (2, 1, 2, pg_temp.sd('2026-09-20 11:10+03')), (3, 1, 8, pg_temp.sd('2026-10-03 12:00+03')),
(4, 2, 7, pg_temp.sd('2026-10-02 12:00+03')), (5, 2, 2, pg_temp.sd('2026-09-19 14:00+03')), (6, 6, 3, pg_temp.sd('2026-09-26 15:00+03')),
(7, 3, 1, pg_temp.sd('2026-09-21 10:00+03'));

-- ---------------------------------------------------------------- subscription / notification / review / recommendation
INSERT INTO subscription (id, user_id, category_id, interest_id, venue_id, organizer_id, is_active, notify_in_app, created_at) VALUES
(1, 1, 1, NULL, NULL, NULL, TRUE, TRUE, pg_temp.sd('2026-09-02 10:00+03')),
(2, 1, NULL, 10, NULL, NULL, TRUE, TRUE, pg_temp.sd('2026-09-02 10:01+03')),
(3, 1, NULL, NULL, NULL, 3, TRUE, TRUE, pg_temp.sd('2026-09-02 10:02+03')),
(4, 2, 2, NULL, NULL, NULL, TRUE, TRUE, pg_temp.sd('2026-09-03 11:00+03')),
(5, 2, NULL, NULL, 6, NULL, TRUE, TRUE, pg_temp.sd('2026-09-03 11:01+03')),
(6, 2, NULL, 6, NULL, NULL, FALSE, TRUE, pg_temp.sd('2026-09-03 11:02+03'));

INSERT INTO notification (id, user_id, notification_type, title, body, event_id, order_id, is_read, created_at, read_at) VALUES
(1, 1, 'new_event', 'Новое мероприятие: Конференция «Данные 2026»', 'Вы подписаны на: IT и данные. Начало: 26.11.2026 10:00', 10, NULL, FALSE, pg_temp.sd('2026-10-12 10:00+03'), NULL),
(2, 1, 'order_paid', 'Заказ A11-100001 оплачен', 'Выпущено билетов: 2', 1, 1, TRUE, pg_temp.sd('2026-10-10 12:03+03'), pg_temp.sd('2026-10-10 12:10+03')),
(3, 2, 'order_paid', 'Заказ A11-100003 оплачен', 'Выпущено билетов: 3', 7, 3, TRUE, pg_temp.sd('2026-10-12 18:04+03'), pg_temp.sd('2026-10-12 18:30+03')),
(4, 2, 'event_cancelled', 'Мероприятие отменено: Ночной джаз', 'Заказ A11-100009 возвращён, деньги будут возвращены на способ оплаты', 5, 9, TRUE, pg_temp.sd('2026-10-01 10:00+03'), pg_temp.sd('2026-10-01 10:30+03')),
(5, 1, 'review_moderated', 'Ваш отзыв опубликован', 'Спасибо за оценку!', 4, NULL, TRUE, pg_temp.sd('2026-10-06 10:00+03'), pg_temp.sd('2026-10-06 11:00+03')),
(6, 2, 'review_moderated', 'Ваш отзыв отклонён', 'Отзыв содержит оскорбления', 13, NULL, FALSE, pg_temp.sd('2026-10-11 10:00+03'), NULL),
(7, 5, 'system', 'Синхронизация с KudaGo завершена', 'Загружено мероприятий: 2', NULL, NULL, FALSE, pg_temp.sd('2026-10-21 09:01+03'), NULL);

INSERT INTO review (id, user_id, event_id, rating, content, status, moderated_by, moderated_at, reject_reason, created_at, updated_at) VALUES
(1, 1, 4, 5, 'Отличная лекция: много практики по индексам и транзакциям, лектор отвечал на все вопросы.', 'approved', 4, pg_temp.sd('2026-10-06 10:00+03'), NULL, pg_temp.sd('2026-10-05 22:00+03'), pg_temp.sd('2026-10-06 10:00+03')),
(2, 2, 6, 4, 'Хороший вечер, несколько выступлений были очень сильными, зал небольшой и уютный.', 'approved', 4, pg_temp.sd('2026-10-13 10:00+03'), NULL, pg_temp.sd('2026-10-12 23:30+03'), pg_temp.sd('2026-10-13 10:00+03')),
(3, 1, 13, 5, 'Прекрасный звук в Большом зале, программа составлена с большим вкусом.', 'approved', 4, pg_temp.sd('2026-10-10 10:00+03'), NULL, pg_temp.sd('2026-10-09 23:30+03'), pg_temp.sd('2026-10-10 10:00+03')),
(4, 2, 4, 3, 'Интересная тема, но хотелось больше примеров и меньше теории в первой части лекции.', 'pending', NULL, NULL, NULL, pg_temp.sd('2026-10-21 19:00+03'), pg_temp.sd('2026-10-21 19:00+03')),
(5, 2, 13, 1, 'Ужасная организация, текст отзыва содержит грубые выражения в адрес артистов.', 'rejected', 4, pg_temp.sd('2026-10-11 10:00+03'), 'Отзыв содержит оскорбления', pg_temp.sd('2026-10-10 22:00+03'), pg_temp.sd('2026-10-11 10:00+03')),
(6, 1, 6, 2, 'Выступления неровные, звук в зале был плохо настроен, ждал большего от вечера.', 'pending', NULL, NULL, NULL, pg_temp.sd('2026-10-21 20:00+03'), pg_temp.sd('2026-10-21 20:00+03'));

INSERT INTO recommendation (id, user_id, event_id, score, reason, generated_at, expires_at, is_dismissed) VALUES
(1, 1, 10, 22.600, '{"interests": ["IT и данные"], "subscription": true, "category_affinity": 1, "rating": null, "same_city": true}', now(), now() + interval '1 hour', FALSE),
(2, 1, 11, 16.800, '{"interests": ["Рок"], "subscription": false, "category_affinity": 0, "rating": null, "same_city": false}', now(), now() + interval '1 hour', FALSE),
(3, 1, 8, 6.700, '{"interests": [], "subscription": false, "category_affinity": 1, "rating": null, "same_city": false}', now(), now() + interval '1 hour', FALSE),
(4, 2, 7, 17.300, '{"interests": ["Мюзикл"], "subscription": true, "category_affinity": 2, "rating": null, "same_city": true}', now(), now() + interval '1 hour', FALSE),
(5, 2, 2, 9.100, '{"interests": ["Драма"], "subscription": true, "category_affinity": 2, "rating": null, "same_city": false}', now(), now() + interval '1 hour', TRUE);

-- ---------------------------------------------------------------- кеш API, журнал запросов, синхронизация
INSERT INTO api_cache (id, api_source_id, cache_key, request_url, request_params, response_body, http_status, status, error_message, hit_count, fetched_at, expires_at, last_hit_at) VALUES
(1, 1, encode(digest('GET kudago /events/?location=msk&page=1', 'sha256'), 'hex'), 'https://kudago.com/public-api/v1.4/events/', '{"location": "msk", "page": 1, "page_size": 20}',
    '{"count": 2, "results": [{"id": 2001, "title": "Рок-фестиваль «Зима в Казани»"}, {"id": 2002, "title": "Авторское кино: ретроспектива"}]}', 200, 'ok', NULL, 14, now() - interval '20 minutes', now() + interval '40 minutes', now() - interval '2 minutes'),
(2, 1, encode(digest('GET kudago /event-categories/', 'sha256'), 'hex'), 'https://kudago.com/public-api/v1.4/event-categories/', '{"lang": "ru"}',
    '[{"id": 1, "slug": "concert", "name": "Концерты"}, {"id": 2, "slug": "theater", "name": "Театр"}]', 200, 'ok', NULL, 120, now() - interval '30 minutes', now() + interval '30 minutes', now() - interval '5 minutes'),
(3, 2, encode(digest('GET nominatim /search?q=Крокус Сити Холл', 'sha256'), 'hex'), 'https://nominatim.openstreetmap.org/search', '{"q": "Крокус Сити Холл", "format": "jsonv2"}',
    '[{"lat": "55.8268", "lon": "37.3873", "display_name": "Крокус Сити Холл, Красногорск"}]', 200, 'ok', NULL, 3, pg_temp.sd('2026-10-20 12:30+03'), pg_temp.sd('2026-11-19 12:30+03'), pg_temp.sd('2026-10-21 10:00+03')),
(4, 3, encode(digest('GET open_meteo /forecast?msk', 'sha256'), 'hex'), 'https://api.open-meteo.com/v1/forecast', '{"latitude": 55.7558, "longitude": 37.6173, "daily": "temperature_2m_max"}',
    '{"daily": {"time": ["2026-10-21"], "temperature_2m_max": [9.4]}}', 200, 'ok', NULL, 5, pg_temp.sd('2026-10-21 18:00+03'), pg_temp.sd('2026-10-21 21:00+03'), pg_temp.sd('2026-10-21 20:00+03')),
(5, 1, encode(digest('GET kudago /events/?location=kzn', 'sha256'), 'hex'), 'https://kudago.com/public-api/v1.4/events/', '{"location": "kzn"}',
    '{"count": 1, "results": [{"id": 2001, "title": "Рок-фестиваль «Зима в Казани»"}]}', 503, 'error', 'HTTP 503: сервис временно недоступен', 2, pg_temp.sd('2026-10-21 09:00+03'), now() + interval '1 hour', pg_temp.sd('2026-10-21 12:00+03'));

INSERT INTO api_request_log (id, api_source_id, user_id, request_url, http_method, http_status, duration_ms, from_cache, attempt, error_message, created_at) VALUES
(1, 1, 5, 'https://kudago.com/public-api/v1.4/events/?location=msk&page=1', 'GET', 200, 412, FALSE, 1, NULL, pg_temp.sd('2026-10-21 09:00:02+03')),
(2, 1, NULL, 'https://kudago.com/public-api/v1.4/events/?location=msk&page=1', 'GET', 200, 3, TRUE, 1, NULL, pg_temp.sd('2026-10-21 09:20:00+03')),
(3, 2, 5, 'https://nominatim.openstreetmap.org/search?q=Крокус', 'GET', 200, 780, FALSE, 1, NULL, pg_temp.sd('2026-10-20 12:30:00+03')),
(4, 1, NULL, 'https://kudago.com/public-api/v1.4/events/?location=kzn', 'GET', 503, 1210, FALSE, 1, 'HTTP 503', pg_temp.sd('2026-10-21 09:00:05+03')),
(5, 1, NULL, 'https://kudago.com/public-api/v1.4/events/?location=kzn', 'GET', NULL, 10000, FALSE, 2, 'Таймаут запроса (10 с)', pg_temp.sd('2026-10-21 09:00:20+03')),
(6, 3, NULL, 'https://api.open-meteo.com/v1/forecast?latitude=55.7558', 'GET', 200, 230, FALSE, 1, NULL, pg_temp.sd('2026-10-21 18:00:00+03'));

INSERT INTO sync_operation (id, user_id, client_uuid, device_id, entity_type, entity_id, operation, payload, client_updated_at, status, conflict_resolution, error_message, received_at, processed_at) VALUES
(1, 1, '11111111-1111-4111-8111-111111111111', 'pc-artur', 'favorite', 3, 'insert', '{"event_id": 8}', pg_temp.sd('2026-10-03 12:00+03'), 'applied', NULL, NULL, pg_temp.sd('2026-10-03 12:05+03'), pg_temp.sd('2026-10-03 12:05+03')),
(2, 1, '22222222-2222-4222-8222-222222222222', 'pc-artur', 'review', 6, 'update', '{"rating": 3, "content": "Выступления неровные, но атмосфера в зале была хорошая."}', pg_temp.sd('2026-10-21 20:30+03'), 'conflict', NULL, 'Отзыв изменён на сервере позже, чем на клиенте', pg_temp.sd('2026-10-21 21:00+03'), NULL),
(3, 2, '33333333-3333-4333-8333-333333333333', 'laptop-sofia', 'subscription', NULL, 'insert', '{"venue_id": 3}', pg_temp.sd('2026-10-21 19:10+03'), 'pending', NULL, NULL, pg_temp.sd('2026-10-21 19:12+03'), NULL),
(4, 3, '44444444-4444-4444-8444-444444444444', 'pc-elena', 'event', 9, 'update', '{"title": "Выставка «Современное искусство России»", "age_limit": 6}', pg_temp.sd('2026-10-21 12:10+03'), 'failed', NULL, 'Недопустимое значение age_limit: 6 для выставки без ограничений не требуется', pg_temp.sd('2026-10-21 12:15+03'), pg_temp.sd('2026-10-21 12:15+03')),
(5, 1, '55555555-5555-4555-8555-555555555555', 'pc-artur', 'favorite', 2, 'delete', '{"event_id": 2}', pg_temp.sd('2026-10-14 10:00+03'), 'discarded', 'server_wins', 'Операция отменена пользователем при разрешении конфликта', pg_temp.sd('2026-10-14 10:05+03'), pg_temp.sd('2026-10-14 11:00+03'));

-- ---------------------------------------------------------------- шаблоны, задачи импорта, фильтры
INSERT INTO data_template (id, owner_id, name, template_type, entity_type, file_format, column_mapping, delimiter, encoding, schedule_cron, is_active) VALUES
(1, 3, 'Импорт мероприятий (CSV)', 'import', 'event', 'csv', '{"Название": "title", "Описание": "description", "Начало": "start_at", "Окончание": "end_at", "Площадка": "venue_id", "Категория": "category_id", "Возраст": "age_limit"}', ';', 'utf-8', NULL, TRUE),
(2, 3, 'Импорт площадок (Excel)', 'import', 'venue', 'xlsx', '{"Название": "name", "Адрес": "address", "Город": "city_id", "Вместимость": "capacity"}', ',', 'utf-8', NULL, TRUE),
(3, NULL, 'Экспорт мероприятий (CSV для Excel)', 'export', 'event', 'csv', '{"id": "id", "title": "Название", "start_at": "Начало", "status": "Статус"}', ';', 'cp1251', NULL, TRUE),
(4, 5, 'Еженедельный экспорт заказов', 'export', 'order', 'xlsx', '{"order_number": "Номер", "status": "Статус", "total_amount": "Сумма"}', ';', 'utf-8', '0 6 * * 1', TRUE);

INSERT INTO import_job (id, user_id, template_id, job_type, entity_type, file_name, file_format, status, progress_percent, rows_total, rows_ok, rows_failed, error_report, options, created_at, started_at, finished_at) VALUES
(1, 3, 1, 'import', 'event', 'events_october.csv', 'csv', 'done', 100, 50, 48, 2, '[{"row": 7, "field": "end_at", "message": "Окончание раньше начала"}, {"row": 31, "field": "venue_id", "message": "Площадка не найдена"}]', '{"mode": "create", "batch_size": 500}', pg_temp.sd('2026-10-08 12:00+03'), pg_temp.sd('2026-10-08 12:00:02+03'), pg_temp.sd('2026-10-08 12:00:09+03')),
(2, 3, 2, 'import', 'venue', 'venues.xlsx', 'xlsx', 'failed', 0, 0, 0, 0, '[{"row": 1, "field": "*", "message": "Не найдены обязательные колонки: Название, Адрес"}]', '{"mode": "create"}', pg_temp.sd('2026-10-09 10:00+03'), pg_temp.sd('2026-10-09 10:00:01+03'), pg_temp.sd('2026-10-09 10:00:02+03')),
(3, 3, 1, 'import', 'event', 'events_all.csv', 'csv', 'rolled_back', 60, 200, 120, 80, '[{"row": 121, "field": "start_at", "message": "Неверный формат даты"}]', '{"mode": "create", "stop_on_error_percent": 30}', pg_temp.sd('2026-10-10 11:00+03'), pg_temp.sd('2026-10-10 11:00:01+03'), pg_temp.sd('2026-10-10 11:00:20+03')),
(4, 5, 4, 'export', 'order', 'orders_week_42.xlsx', 'xlsx', 'done', 100, 13, 13, 0, NULL, '{"filters": {"period": "week"}}', pg_temp.sd('2026-10-19 06:00+03'), pg_temp.sd('2026-10-19 06:00:01+03'), pg_temp.sd('2026-10-19 06:00:03+03')),
(5, 3, 3, 'export', 'event', 'events_export.csv', 'csv', 'running', 40, 13, 5, 0, NULL, '{"columns": ["id", "title", "start_at", "status"]}', pg_temp.sd('2026-10-22 08:10+03'), pg_temp.sd('2026-10-22 08:10:01+03'), NULL);

INSERT INTO saved_filter (id, user_id, name, screen, filter_params, is_default, created_at) VALUES
(1, 1, 'Концерты в Москве до 5000 ₽', 'events', '{"category_id": 1, "city_id": 1, "price_max": 5000}', TRUE, pg_temp.sd('2026-10-01 10:00+03')),
(2, 2, 'Театр в Санкт-Петербурге', 'events', '{"category_id": 2, "city_id": 2}', FALSE, pg_temp.sd('2026-10-02 10:00+03')),
(3, 3, 'Мои черновики', 'org_events', '{"status": "draft"}', FALSE, pg_temp.sd('2026-10-03 10:00+03')),
(4, 5, 'События безопасности', 'audit', '{"severity": "security"}', FALSE, pg_temp.sd('2026-10-04 10:00+03'));

-- ---------------------------------------------------------------- аудит
INSERT INTO audit_log (id, user_id, action, entity_type, entity_id, severity, old_values, new_values, ip_address, created_at) VALUES
(1, 5, 'login', 'user_account', 5, 'info', NULL, NULL, '192.168.1.30', pg_temp.sd('2026-10-22 08:00+03')),
(2, NULL, 'login_failed', 'user_account', NULL, 'warning', NULL, '{"login": "root", "reason": "unknown_user"}', '203.0.113.7', pg_temp.sd('2026-10-21 03:14+03')),
(3, 3, 'status_change', 'event', 10, 'info', '{"status": "draft"}', '{"status": "published"}', '192.168.1.20', pg_temp.sd('2026-10-12 10:00+03')),
(4, 5, 'update', 'api_source', 1, 'info', '{"cache_ttl_sec": 1800}', '{"cache_ttl_sec": 3600}', '192.168.1.30', pg_temp.sd('2026-10-15 15:00+03')),
(5, 3, 'import', 'event', NULL, 'info', NULL, '{"job_id": 1, "rows_ok": 48, "rows_failed": 2}', '192.168.1.20', pg_temp.sd('2026-10-08 12:00+03')),
(6, 6, 'login_failed', 'user_account', 6, 'security', NULL, '{"reason": "locked", "attempt": 5}', '198.51.100.23', pg_temp.sd('2026-10-05 13:55+03')),
(7, 5, 'sync', 'api_source', 1, 'info', NULL, '{"events_loaded": 2, "status": "ok"}', '192.168.1.30', pg_temp.sd('2026-10-21 09:00+03'));

-- ---------------------------------------------------------------- пересчёт производных данных
-- остаток билетов = всего − (резерв + продано); рейтинг мероприятий по одобренным отзывам
UPDATE ticket_type tt
   SET quantity_available = tt.quantity_total - COALESCE((
        SELECT sum(oi.quantity) FROM order_item oi JOIN order_header o ON o.id = oi.order_id
         WHERE oi.ticket_type_id = tt.id AND o.status IN ('new', 'paid', 'completed')), 0);

UPDATE event e SET rating_avg = s.avg_rating, rating_count = s.cnt
  FROM (SELECT event_id, round(avg(rating)::numeric, 2) AS avg_rating, count(*)::integer AS cnt
          FROM review WHERE status = 'approved' AND deleted_at IS NULL GROUP BY event_id) s
 WHERE e.id = s.event_id;

-- синхронизация счётчиков identity с вставленными id
DO $do$ DECLARE r record; BEGIN
  FOR r IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'afisha' AND c.relkind = 'r' AND c.relname <> 'schema_migration'
              AND EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'id' AND a.attidentity <> '') LOOP
    EXECUTE format('SELECT setval(pg_get_serial_sequence(%L, ''id''), COALESCE((SELECT max(id) FROM afisha.%I), 1), TRUE)',
                   'afisha.' || r.relname, r.relname);
  END LOOP;
  PERFORM setval('afisha.order_number_seq', 100013, TRUE);
  FOR r IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'afisha' AND c.relkind = 'r' LOOP
    EXECUTE format('ALTER TABLE afisha.%I ENABLE TRIGGER USER', r.relname);
  END LOOP;
END $do$;

COMMIT;
ANALYZE;
