-- Афиша 11 · миграция V010 «reference_data» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Откат справочных данных V010: удаляются строки, загруженные миграцией.
-- Откат возможен только на базе без пользовательских данных: пока на справочники ссылаются пользователи, площадки
-- и мероприятия, внешние ключи (ON DELETE RESTRICT) не дадут удалить строки, и откат завершится ошибкой без изменений.
ALTER TABLE user_role DISABLE TRIGGER USER;
ALTER TABLE city DISABLE TRIGGER USER;
ALTER TABLE category DISABLE TRIGGER USER;
ALTER TABLE interest DISABLE TRIGGER USER;
ALTER TABLE api_source DISABLE TRIGGER USER;
ALTER TABLE app_setting DISABLE TRIGGER USER;

DELETE FROM status_transition;
DELETE FROM app_setting WHERE setting_key IN ('order_reservation_minutes', 'refund_deadline_hours', 'recommendation_ttl_min', 'max_login_attempts', 'login_lock_minutes', 'audit_retention_days', 'api_cache_keep_days', 'default_page_size', 'ui.default_locale', 'ui.toast_autohide_sec', 'max_tickets_per_order', 'trash_keep_days', 'api_cache_default_ttl_min', 'notification_defaults');
DELETE FROM api_source WHERE code IN ('kudago', 'nominatim', 'open_meteo');
DELETE FROM interest WHERE id BETWEEN 1 AND 16;
DELETE FROM category WHERE id BETWEEN 1 AND 8;
DELETE FROM city WHERE id BETWEEN 1 AND 5;
DELETE FROM user_role WHERE id BETWEEN 1 AND 5;

ALTER TABLE user_role ENABLE TRIGGER USER;
ALTER TABLE city ENABLE TRIGGER USER;
ALTER TABLE category ENABLE TRIGGER USER;
ALTER TABLE interest ENABLE TRIGGER USER;
ALTER TABLE api_source ENABLE TRIGGER USER;
ALTER TABLE app_setting ENABLE TRIGGER USER;
