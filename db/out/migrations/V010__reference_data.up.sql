-- Афиша 11 · миграция V010 «reference_data» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Справочные данные, без которых приложение не работает: роли и права, допустимые переходы статусов, настройки,
-- внешние API-источники и базовые справочники (города, категории, интересы).
-- Загружается при каждой установке, в том числе без демо-данных (install.sql -v no_seed=1).
-- Скрипт идемпотентен (ON CONFLICT DO NOTHING). Журнал аудита при загрузке не засоряется: пользовательские триггеры
-- справочных таблиц на время загрузки выключены, факт применения фиксирует schema_migration.


ALTER TABLE user_role DISABLE TRIGGER USER;
ALTER TABLE city DISABLE TRIGGER USER;
ALTER TABLE category DISABLE TRIGGER USER;
ALTER TABLE interest DISABLE TRIGGER USER;
ALTER TABLE api_source DISABLE TRIGGER USER;
ALTER TABLE app_setting DISABLE TRIGGER USER;

-- ---------------------------------------------------------------- роли и права (RBAC)
INSERT INTO user_role (id, code, name, description, permissions, is_assignable) VALUES
(1, 'guest', 'Гость', 'Просмотр афиши без входа в систему',
    '{"event": ["read"], "venue": ["read"], "category": ["read"], "review": ["read"]}', FALSE),
(2, 'user', 'Пользователь', 'Покупка билетов, избранное, подписки, отзывы, рекомендации',
    '{"event": ["read"], "venue": ["read"], "order": ["create", "read", "cancel"], "review": ["create", "read", "update"], "favorite": ["create", "read", "delete"], "subscription": ["create", "read", "update", "delete"], "notification": ["read", "update"], "recommendation": ["read", "update"], "saved_filter": ["create", "read", "update", "delete"], "profile": ["read", "update"]}', TRUE),
(3, 'organizer', 'Организатор', 'Права пользователя и управление своими мероприятиями, импорт и экспорт',
    '{"event": ["read", "create", "update", "delete", "restore", "publish"], "venue": ["read", "create", "update", "delete"], "interest": ["read", "create", "update", "delete"], "ticket_type": ["read", "create", "update", "delete"], "order": ["create", "read", "cancel"], "review": ["create", "read", "update"], "favorite": ["create", "read", "delete"], "subscription": ["create", "read", "update", "delete"], "notification": ["read", "update"], "recommendation": ["read", "update"], "saved_filter": ["create", "read", "update", "delete"], "profile": ["read", "update"], "import": ["run"], "export": ["run"], "data_template": ["create", "read", "update", "delete"], "ticket": ["scan"]}', TRUE),
(4, 'moderator', 'Модератор', 'Права пользователя и модерация отзывов',
    '{"event": ["read"], "venue": ["read"], "order": ["create", "read", "cancel"], "review": ["create", "read", "update", "moderate"], "favorite": ["create", "read", "delete"], "subscription": ["create", "read", "update", "delete"], "notification": ["read", "update"], "recommendation": ["read", "update"], "saved_filter": ["create", "read", "update", "delete"], "profile": ["read", "update"]}', TRUE),
(5, 'admin', 'Администратор', 'Полный доступ: пользователи, API, кеш, аудит, настройки',
    '{"all": ["create", "read", "update", "delete", "restore"], "user": ["block", "reset_password", "terminate_sessions", "assign_role"], "api": ["configure", "test", "sync"], "cache": ["clear", "invalidate"], "audit": ["read", "export"], "import": ["run"], "export": ["run"], "review": ["moderate"], "setting": ["update"]}', TRUE)
ON CONFLICT DO NOTHING;

-- ---------------------------------------------------------------- города, категории, интересы
INSERT INTO city (id, name, slug, country_code, timezone, latitude, longitude) VALUES
(1, 'Москва', 'msk', 'RU', 'Europe/Moscow', 55.755826, 37.617300),
(2, 'Санкт-Петербург', 'spb', 'RU', 'Europe/Moscow', 59.931000, 30.360600),
(3, 'Казань', 'kzn', 'RU', 'Europe/Moscow', 55.796100, 49.108800),
(4, 'Екатеринбург', 'ekb', 'RU', 'Asia/Yekaterinburg', 56.838900, 60.605700),
(5, 'Нижний Новгород', 'nnv', 'RU', 'Europe/Moscow', 56.326900, 44.005900)
ON CONFLICT DO NOTHING;

INSERT INTO category (id, name, slug, external_slug, description, sort_order) VALUES
(1, 'Концерты', 'concerts', 'concert', 'Музыкальные выступления и концертные программы', 10),
(2, 'Театр', 'theater', 'theater', 'Спектакли, мюзиклы, балет, опера', 20),
(3, 'Выставки', 'exhibitions', 'exhibition', 'Выставки, музеи, арт-пространства', 30),
(4, 'Стендап', 'standup', NULL, 'Юмористические выступления', 40),
(5, 'Лекции и образование', 'education', 'education', 'Лекции, конференции, мастер-классы', 50),
(6, 'Спорт', 'sport', NULL, 'Спортивные соревнования и матчи', 60),
(7, 'Кино', 'cinema', 'cinema', 'Кинопоказы и ретроспективы', 70),
(8, 'Фестивали', 'festivals', 'festival', 'Фестивали и open-air', 80)
ON CONFLICT DO NOTHING;

INSERT INTO interest (id, category_id, name, slug) VALUES
(1, 1, 'Рок', 'rock'), (2, 1, 'Джаз', 'jazz'), (3, 1, 'Классика', 'classical'), (4, 1, 'Электронная музыка', 'electronic'),
(5, 2, 'Драма', 'drama'), (6, 2, 'Мюзикл', 'musical'), (7, 2, 'Балет', 'ballet'),
(8, 3, 'Современное искусство', 'contemporary-art'), (9, 4, 'Стендап', 'standup-comedy'),
(10, 5, 'IT и данные', 'it-data'), (11, 5, 'История', 'history'), (12, 5, 'Наука', 'science'),
(13, 6, 'Футбол', 'football'), (14, 6, 'Хоккей', 'hockey'),
(15, 7, 'Авторское кино', 'arthouse'), (16, 8, 'Open-air', 'open-air')
ON CONFLICT DO NOTHING;

-- ---------------------------------------------------------------- внешние API-источники (ключей нет: все три работают без авторизации)
INSERT INTO api_source (id, code, name, base_url, auth_type, api_key_encrypted, user_agent, timeout_sec, retry_count,
                        retry_delay_ms, rate_limit_per_sec, cache_ttl_sec, auto_sync_enabled, sync_interval_min,
                        last_sync_at, last_status, docs_url, is_enabled) VALUES
(1, 'kudago', 'KudaGo (афиша: события, места, категории)', 'https://kudago.com/public-api/v1.4', 'none', NULL,
    'Afisha11/1.0 (educational project)', 10, 3, 500, 5.00, 3600, TRUE, 360, NULL, 'never', 'https://docs.kudago.com/api/', TRUE),
(2, 'nominatim', 'OpenStreetMap Nominatim (геокодирование площадок)', 'https://nominatim.openstreetmap.org', 'none', NULL,
    'Afisha11/1.0 (educational project; contact: replace-with-your-email@example.com)', 15, 2, 1000, 1.00, 2592000, FALSE, 1440,
    NULL, 'never', 'https://nominatim.org/release-docs/latest/api/Search/', TRUE),
(3, 'open_meteo', 'Open-Meteo (прогноз погоды на дату мероприятия)', 'https://api.open-meteo.com/v1', 'none', NULL,
    'Afisha11/1.0 (educational project)', 10, 3, 500, 2.00, 10800, FALSE, 180, NULL, 'never', 'https://open-meteo.com/en/docs', TRUE)
ON CONFLICT DO NOTHING;

-- ---------------------------------------------------------------- настройки приложения
INSERT INTO app_setting (id, setting_key, setting_value, description) VALUES
(1, 'order_reservation_minutes', '15', 'Время резерва билетов в заказе со статусом new, минут'),
(2, 'refund_deadline_hours', '24', 'За сколько часов до начала возможен возврат оплаченных билетов'),
(3, 'recommendation_ttl_min', '60', 'Срок актуальности кеша рекомендаций, минут'),
(4, 'max_login_attempts', '5', 'Число неудачных попыток входа до блокировки'),
(5, 'login_lock_minutes', '15', 'Длительность блокировки входа, минут'),
(6, 'audit_retention_days', '365', 'Срок хранения журнала аудита, суток'),
(7, 'api_cache_keep_days', '7', 'Сколько суток хранить устаревшие записи кеша API'),
(8, 'default_page_size', '12', 'Размер страницы списков по умолчанию'),
(9, 'ui.default_locale', '"ru"', 'Язык интерфейса по умолчанию (ru / en)'),
(10, 'ui.toast_autohide_sec', '5', 'Через сколько секунд скрывать toast-уведомления'),
(11, 'max_tickets_per_order', '10', 'Наибольшее число билетов в одном заказе (все типы вместе)'),
(12, 'trash_keep_days', '30', 'Сколько суток мероприятие хранится в корзине до окончательного удаления'),
(13, 'api_cache_default_ttl_min', '60', 'Срок жизни кеша внешнего API по умолчанию для новых источников, минут'),
(14, 'notification_defaults', '{"new_event": true, "order": true, "review": true, "system": false}', 'Типы уведомлений, включённые по умолчанию у новых пользователей')
ON CONFLICT DO NOTHING;

-- ---------------------------------------------------------------- машина состояний: допустимые переходы статусов
INSERT INTO status_transition (id, entity_type, from_status, to_status, required_role, description) VALUES
(1, 'event', 'draft', 'published', 'organizer', 'Организатор публикует мероприятие; подписчики получают уведомления'),
(2, 'event', 'draft', 'cancelled', 'organizer', 'Отмена черновика'),
(3, 'event', 'published', 'draft', 'organizer', 'Снятие с публикации (запрещено при активных заказах)'),
(4, 'event', 'published', 'finished', NULL, 'Автоматически по окончании мероприятия (fn_finish_events)'),
(5, 'event', 'published', 'cancelled', 'organizer', 'Отмена: заказы возвращаются, покупатели уведомляются'),
(6, 'order', 'new', 'paid', 'user', 'Оплата в течение резерва; выпускаются билеты'),
(7, 'order', 'new', 'cancelled', 'user', 'Отмена пользователем или по истечении резерва'),
(8, 'order', 'paid', 'completed', NULL, 'Автоматически после завершения мероприятия'),
(9, 'order', 'paid', 'refunded', 'user', 'Возврат не позднее чем за refund_deadline_hours до начала'),
(10, 'ticket', 'valid', 'used', 'organizer', 'Проход по билету (сканирование кода)'),
(11, 'ticket', 'valid', 'cancelled', 'user', 'Аннулирование при возврате заказа'),
(12, 'review', 'pending', 'approved', 'moderator', 'Модератор одобряет отзыв, пересчитывается рейтинг'),
(13, 'review', 'pending', 'rejected', 'moderator', 'Модератор отклоняет отзыв с указанием причины'),
(14, 'review', 'approved', 'rejected', 'moderator', 'Снятие ранее одобренного отзыва'),
(15, 'review', 'approved', 'pending', 'user', 'Автор изменил отзыв: повторная модерация'),
(16, 'review', 'rejected', 'pending', 'user', 'Автор исправил отзыв и отправил повторно'),
(17, 'import_job', 'queued', 'running', NULL, 'Задача взята в работу'),
(18, 'import_job', 'queued', 'failed', NULL, 'Ошибка до начала (нет файла, нет прав)'),
(19, 'import_job', 'running', 'done', NULL, 'Задача завершена успешно'),
(20, 'import_job', 'running', 'failed', NULL, 'Ошибка структуры файла'),
(21, 'import_job', 'running', 'rolled_back', NULL, 'Транзакция откатана из-за превышения порога ошибок'),
(22, 'sync_operation', 'pending', 'applied', NULL, 'Изменение клиента применено'),
(23, 'sync_operation', 'pending', 'conflict', NULL, 'Данные на сервере изменены позже'),
(24, 'sync_operation', 'pending', 'failed', NULL, 'Ошибка применения'),
(25, 'sync_operation', 'conflict', 'applied', 'admin', 'Конфликт разрешён: победил клиент'),
(26, 'sync_operation', 'conflict', 'discarded', 'admin', 'Конфликт разрешён: победил сервер'),
(27, 'sync_operation', 'failed', 'pending', NULL, 'Повторная отправка'),
(28, 'sync_operation', 'failed', 'discarded', 'admin', 'Операция отброшена')
ON CONFLICT DO NOTHING;

ALTER TABLE user_role ENABLE TRIGGER USER;
ALTER TABLE city ENABLE TRIGGER USER;
ALTER TABLE category ENABLE TRIGGER USER;
ALTER TABLE interest ENABLE TRIGGER USER;
ALTER TABLE api_source ENABLE TRIGGER USER;
ALTER TABLE app_setting ENABLE TRIGGER USER;

-- Последовательности идентификаторов продолжаются после загруженных строк. Справочники вставлены с явными id, а счётчик
-- (sequence) о них не знает: без этого первая вставка без id получила бы 1 и упала бы на дубликате ключа.
-- setval(...) — вызов функции, а не запрос к таблице, поэтому у него нет FROM: имя таблицы передаётся строкой в
-- pg_get_serial_sequence('city', 'id'), а новое значение счётчика считает подзапрос (SELECT max(id) FROM city).
-- PERFORM — то же, что SELECT, но результат отбрасывается: при установке в консоли не появляются таблицы «setval».
DO $seq$
BEGIN
    PERFORM setval(pg_get_serial_sequence('user_role', 'id'), (SELECT max(id) FROM user_role), TRUE);
    PERFORM setval(pg_get_serial_sequence('city', 'id'), (SELECT max(id) FROM city), TRUE);
    PERFORM setval(pg_get_serial_sequence('category', 'id'), (SELECT max(id) FROM category), TRUE);
    PERFORM setval(pg_get_serial_sequence('interest', 'id'), (SELECT max(id) FROM interest), TRUE);
    PERFORM setval(pg_get_serial_sequence('api_source', 'id'), (SELECT max(id) FROM api_source), TRUE);
    PERFORM setval(pg_get_serial_sequence('app_setting', 'id'), (SELECT max(id) FROM app_setting), TRUE);
    PERFORM setval(pg_get_serial_sequence('status_transition', 'id'), (SELECT max(id) FROM status_transition), TRUE);
END
$seq$;
