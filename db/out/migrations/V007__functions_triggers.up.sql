-- Афиша 11 · миграция V007 «functions_triggers» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- ============================================================================================
-- Бизнес-логика на уровне БД: функции, процедуры, триггеры.
-- Коды ошибок (SQLSTATE) UAxxx — для сопоставления с сообщениями в FastAPI:
--   UA001 недостаточно билетов            UA002 мероприятие недоступно для покупки
--   UA003 продажи не идут (окно продаж)   UA004 превышен лимит билетов в заказе
--   UA005 площадка не готова              UA006 заказ в неподходящем статусе
--   UA007 время резерва истекло           UA008 возврат невозможен (поздно)
--   UA009 пустая корзина / разные мероприятия   UA010 недопустимый переход статуса
--   UA011 возрастное ограничение          UA020 отзыв без купленного билета
--   UA021 отзыв до начала мероприятия     UA030 журнал аудита защищён
--   UA040 пользователь заблокирован       UA050 мероприятие нельзя скрыть/удалить (есть заказы)
-- Контекст пользователя в транзакции: SELECT set_config('afisha.user_id', '<id>', true);
--                                      SELECT set_config('afisha.ip', '<ip>', true);
-- ============================================================================================

-- ---------------------------------------------------------------- вспомогательные функции
CREATE FUNCTION fn_set_updated_at() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    NEW.updated_at := CURRENT_TIMESTAMP;
    RETURN NEW;
END
$fn$;
COMMENT ON FUNCTION fn_set_updated_at() IS 'Триггер: обновляет updated_at при изменении строки';

CREATE FUNCTION fn_current_user_id() RETURNS bigint LANGUAGE sql STABLE AS $fn$
    SELECT NULLIF(current_setting('afisha.user_id', true), '')::bigint
$fn$;
COMMENT ON FUNCTION fn_current_user_id() IS 'Идентификатор пользователя приложения из контекста транзакции (set_config afisha.user_id)';

CREATE FUNCTION fn_setting_int(p_key varchar, p_default integer) RETURNS integer LANGUAGE sql STABLE AS $fn$
    SELECT COALESCE((SELECT (setting_value #>> '{}')::integer FROM app_setting WHERE setting_key = p_key), p_default)
$fn$;
COMMENT ON FUNCTION fn_setting_int(varchar, integer) IS 'Числовая настройка из app_setting с значением по умолчанию';

CREATE FUNCTION fn_notify(p_user_id bigint, p_type varchar, p_title varchar, p_body text DEFAULT NULL,
                          p_event_id bigint DEFAULT NULL, p_order_id bigint DEFAULT NULL)
RETURNS bigint LANGUAGE plpgsql AS $fn$
DECLARE
    v_pref text;
    v_id   bigint;
BEGIN
    v_pref := CASE p_type
                  WHEN 'new_event' THEN 'new_event' WHEN 'event_changed' THEN 'new_event'
                  WHEN 'event_cancelled' THEN 'order' WHEN 'order_paid' THEN 'order' WHEN 'order_expired' THEN 'order'
                  WHEN 'review_moderated' THEN 'review' ELSE 'system' END;
    IF NOT COALESCE((SELECT (notification_prefs ->> v_pref)::boolean FROM user_account WHERE id = p_user_id), TRUE) THEN
        RETURN NULL;   -- пользователь отключил этот тип уведомлений
    END IF;
    INSERT INTO notification (user_id, notification_type, title, body, event_id, order_id)
    VALUES (p_user_id, p_type, p_title, p_body, p_event_id, p_order_id)
    RETURNING id INTO v_id;
    RETURN v_id;
END
$fn$;
COMMENT ON FUNCTION fn_notify(bigint, varchar, varchar, text, bigint, bigint) IS 'Создаёт уведомление с учётом настроек типов уведомлений пользователя';

-- ---------------------------------------------------------------- аудит
CREATE FUNCTION fn_audit_row() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
    c_secret  text[] := ARRAY['password_hash', 'two_factor_secret_enc', 'api_key_encrypted', 'refresh_token_hash', 'search_vector'];
    v_old_all jsonb;
    v_new_all jsonb;
    v_old     jsonb;
    v_new     jsonb;
    v_action  varchar(20);
    v_id      bigint;
    v_sev     varchar(10) := 'info';
    k         text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        v_new := to_jsonb(NEW) - c_secret;
        v_id := NEW.id;
        v_action := 'insert';
    ELSIF TG_OP = 'DELETE' THEN
        v_old := to_jsonb(OLD) - c_secret;
        v_id := OLD.id;
        v_action := 'delete';
        v_sev := 'warning';
    ELSE
        v_old_all := to_jsonb(OLD) - c_secret;
        v_new_all := to_jsonb(NEW) - c_secret;
        SELECT jsonb_object_agg(n.key, n.value), jsonb_object_agg(n.key, v_old_all -> n.key)
          INTO v_new, v_old
          FROM jsonb_each(v_new_all) AS n
         WHERE n.value IS DISTINCT FROM (v_old_all -> n.key) AND n.key <> 'updated_at';
        -- изменения секретных полей фиксируются без значений
        FOREACH k IN ARRAY c_secret LOOP
            IF (to_jsonb(OLD) ->> k) IS DISTINCT FROM (to_jsonb(NEW) ->> k) THEN
                v_new := COALESCE(v_new, '{}'::jsonb) || jsonb_build_object(k, '***изменено***');
                v_sev := 'security';
            END IF;
        END LOOP;
        IF v_new IS NULL THEN
            RETURN NULL;
        END IF;
        v_id := NEW.id;
        v_action := 'update';
        IF (to_jsonb(OLD) ->> 'deleted_at') IS NULL AND (to_jsonb(NEW) ->> 'deleted_at') IS NOT NULL THEN
            v_action := 'delete'; v_sev := 'warning';
        ELSIF (to_jsonb(OLD) ->> 'deleted_at') IS NOT NULL AND (to_jsonb(NEW) ->> 'deleted_at') IS NULL THEN
            v_action := 'restore';
        ELSIF v_new ? 'status' THEN
            v_action := 'status_change';
        END IF;
    END IF;
    INSERT INTO audit_log (user_id, action, entity_type, entity_id, severity, old_values, new_values, ip_address)
    VALUES (fn_current_user_id(), v_action, TG_TABLE_NAME, v_id, v_sev, v_old, v_new,
            NULLIF(current_setting('afisha.ip', true), '')::inet);
    RETURN NULL;
END
$fn$;
COMMENT ON FUNCTION fn_audit_row() IS 'Триггер аудита: пишет в audit_log изменённые поля (секреты маскируются), автора берёт из afisha.user_id';

CREATE FUNCTION fn_audit_protect() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    -- удалять записи разрешено только функции ротации fn_purge_audit (владелец схемы)
    IF TG_OP = 'DELETE' AND current_user = 'afisha_owner' AND current_setting('afisha.audit_purge', true) = 'on' THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'Журнал аудита нельзя изменять или удалять' USING ERRCODE = 'UA030';
END
$fn$;
COMMENT ON FUNCTION fn_audit_protect() IS 'Триггер: запрещает UPDATE, DELETE и TRUNCATE журнала аудита';

CREATE TRIGGER trg_audit_log_protect_row BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION fn_audit_protect();
CREATE TRIGGER trg_audit_log_protect_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION fn_audit_protect();

CREATE TRIGGER trg_user_role_audit AFTER INSERT OR UPDATE OR DELETE ON user_role FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_city_audit AFTER INSERT OR UPDATE OR DELETE ON city FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_category_audit AFTER INSERT OR UPDATE OR DELETE ON category FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_interest_audit AFTER INSERT OR UPDATE OR DELETE ON interest FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_api_source_audit AFTER INSERT OR UPDATE OR DELETE ON api_source FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_app_setting_audit AFTER INSERT OR UPDATE OR DELETE ON app_setting FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_user_account_audit AFTER INSERT OR DELETE OR UPDATE OF role_id, city_id, login, email, password_hash,
    full_name, phone, is_active, must_change_password, two_factor_enabled, deleted_at
    ON user_account FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_venue_audit AFTER INSERT OR DELETE OR UPDATE OF city_id, name, address, capacity, is_ready, deleted_at
    ON venue FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_event_audit AFTER INSERT OR DELETE OR UPDATE OF organizer_id, venue_id, category_id, title, description,
    start_at, end_at, age_limit, image_url, status, deleted_at
    ON event FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_ticket_type_audit AFTER INSERT OR DELETE OR UPDATE OF name, price, quantity_total, is_active, sales_start_at, sales_end_at
    ON ticket_type FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_order_header_audit AFTER INSERT OR DELETE OR UPDATE OF status
    ON order_header FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_review_audit AFTER INSERT OR DELETE OR UPDATE OF status, rating, content, deleted_at
    ON review FOR EACH ROW EXECUTE FUNCTION fn_audit_row();

-- ---------------------------------------------------------------- updated_at
CREATE TRIGGER trg_api_source_set_updated_at BEFORE UPDATE ON api_source FOR EACH ROW EXECUTE FUNCTION fn_set_updated_at();
CREATE TRIGGER trg_user_account_set_updated_at BEFORE UPDATE ON user_account FOR EACH ROW EXECUTE FUNCTION fn_set_updated_at();
CREATE TRIGGER trg_venue_set_updated_at BEFORE UPDATE ON venue FOR EACH ROW EXECUTE FUNCTION fn_set_updated_at();
CREATE TRIGGER trg_ticket_type_set_updated_at BEFORE UPDATE ON ticket_type FOR EACH ROW EXECUTE FUNCTION fn_set_updated_at();
CREATE TRIGGER trg_order_header_set_updated_at BEFORE UPDATE ON order_header FOR EACH ROW EXECUTE FUNCTION fn_set_updated_at();
CREATE TRIGGER trg_review_set_updated_at BEFORE UPDATE ON review FOR EACH ROW EXECUTE FUNCTION fn_set_updated_at();
CREATE TRIGGER trg_data_template_set_updated_at BEFORE UPDATE ON data_template FOR EACH ROW EXECUTE FUNCTION fn_set_updated_at();
CREATE TRIGGER trg_app_setting_set_updated_at BEFORE UPDATE ON app_setting FOR EACH ROW EXECUTE FUNCTION fn_set_updated_at();
-- для мероприятия updated_at меняется только при правке содержания (не при пересчёте рейтинга и просмотров)
CREATE TRIGGER trg_event_set_updated_at BEFORE UPDATE OF organizer_id, venue_id, category_id, title, description,
    start_at, end_at, age_limit, image_url, status, deleted_at
    ON event FOR EACH ROW EXECUTE FUNCTION fn_set_updated_at();

-- ---------------------------------------------------------------- машина состояний
CREATE FUNCTION fn_check_status_transition() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
    v_entity text := TG_ARGV[0];
BEGIN
    IF NEW.status::text IS NOT DISTINCT FROM OLD.status::text THEN
        RETURN NEW;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM status_transition
                    WHERE entity_type = v_entity AND from_status = OLD.status::text AND to_status = NEW.status::text) THEN
        RAISE EXCEPTION 'Недопустимый переход статуса: % → % (%)', OLD.status, NEW.status, v_entity
            USING ERRCODE = 'UA010';
    END IF;
    RETURN NEW;
END
$fn$;
COMMENT ON FUNCTION fn_check_status_transition() IS 'Триггер: проверяет переход статуса по таблице status_transition (аргумент — имя сущности)';

CREATE TRIGGER trg_event_b_status_check BEFORE UPDATE OF status ON event
    FOR EACH ROW EXECUTE FUNCTION fn_check_status_transition('event');
CREATE TRIGGER trg_order_header_b_status_check BEFORE UPDATE OF status ON order_header
    FOR EACH ROW EXECUTE FUNCTION fn_check_status_transition('order');
CREATE TRIGGER trg_ticket_b_status_check BEFORE UPDATE OF status ON ticket
    FOR EACH ROW EXECUTE FUNCTION fn_check_status_transition('ticket');
CREATE TRIGGER trg_review_b_status_check BEFORE UPDATE OF status ON review
    FOR EACH ROW EXECUTE FUNCTION fn_check_status_transition('review');
CREATE TRIGGER trg_import_job_b_status_check BEFORE UPDATE OF status ON import_job
    FOR EACH ROW EXECUTE FUNCTION fn_check_status_transition('import_job');
CREATE TRIGGER trg_sync_operation_b_status_check BEFORE UPDATE OF status ON sync_operation
    FOR EACH ROW EXECUTE FUNCTION fn_check_status_transition('sync_operation');

-- ---------------------------------------------------------------- мероприятия
CREATE FUNCTION fn_event_before_write() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF NEW.status = 'published' AND NEW.published_at IS NULL THEN
        NEW.published_at := CURRENT_TIMESTAMP;
    END IF;
    -- нельзя снять с публикации мероприятие с оплаченными заказами
    IF TG_OP = 'UPDATE' AND OLD.status = 'published' AND NEW.status = 'draft' AND EXISTS (
        SELECT 1 FROM order_header o JOIN order_item oi ON oi.order_id = o.id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
         WHERE tt.event_id = NEW.id AND o.status IN ('new', 'paid')) THEN
        RAISE EXCEPTION 'Нельзя снять с публикации мероприятие, на которое есть активные заказы' USING ERRCODE = 'UA050';
    END IF;
    -- нельзя перемещать в корзину мероприятие с активными заказами
    IF TG_OP = 'UPDATE' AND OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL AND EXISTS (
        SELECT 1 FROM order_header o JOIN order_item oi ON oi.order_id = o.id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
         WHERE tt.event_id = NEW.id AND o.status IN ('new', 'paid')) THEN
        RAISE EXCEPTION 'Нельзя удалить мероприятие с активными заказами: сначала отмените мероприятие' USING ERRCODE = 'UA050';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.deleted_at IS NULL THEN
        NEW.deleted_by := NULL;
    ELSIF NEW.deleted_at IS NOT NULL AND NEW.deleted_by IS NULL THEN
        NEW.deleted_by := fn_current_user_id();
    END IF;
    RETURN NEW;
END
$fn$;
COMMENT ON FUNCTION fn_event_before_write() IS 'Триггер: время публикации, защита от скрытия мероприятий с заказами, автор удаления';
CREATE TRIGGER trg_event_a_before_write BEFORE INSERT OR UPDATE OF status, deleted_at ON event
    FOR EACH ROW EXECUTE FUNCTION fn_event_before_write();

CREATE FUNCTION fn_event_notify_subscribers() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.status = 'published' THEN
        RETURN NULL;
    END IF;
    INSERT INTO notification (user_id, notification_type, title, body, event_id)
    SELECT h.user_id, 'new_event', left('Новое мероприятие: ' || NEW.title, 200),
           'Вы подписаны на: ' || string_agg(DISTINCT h.source_name, ', ') ||
           '. Начало: ' || to_char(NEW.start_at AT TIME ZONE 'Europe/Moscow', 'DD.MM.YYYY HH24:MI'),
           NEW.id
      FROM (
            SELECT sb.user_id, c.name AS source_name FROM subscription sb JOIN category c ON c.id = sb.category_id
             WHERE sb.is_active AND sb.notify_in_app AND sb.category_id = NEW.category_id
            UNION ALL
            SELECT sb.user_id, i.name FROM subscription sb JOIN interest i ON i.id = sb.interest_id
              JOIN event_interest ei ON ei.interest_id = sb.interest_id AND ei.event_id = NEW.id
             WHERE sb.is_active AND sb.notify_in_app
            UNION ALL
            SELECT sb.user_id, v.name FROM subscription sb JOIN venue v ON v.id = sb.venue_id
             WHERE sb.is_active AND sb.notify_in_app AND sb.venue_id = NEW.venue_id
            UNION ALL
            SELECT sb.user_id, u.full_name FROM subscription sb JOIN user_account u ON u.id = sb.organizer_id
             WHERE sb.is_active AND sb.notify_in_app AND sb.organizer_id = NEW.organizer_id
           ) h
      JOIN user_account ua ON ua.id = h.user_id AND ua.is_active AND ua.deleted_at IS NULL
           AND COALESCE((ua.notification_prefs ->> 'new_event')::boolean, TRUE)
     WHERE h.user_id IS DISTINCT FROM NEW.organizer_id
     GROUP BY h.user_id;
    RETURN NULL;
END
$fn$;
COMMENT ON FUNCTION fn_event_notify_subscribers() IS 'Триггер: при публикации мероприятия создаёт уведомления подписчикам категории, интереса, площадки и организатора';
CREATE TRIGGER trg_event_notify_subscribers AFTER INSERT OR UPDATE OF status ON event
    FOR EACH ROW WHEN (NEW.status = 'published') EXECUTE FUNCTION fn_event_notify_subscribers();

-- ---------------------------------------------------------------- заказы и билеты
-- Возвращает билеты и остаток по заказу в наличие (используется при отмене и возврате)
CREATE FUNCTION fn_cancel_order(p_order_id bigint, p_reason varchar DEFAULT 'user', p_force boolean DEFAULT FALSE)
RETURNS order_status LANGUAGE plpgsql AS $fn$
DECLARE
    v_o        order_header%ROWTYPE;
    v_start    timestamptz;
    v_event_id bigint;
    v_new      order_status;
BEGIN
    SELECT * INTO v_o FROM order_header WHERE id = p_order_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Заказ % не найден', p_order_id USING ERRCODE = 'UA006';
    END IF;
    IF v_o.status NOT IN ('new', 'paid') THEN
        RAISE EXCEPTION 'Заказ в статусе % нельзя отменить', v_o.status USING ERRCODE = 'UA006';
    END IF;
    SELECT e.start_at, e.id INTO v_start, v_event_id
      FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id JOIN event e ON e.id = tt.event_id
     WHERE oi.order_id = p_order_id LIMIT 1;
    IF v_o.status = 'paid' AND NOT p_force
       AND v_start < now() + make_interval(hours => fn_setting_int('refund_deadline_hours', 24)) THEN
        RAISE EXCEPTION 'Возврат возможен не позднее чем за % ч до начала', fn_setting_int('refund_deadline_hours', 24)
            USING ERRCODE = 'UA008';
    END IF;
    v_new := CASE v_o.status WHEN 'new' THEN 'cancelled'::order_status ELSE 'refunded'::order_status END;
    UPDATE order_header
       SET status = v_new, cancelled_at = CURRENT_TIMESTAMP, cancel_reason = p_reason, expires_at = NULL
     WHERE id = p_order_id;
    UPDATE ticket SET status = 'cancelled'
     WHERE order_item_id IN (SELECT id FROM order_item WHERE order_id = p_order_id) AND status = 'valid';
    UPDATE ticket_type tt SET quantity_available = tt.quantity_available + oi.quantity
      FROM order_item oi WHERE oi.order_id = p_order_id AND tt.id = oi.ticket_type_id;
    RETURN v_new;
END
$fn$;
COMMENT ON FUNCTION fn_cancel_order(bigint, varchar, boolean) IS 'Отмена заказа new → cancelled или возврат paid → refunded; возвращает остаток билетов. p_force отключает проверку срока возврата';

CREATE FUNCTION fn_create_order(p_user_id bigint, p_items jsonb) RETURNS bigint LANGUAGE plpgsql AS $fn$
DECLARE
    v_user     record;
    v_order_id bigint;
    v_item     jsonb;
    v_tt       record;
    v_qty      integer;
    v_total    numeric(12,2) := 0;
    v_event_id bigint := NULL;
    v_sum      integer := 0;
    v_max      integer := fn_setting_int('max_tickets_per_order', 10);
BEGIN
    SELECT id, is_active, birth_date INTO v_user FROM user_account WHERE id = p_user_id AND deleted_at IS NULL;
    IF NOT FOUND OR NOT v_user.is_active THEN
        RAISE EXCEPTION 'Пользователь заблокирован или не найден' USING ERRCODE = 'UA040';
    END IF;
    IF p_items IS NULL OR jsonb_typeof(p_items) <> 'array' OR jsonb_array_length(p_items) = 0 THEN
        RAISE EXCEPTION 'Корзина пуста' USING ERRCODE = 'UA009';
    END IF;

    INSERT INTO order_header (user_id, status, total_amount, expires_at)
    VALUES (p_user_id, 'new', 0, now() + make_interval(mins => fn_setting_int('order_reservation_minutes', 15)))
    RETURNING id INTO v_order_id;

    -- одинаковые типы билетов суммируются; строки блокируются в порядке id: исключает взаимные блокировки при параллельных заказах
    FOR v_item IN
        SELECT jsonb_build_object('ticket_type_id', (value ->> 'ticket_type_id')::bigint,
                                  'quantity', sum((value ->> 'quantity')::integer))
          FROM jsonb_array_elements(p_items) AS t(value)
         GROUP BY (value ->> 'ticket_type_id')::bigint
         ORDER BY (value ->> 'ticket_type_id')::bigint
    LOOP
        v_qty := (v_item ->> 'quantity')::integer;
        SELECT tt.id, tt.event_id, tt.name, tt.price, tt.quantity_available, tt.sales_start_at, tt.sales_end_at,
               tt.max_per_order, tt.is_active, e.status AS event_status, e.start_at, e.end_at, e.age_limit,
               e.deleted_at AS event_deleted_at, ve.is_ready
          INTO v_tt
          FROM ticket_type tt
          JOIN event e ON e.id = tt.event_id
          JOIN venue ve ON ve.id = e.venue_id
         WHERE tt.id = (v_item ->> 'ticket_type_id')::bigint
           FOR UPDATE OF tt;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Тип билета % не найден', v_item ->> 'ticket_type_id' USING ERRCODE = 'UA002';
        END IF;
        IF v_event_id IS NOT NULL AND v_event_id <> v_tt.event_id THEN
            RAISE EXCEPTION 'В одном заказе могут быть билеты только одного мероприятия' USING ERRCODE = 'UA009';
        END IF;
        v_event_id := v_tt.event_id;
        IF v_tt.event_status <> 'published' OR v_tt.event_deleted_at IS NOT NULL OR v_tt.end_at <= now() OR NOT v_tt.is_active THEN
            RAISE EXCEPTION 'Мероприятие недоступно для покупки' USING ERRCODE = 'UA002';
        END IF;
        IF NOT v_tt.is_ready THEN
            RAISE EXCEPTION 'Площадка не готова к проведению мероприятия' USING ERRCODE = 'UA005';
        END IF;
        IF (v_tt.sales_start_at IS NOT NULL AND v_tt.sales_start_at > now())
           OR (v_tt.sales_end_at IS NOT NULL AND v_tt.sales_end_at < now()) THEN
            RAISE EXCEPTION 'Продажа этого типа билетов сейчас не ведётся' USING ERRCODE = 'UA003';
        END IF;
        IF v_qty IS NULL OR v_qty < 1 OR v_qty > v_tt.max_per_order THEN
            RAISE EXCEPTION 'Допустимо от 1 до % билетов «%» в заказе', v_tt.max_per_order, v_tt.name USING ERRCODE = 'UA004';
        END IF;
        v_sum := v_sum + v_qty;
        IF v_sum > v_max THEN
            RAISE EXCEPTION 'В одном заказе — не более % билетов', v_max USING ERRCODE = 'UA004';
        END IF;
        IF v_tt.quantity_available < v_qty THEN
            RAISE EXCEPTION 'Недостаточно билетов «%»: осталось %', v_tt.name, v_tt.quantity_available USING ERRCODE = 'UA001';
        END IF;
        IF v_user.birth_date IS NOT NULL
           AND date_part('year', age((v_tt.start_at AT TIME ZONE 'Europe/Moscow')::date, v_user.birth_date)) < v_tt.age_limit THEN
            RAISE EXCEPTION 'Возрастное ограничение мероприятия: %+', v_tt.age_limit USING ERRCODE = 'UA011';
        END IF;
        UPDATE ticket_type SET quantity_available = quantity_available - v_qty WHERE id = v_tt.id;
        INSERT INTO order_item (order_id, ticket_type_id, quantity, unit_price) VALUES (v_order_id, v_tt.id, v_qty, v_tt.price);
        v_total := v_total + v_tt.price * v_qty;
    END LOOP;
    UPDATE order_header SET total_amount = v_total WHERE id = v_order_id;
    RETURN v_order_id;
END
$fn$;
COMMENT ON FUNCTION fn_create_order(bigint, jsonb) IS 'Создаёт заказ new с резервом билетов. p_items: [{"ticket_type_id":1,"quantity":2}]; одинаковые типы суммируются; не более max_tickets_per_order билетов в заказе (10) и max_per_order одного типа. Атомарно; при ошибке откат всего заказа';

CREATE FUNCTION fn_pay_order(p_order_id bigint, p_method varchar DEFAULT 'card') RETURNS integer LANGUAGE plpgsql AS $fn$
DECLARE
    v_o      order_header%ROWTYPE;
    v_count  integer;
    v_name   varchar;
    v_event  bigint;
BEGIN
    SELECT * INTO v_o FROM order_header WHERE id = p_order_id FOR UPDATE;
    IF NOT FOUND OR v_o.status <> 'new' THEN
        RAISE EXCEPTION 'Оплатить можно только заказ в статусе new' USING ERRCODE = 'UA006';
    END IF;
    IF v_o.expires_at < now() THEN
        RAISE EXCEPTION 'Время резерва заказа истекло' USING ERRCODE = 'UA007';
    END IF;
    UPDATE order_header SET status = 'paid', paid_at = CURRENT_TIMESTAMP, payment_method = p_method, expires_at = NULL
     WHERE id = p_order_id;
    SELECT full_name INTO v_name FROM user_account WHERE id = v_o.user_id;
    INSERT INTO ticket (order_item_id, ticket_code, holder_name)
    SELECT oi.id, upper(encode(gen_random_bytes(8), 'hex')), v_name
      FROM order_item oi CROSS JOIN LATERAL generate_series(1, oi.quantity)
     WHERE oi.order_id = p_order_id;
    GET DIAGNOSTICS v_count = ROW_COUNT;
    SELECT tt.event_id INTO v_event FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id
     WHERE oi.order_id = p_order_id LIMIT 1;
    PERFORM fn_notify(v_o.user_id, 'order_paid', 'Заказ ' || v_o.order_number || ' оплачен',
                      'Выпущено билетов: ' || v_count, v_event, p_order_id);
    RETURN v_count;
END
$fn$;
COMMENT ON FUNCTION fn_pay_order(bigint, varchar) IS 'Оплата заказа: new → paid, выпуск билетов (по одному на каждую единицу), уведомление. Возвращает число билетов';

CREATE FUNCTION fn_expire_orders() RETURNS integer LANGUAGE plpgsql AS $fn$
DECLARE
    r record;
    n integer := 0;
BEGIN
    FOR r IN SELECT id, user_id, order_number FROM order_header
              WHERE status = 'new' AND expires_at < now() ORDER BY id FOR UPDATE SKIP LOCKED LOOP
        PERFORM fn_cancel_order(r.id, 'reservation_expired', TRUE);
        PERFORM fn_notify(r.user_id, 'order_expired', 'Резерв заказа ' || r.order_number || ' истёк',
                          'Билеты возвращены в продажу', NULL, r.id);
        n := n + 1;
    END LOOP;
    RETURN n;
END
$fn$;
COMMENT ON FUNCTION fn_expire_orders() IS 'Отменяет заказы new с истёкшим резервом и возвращает билеты в продажу (вызывается планировщиком)';

CREATE FUNCTION fn_finish_events() RETURNS integer LANGUAGE plpgsql AS $fn$
DECLARE
    n integer;
BEGIN
    UPDATE event SET status = 'finished' WHERE status = 'published' AND end_at < now() AND deleted_at IS NULL;
    GET DIAGNOSTICS n = ROW_COUNT;
    UPDATE order_header o SET status = 'completed', completed_at = CURRENT_TIMESTAMP
     WHERE o.status = 'paid' AND EXISTS (
        SELECT 1 FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id JOIN event e ON e.id = tt.event_id
         WHERE oi.order_id = o.id AND e.status = 'finished');
    RETURN n;
END
$fn$;
COMMENT ON FUNCTION fn_finish_events() IS 'published → finished для прошедших мероприятий; оплаченные заказы → completed';

CREATE FUNCTION fn_event_cancel_cascade() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
    r record;
BEGIN
    FOR r IN SELECT DISTINCT o.id, o.user_id, o.order_number
               FROM order_header o JOIN order_item oi ON oi.order_id = o.id JOIN ticket_type tt ON tt.id = oi.ticket_type_id
              WHERE tt.event_id = NEW.id AND o.status IN ('new', 'paid') LOOP
        PERFORM fn_cancel_order(r.id, 'event_cancelled', TRUE);
        PERFORM fn_notify(r.user_id, 'event_cancelled', left('Мероприятие отменено: ' || NEW.title, 200),
                          'Заказ ' || r.order_number || ' возвращён, деньги будут возвращены на способ оплаты', NEW.id, r.id);
    END LOOP;
    RETURN NULL;
END
$fn$;
COMMENT ON FUNCTION fn_event_cancel_cascade() IS 'Триггер: при отмене мероприятия возвращает все активные заказы и уведомляет покупателей';
CREATE TRIGGER trg_event_cancel_cascade AFTER UPDATE OF status ON event
    FOR EACH ROW WHEN (NEW.status = 'cancelled' AND OLD.status <> 'cancelled') EXECUTE FUNCTION fn_event_cancel_cascade();

CREATE FUNCTION fn_soft_delete_event(p_event_id bigint, p_user_id bigint DEFAULT NULL) RETURNS void LANGUAGE plpgsql AS $fn$
BEGIN
    UPDATE event SET deleted_at = CURRENT_TIMESTAMP, deleted_by = COALESCE(p_user_id, fn_current_user_id())
     WHERE id = p_event_id AND deleted_at IS NULL;
END
$fn$;
COMMENT ON FUNCTION fn_soft_delete_event(bigint, bigint) IS 'Мягкое удаление мероприятия (в корзину); защита от удаления при активных заказах — в триггере';

CREATE FUNCTION fn_restore_event(p_event_id bigint) RETURNS void LANGUAGE sql AS $fn$
    UPDATE event SET deleted_at = NULL, deleted_by = NULL WHERE id = p_event_id AND deleted_at IS NOT NULL
$fn$;
COMMENT ON FUNCTION fn_restore_event(bigint) IS 'Восстановление мероприятия из корзины';

-- ---------------------------------------------------------------- отзывы и рейтинг
CREATE FUNCTION fn_refresh_event_rating(p_event_id bigint) RETURNS void LANGUAGE sql AS $fn$
    UPDATE event e
       SET rating_avg = s.avg_rating, rating_count = s.cnt
      FROM (SELECT round(avg(rating)::numeric, 2) AS avg_rating, count(*)::integer AS cnt
              FROM review WHERE event_id = p_event_id AND status = 'approved' AND deleted_at IS NULL) s
     WHERE e.id = p_event_id
       AND (e.rating_avg IS DISTINCT FROM s.avg_rating OR e.rating_count <> s.cnt)
$fn$;
COMMENT ON FUNCTION fn_refresh_event_rating(bigint) IS 'Пересчитывает рейтинг мероприятия: среднее и число одобренных отзывов';

CREATE FUNCTION fn_review_check_purchase() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM ticket t
          JOIN order_item oi ON oi.id = t.order_item_id
          JOIN order_header o ON o.id = oi.order_id
          JOIN ticket_type tt ON tt.id = oi.ticket_type_id
         WHERE o.user_id = NEW.user_id AND tt.event_id = NEW.event_id
           AND t.status IN ('valid', 'used') AND o.status IN ('paid', 'completed')) THEN
        RAISE EXCEPTION 'Оставить отзыв может только покупатель билета' USING ERRCODE = 'UA020';
    END IF;
    IF (SELECT start_at FROM event WHERE id = NEW.event_id) > now() THEN
        RAISE EXCEPTION 'Отзыв можно оставить после начала мероприятия' USING ERRCODE = 'UA021';
    END IF;
    RETURN NEW;
END
$fn$;
COMMENT ON FUNCTION fn_review_check_purchase() IS 'Триггер: отзыв допускается только при наличии купленного билета и после начала мероприятия';
CREATE TRIGGER trg_review_a_check_purchase BEFORE INSERT ON review FOR EACH ROW EXECUTE FUNCTION fn_review_check_purchase();

CREATE FUNCTION fn_review_before_update() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    -- автор изменил оценку или текст одобренного/отклонённого отзыва → повторная модерация
    IF NEW.status = OLD.status AND OLD.status IN ('approved', 'rejected')
       AND (NEW.rating <> OLD.rating OR NEW.content <> OLD.content) THEN
        NEW.status := 'pending';
        NEW.moderated_by := NULL; NEW.moderated_at := NULL; NEW.reject_reason := NULL;
    END IF;
    -- решение модератора: проставить время и автора
    IF NEW.status IN ('approved', 'rejected') AND OLD.status <> NEW.status THEN
        NEW.moderated_at := COALESCE(NEW.moderated_at, CURRENT_TIMESTAMP);
        NEW.moderated_by := COALESCE(NEW.moderated_by, fn_current_user_id());
    END IF;
    RETURN NEW;
END
$fn$;
COMMENT ON FUNCTION fn_review_before_update() IS 'Триггер: повторная модерация после правки автором, штамп решения модератора';
CREATE TRIGGER trg_review_a_before_update BEFORE UPDATE OF status, rating, content ON review
    FOR EACH ROW EXECUTE FUNCTION fn_review_before_update();

CREATE FUNCTION fn_review_after_write() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM fn_refresh_event_rating(OLD.event_id);
        RETURN NULL;
    END IF;
    PERFORM fn_refresh_event_rating(NEW.event_id);
    IF TG_OP = 'UPDATE' AND OLD.status <> NEW.status AND NEW.status IN ('approved', 'rejected') THEN
        PERFORM fn_notify(NEW.user_id, 'review_moderated',
                          CASE NEW.status WHEN 'approved' THEN 'Ваш отзыв опубликован' ELSE 'Ваш отзыв отклонён' END,
                          COALESCE(NEW.reject_reason, 'Спасибо за оценку!'), NEW.event_id, NULL);
    END IF;
    RETURN NULL;
END
$fn$;
COMMENT ON FUNCTION fn_review_after_write() IS 'Триггер: пересчёт рейтинга мероприятия и уведомление автора о решении модератора';
CREATE TRIGGER trg_review_after_write AFTER INSERT OR DELETE OR UPDATE OF status, rating, deleted_at ON review
    FOR EACH ROW EXECUTE FUNCTION fn_review_after_write();

-- ---------------------------------------------------------------- рекомендации
-- Формула балла: 3·Σвес совпавших интересов (≤30) + бонусы подписок (категория 3, интерес 3, площадка 4, организатор 5; ≤10)
--  + 1.5·число избранных и купленных мероприятий этой категории (≤4) + (рейтинг − 3) при ≥3 отзывах
--  + 0.5·ln(1 + просмотры/50) + 3 за свой город (−3 за чужой)
CREATE FUNCTION fn_recommend_events(p_user_id bigint, p_limit integer DEFAULT 20)
RETURNS TABLE (event_id bigint, score numeric, reason jsonb) LANGUAGE sql STABLE AS $fn$
WITH u AS (
    SELECT id, city_id, birth_date FROM user_account WHERE id = p_user_id AND deleted_at IS NULL
), ui AS (
    SELECT interest_id, weight FROM user_interest WHERE user_id = p_user_id
), sub AS (
    SELECT category_id, interest_id, venue_id, organizer_id FROM subscription WHERE user_id = p_user_id AND is_active
), aff AS (
    SELECT category_id, LEAST(4, count(*))::int AS n FROM (
        SELECT e.category_id FROM favorite f JOIN event e ON e.id = f.event_id WHERE f.user_id = p_user_id
        UNION ALL
        SELECT e.category_id FROM order_header o JOIN order_item oi ON oi.order_id = o.id
          JOIN ticket_type tt ON tt.id = oi.ticket_type_id JOIN event e ON e.id = tt.event_id
         WHERE o.user_id = p_user_id AND o.status IN ('paid', 'completed')
    ) x GROUP BY category_id
), bought AS (
    SELECT DISTINCT tt.event_id FROM order_header o JOIN order_item oi ON oi.order_id = o.id
      JOIN ticket_type tt ON tt.id = oi.ticket_type_id
     WHERE o.user_id = p_user_id AND o.status IN ('new', 'paid', 'completed')
), win AS (
    SELECT now() AS t0, now() + interval '120 days' AS t1
), pool AS (
    -- пул кандидатов: от малых таблиц (интересы, категории, площадки, организаторы) берём по 100 ближайших и 100 самых популярных (просмотры);
    -- пул всегда ограничен, поэтому время ответа не растёт с размером каталога
    SELECT x.* FROM (SELECT interest_id FROM ui UNION SELECT interest_id FROM sub WHERE interest_id IS NOT NULL) ii
      CROSS JOIN LATERAL (
        (SELECT e.id, e.category_id, e.venue_id, e.organizer_id, e.rating_avg, e.rating_count, e.views_count, e.age_limit, e.start_at
           FROM event e, win WHERE e.status = 'published' AND e.deleted_at IS NULL AND e.start_at > win.t0 AND e.start_at < win.t1
            AND EXISTS (SELECT 1 FROM event_interest ei WHERE ei.event_id = e.id AND ei.interest_id = ii.interest_id)
          ORDER BY e.start_at LIMIT 100)
        UNION
        (SELECT e.id, e.category_id, e.venue_id, e.organizer_id, e.rating_avg, e.rating_count, e.views_count, e.age_limit, e.start_at
           FROM event e, win WHERE e.status = 'published' AND e.deleted_at IS NULL AND e.start_at > win.t0 AND e.start_at < win.t1
            AND EXISTS (SELECT 1 FROM event_interest ei WHERE ei.event_id = e.id AND ei.interest_id = ii.interest_id)
          ORDER BY e.views_count DESC, e.start_at LIMIT 100)) x
    UNION
    SELECT x.* FROM (SELECT category_id FROM aff UNION SELECT category_id FROM sub WHERE category_id IS NOT NULL) cc
      CROSS JOIN LATERAL (
        SELECT e.id, e.category_id, e.venue_id, e.organizer_id, e.rating_avg, e.rating_count, e.views_count, e.age_limit, e.start_at
          FROM event e, win WHERE e.category_id = cc.category_id AND e.status = 'published' AND e.deleted_at IS NULL
           AND e.start_at > win.t0 AND e.start_at < win.t1
         ORDER BY e.start_at LIMIT 100) x
    UNION
    SELECT x.* FROM (SELECT venue_id FROM sub WHERE venue_id IS NOT NULL) vv
      CROSS JOIN LATERAL (
        SELECT e.id, e.category_id, e.venue_id, e.organizer_id, e.rating_avg, e.rating_count, e.views_count, e.age_limit, e.start_at
          FROM event e, win WHERE e.venue_id = vv.venue_id AND e.status = 'published' AND e.deleted_at IS NULL
           AND e.start_at > win.t0 AND e.start_at < win.t1 ORDER BY e.start_at LIMIT 100) x
    UNION
    SELECT x.* FROM (SELECT organizer_id FROM sub WHERE organizer_id IS NOT NULL) oo
      CROSS JOIN LATERAL (
        SELECT e.id, e.category_id, e.venue_id, e.organizer_id, e.rating_avg, e.rating_count, e.views_count, e.age_limit, e.start_at
          FROM event e, win WHERE e.organizer_id = oo.organizer_id AND e.status = 'published' AND e.deleted_at IS NULL
           AND e.start_at > win.t0 AND e.start_at < win.t1 ORDER BY e.start_at LIMIT 100) x
    UNION
    (SELECT e.id, e.category_id, e.venue_id, e.organizer_id, e.rating_avg, e.rating_count, e.views_count, e.age_limit, e.start_at
       FROM event e WHERE e.status = 'published' AND e.deleted_at IS NULL AND e.start_at > now()
      ORDER BY e.rating_avg DESC NULLS LAST LIMIT 40)
), cand AS (
    SELECT p.id, p.category_id, p.venue_id, p.organizer_id, p.rating_avg, p.rating_count, p.views_count,
           ve.city_id AS venue_city_id
      FROM pool p JOIN venue ve ON ve.id = p.venue_id, u
     WHERE NOT EXISTS (SELECT 1 FROM bought b WHERE b.event_id = p.id)
       AND NOT EXISTS (SELECT 1 FROM recommendation r WHERE r.user_id = p_user_id AND r.event_id = p.id AND r.is_dismissed)
       AND (u.birth_date IS NULL OR date_part('year', age(p.start_at::date, u.birth_date)) >= p.age_limit)
), scored AS (
    SELECT c.id,
           m.s_interest, m.interests,
           LEAST(10, (CASE WHEN c.category_id IN (SELECT category_id FROM sub) THEN 3 ELSE 0 END)
                   + (CASE WHEN EXISTS (SELECT 1 FROM event_interest ei WHERE ei.event_id = c.id
                                           AND ei.interest_id IN (SELECT interest_id FROM sub)) THEN 3 ELSE 0 END)
                   + (CASE WHEN c.venue_id IN (SELECT venue_id FROM sub) THEN 4 ELSE 0 END)
                   + (CASE WHEN c.organizer_id IN (SELECT organizer_id FROM sub) THEN 5 ELSE 0 END)) AS s_sub,
           COALESCE((SELECT n FROM aff WHERE aff.category_id = c.category_id), 0) AS n_aff,
           CASE WHEN c.rating_count >= 3 THEN c.rating_avg - 3 ELSE 0 END AS s_rating,
           0.5 * ln(1 + c.views_count / 50.0) AS s_pop,
           CASE WHEN u.city_id IS NULL THEN 0 WHEN u.city_id = c.venue_city_id THEN 3 ELSE -3 END AS s_city,
           c.rating_avg
      FROM cand c, u,
           LATERAL (SELECT LEAST(30, COALESCE(sum(ui.weight), 0) * 3.0) AS s_interest,
                           COALESCE(jsonb_agg(i.name ORDER BY ui.weight DESC), '[]'::jsonb) AS interests
                      FROM event_interest ei JOIN ui ON ui.interest_id = ei.interest_id
                      JOIN interest i ON i.id = ei.interest_id WHERE ei.event_id = c.id) m
)
SELECT s.id AS event_id,
       round((s.s_interest + s.s_sub + 1.5 * s.n_aff + s.s_rating + s.s_pop + s.s_city)::numeric, 3) AS score,
       jsonb_build_object('interests', s.interests, 'subscription', s.s_sub > 0, 'category_affinity', s.n_aff,
                          'rating', s.rating_avg, 'same_city', s.s_city > 0) AS reason
  FROM scored s
 ORDER BY 2 DESC, s.id
 LIMIT p_limit
$fn$;
COMMENT ON FUNCTION fn_recommend_events(bigint, integer) IS 'Персональные рекомендации: интересы, подписки, избранное и покупки, рейтинг, популярность, город. Возвращает мероприятие, балл и обоснование';

CREATE FUNCTION fn_refresh_recommendations(p_user_id bigint, p_limit integer DEFAULT 20) RETURNS integer LANGUAGE plpgsql AS $fn$
DECLARE
    n integer;
BEGIN
    DELETE FROM recommendation WHERE user_id = p_user_id AND NOT is_dismissed;
    INSERT INTO recommendation (user_id, event_id, score, reason, generated_at, expires_at)
    SELECT p_user_id, r.event_id, r.score, r.reason, now(),
           now() + make_interval(mins => fn_setting_int('recommendation_ttl_min', 60))
      FROM fn_recommend_events(p_user_id, p_limit) r
    ON CONFLICT (user_id, event_id) DO UPDATE
        SET score = EXCLUDED.score, reason = EXCLUDED.reason, generated_at = EXCLUDED.generated_at,
            expires_at = EXCLUDED.expires_at
        WHERE NOT recommendation.is_dismissed;
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END
$fn$;
COMMENT ON FUNCTION fn_refresh_recommendations(bigint, integer) IS 'Пересчитывает кеш рекомендаций пользователя (сохраняя отметки «Не интересно»)';

-- ---------------------------------------------------------------- кеш внешних API
CREATE FUNCTION fn_api_cache_before_write() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    NEW.size_bytes := COALESCE(octet_length(NEW.response_body::text), 0);
    RETURN NEW;
END
$fn$;
COMMENT ON FUNCTION fn_api_cache_before_write() IS 'Триггер: считает размер ответа в кеше';
CREATE TRIGGER trg_api_cache_before_write BEFORE INSERT OR UPDATE OF response_body ON api_cache
    FOR EACH ROW EXECUTE FUNCTION fn_api_cache_before_write();

CREATE FUNCTION fn_api_cache_put(p_source_code varchar, p_cache_key char, p_url varchar, p_params jsonb,
                                 p_body jsonb, p_http_status integer, p_error text DEFAULT NULL)
RETURNS bigint LANGUAGE plpgsql AS $fn$
DECLARE
    v_id bigint;
BEGIN
    INSERT INTO api_cache (api_source_id, cache_key, request_url, request_params, response_body, http_status,
                           status, error_message, fetched_at, expires_at)
    SELECT s.id, p_cache_key, p_url, p_params, p_body, p_http_status,
           CASE WHEN p_error IS NULL THEN 'ok' ELSE 'error' END, p_error, now(),
           now() + make_interval(secs => s.cache_ttl_sec)
      FROM api_source s WHERE s.code = p_source_code
    ON CONFLICT (api_source_id, cache_key) DO UPDATE
        SET request_url = EXCLUDED.request_url, request_params = EXCLUDED.request_params,
            -- при ошибке сохраняем прежний ответ: приложение продолжит работать с устаревшими данными
            response_body = COALESCE(EXCLUDED.response_body, api_cache.response_body),
            http_status = EXCLUDED.http_status, status = EXCLUDED.status, error_message = EXCLUDED.error_message,
            fetched_at = CASE WHEN EXCLUDED.status = 'ok' THEN EXCLUDED.fetched_at ELSE api_cache.fetched_at END,
            expires_at = EXCLUDED.expires_at
    RETURNING id INTO v_id;
    IF v_id IS NULL THEN
        RAISE EXCEPTION 'Источник API % не найден', p_source_code;
    END IF;
    RETURN v_id;
END
$fn$;
COMMENT ON FUNCTION fn_api_cache_put(varchar, char, varchar, jsonb, jsonb, integer, text) IS 'Сохраняет ответ внешнего API в кеш с TTL источника; при ошибке сохраняет прежний ответ как устаревший';

CREATE FUNCTION fn_api_cache_get(p_source_code varchar, p_cache_key char)
RETURNS TABLE (out_body jsonb, out_fetched_at timestamptz, out_expires_at timestamptz, out_state text)
LANGUAGE plpgsql AS $fn$
BEGIN
    RETURN QUERY
    WITH upd AS (
        UPDATE api_cache c SET hit_count = c.hit_count + 1, last_hit_at = now()
          FROM api_source s
         WHERE s.id = c.api_source_id AND s.code = p_source_code AND c.cache_key = p_cache_key
           AND c.status <> 'invalidated' AND c.response_body IS NOT NULL
        RETURNING c.response_body, c.fetched_at, c.expires_at, c.status
    )
    SELECT u.response_body, u.fetched_at, u.expires_at,
           (CASE WHEN u.status = 'ok' AND u.expires_at > now() THEN 'fresh' ELSE 'stale' END)::text
      FROM upd u;
END
$fn$;
COMMENT ON FUNCTION fn_api_cache_get(varchar, char) IS 'Читает ответ из кеша: состояние fresh (актуален) или stale (устарел/ошибка — для офлайн-режима); пустой результат = нет в кеше';

CREATE FUNCTION fn_purge_api_cache(p_keep_days integer DEFAULT 7) RETURNS integer LANGUAGE plpgsql AS $fn$
DECLARE
    n integer;
BEGIN
    DELETE FROM api_cache WHERE expires_at < now() - make_interval(days => p_keep_days) OR status = 'invalidated';
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END
$fn$;
COMMENT ON FUNCTION fn_purge_api_cache(integer) IS 'Очистка кеша: удаляет записи, устаревшие более чем на p_keep_days суток, и инвалидированные';

-- корзина мероприятий: окончательное удаление по сроку хранения
CREATE FUNCTION fn_purge_trash(p_keep_days integer DEFAULT NULL) RETURNS integer LANGUAGE plpgsql AS $fn$
DECLARE
    n      integer;
    v_days integer := COALESCE(p_keep_days, fn_setting_int('trash_keep_days', 30));
BEGIN
    DELETE FROM event e
     WHERE e.deleted_at IS NOT NULL
       AND e.deleted_at < now() - make_interval(days => v_days)
       AND NOT EXISTS (SELECT 1 FROM ticket_type tt JOIN order_item oi ON oi.ticket_type_id = tt.id WHERE tt.event_id = e.id)
       AND NOT EXISTS (SELECT 1 FROM review r WHERE r.event_id = e.id);
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END
$fn$;
COMMENT ON FUNCTION fn_purge_trash(integer) IS 'Окончательно удаляет мероприятия из корзины старше trash_keep_days суток (по умолчанию 30). Мероприятия с заказами или отзывами не удаляются: они нужны для истории. Типы билетов, теги, избранное и рекомендации удаляются каскадно';

-- ---------------------------------------------------------------- вход и защита от перебора пароля
-- p_success: NULL — только проверка блокировки (до проверки пароля), TRUE/FALSE — результат проверки пароля
CREATE FUNCTION fn_register_login_attempt(p_login varchar, p_success boolean, p_ip inet DEFAULT NULL) RETURNS jsonb LANGUAGE plpgsql AS $fn$
DECLARE
    v_user user_account%ROWTYPE;
    v_max  integer := fn_setting_int('max_login_attempts', 5);
    v_lock integer := fn_setting_int('login_lock_minutes', 15);
BEGIN
    SELECT * INTO v_user FROM user_account
     WHERE (lower(login) = lower(p_login) OR lower(email) = lower(p_login)) AND deleted_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN
        IF p_success IS NOT NULL THEN
            INSERT INTO audit_log (action, entity_type, severity, new_values, ip_address)
            VALUES ('login_failed', 'user_account', 'warning', jsonb_build_object('login', p_login, 'reason', 'unknown_user'), p_ip);
        END IF;
        RETURN jsonb_build_object('ok', FALSE, 'user_id', NULL, 'locked', FALSE, 'reason', 'invalid_credentials');
    END IF;
    IF v_user.locked_until IS NOT NULL AND v_user.locked_until > now() THEN
        IF p_success IS NOT NULL THEN
            INSERT INTO audit_log (user_id, action, entity_type, entity_id, severity, new_values, ip_address)
            VALUES (v_user.id, 'login_failed', 'user_account', v_user.id, 'security', '{"reason": "locked"}', p_ip);
        END IF;
        RETURN jsonb_build_object('ok', FALSE, 'user_id', v_user.id, 'locked', TRUE, 'locked_until', v_user.locked_until, 'reason', 'locked');
    END IF;
    IF NOT v_user.is_active THEN
        IF p_success IS NOT NULL THEN
            INSERT INTO audit_log (user_id, action, entity_type, entity_id, severity, new_values, ip_address)
            VALUES (v_user.id, 'login_failed', 'user_account', v_user.id, 'security', '{"reason": "blocked"}', p_ip);
        END IF;
        RETURN jsonb_build_object('ok', FALSE, 'user_id', v_user.id, 'locked', FALSE, 'reason', 'blocked');
    END IF;
    IF p_success IS NULL THEN
        RETURN jsonb_build_object('ok', TRUE, 'user_id', v_user.id, 'locked', FALSE);
    ELSIF p_success THEN
        UPDATE user_account SET failed_login_count = 0, locked_until = NULL, last_login_at = now() WHERE id = v_user.id;
        INSERT INTO audit_log (user_id, action, entity_type, entity_id, severity, ip_address)
        VALUES (v_user.id, 'login', 'user_account', v_user.id, 'info', p_ip);
        RETURN jsonb_build_object('ok', TRUE, 'user_id', v_user.id, 'locked', FALSE, 'must_change_password', v_user.must_change_password);
    ELSE
        UPDATE user_account
           SET failed_login_count = CASE WHEN failed_login_count + 1 >= v_max THEN 0 ELSE failed_login_count + 1 END,
               locked_until = CASE WHEN failed_login_count + 1 >= v_max THEN now() + make_interval(mins => v_lock) END
         WHERE id = v_user.id;
        INSERT INTO audit_log (user_id, action, entity_type, entity_id, severity, new_values, ip_address)
        VALUES (v_user.id, 'login_failed', 'user_account', v_user.id,
                CASE WHEN v_user.failed_login_count + 1 >= v_max THEN 'security' ELSE 'warning' END,
                jsonb_build_object('reason', 'wrong_password', 'attempt', v_user.failed_login_count + 1), p_ip);
        RETURN jsonb_build_object('ok', FALSE, 'user_id', v_user.id, 'locked', v_user.failed_login_count + 1 >= v_max, 'reason', 'invalid_credentials');
    END IF;
END
$fn$;
COMMENT ON FUNCTION fn_register_login_attempt(varchar, boolean, inet) IS 'Учёт попыток входа: счётчик неудач, блокировка после max_login_attempts на login_lock_minutes, запись в аудит';

-- ---------------------------------------------------------------- обслуживание
CREATE FUNCTION fn_purge_sessions(p_keep_days integer DEFAULT 30) RETURNS integer LANGUAGE plpgsql AS $fn$
DECLARE
    n integer;
BEGIN
    DELETE FROM user_session WHERE expires_at < now() - make_interval(days => p_keep_days)
        OR revoked_at < now() - make_interval(days => p_keep_days);
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END
$fn$;
COMMENT ON FUNCTION fn_purge_sessions(integer) IS 'Удаляет давно истёкшие и завершённые сессии';

CREATE FUNCTION fn_purge_audit(p_keep_days integer DEFAULT 365) RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = afisha, public AS $fn$
DECLARE
    n integer;
BEGIN
    PERFORM set_config('afisha.audit_purge', 'on', true);
    DELETE FROM audit_log WHERE created_at < now() - make_interval(days => p_keep_days);
    GET DIAGNOSTICS n = ROW_COUNT;
    PERFORM set_config('afisha.audit_purge', 'off', true);
    INSERT INTO audit_log (action, entity_type, severity, new_values)
    VALUES ('purge', 'audit_log', 'warning', jsonb_build_object('deleted_rows', n, 'keep_days', p_keep_days));
    RETURN n;
END
$fn$;
COMMENT ON FUNCTION fn_purge_audit(integer) IS 'Ротация журнала аудита (единственный разрешённый способ удалить записи); выполняется только владельцем схемы';

CREATE FUNCTION fn_run_maintenance() RETURNS jsonb LANGUAGE plpgsql AS $fn$
DECLARE
    v_orders integer; v_events integer; v_cache integer; v_sessions integer; v_rec integer; v_trash integer;
BEGIN
    v_orders := fn_expire_orders();
    v_events := fn_finish_events();
    v_cache := fn_purge_api_cache(fn_setting_int('api_cache_keep_days', 7));
    v_sessions := fn_purge_sessions(30);
    v_trash := fn_purge_trash();
    DELETE FROM recommendation WHERE expires_at < now() - interval '1 day' AND NOT is_dismissed;
    GET DIAGNOSTICS v_rec = ROW_COUNT;
    RETURN jsonb_build_object('orders_expired', v_orders, 'events_finished', v_events, 'cache_purged', v_cache,
                              'sessions_purged', v_sessions, 'trash_purged', v_trash, 'recommendations_purged', v_rec, 'at', now());
END
$fn$;
COMMENT ON FUNCTION fn_run_maintenance() IS 'Фоновое обслуживание (раз в минуту из планировщика приложения): резервы заказов, завершение мероприятий, очистка кеша, сессий, корзины и рекомендаций';
