-- Афиша 11 · миграция V012 «last_publication» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- При новой публикации запоминаем её время; снятие в черновик прежнее время сохраняет.
CREATE OR REPLACE FUNCTION fn_event_before_write() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF NEW.status = 'published' AND (NEW.published_at IS NULL OR
       (TG_OP = 'UPDATE' AND OLD.status IS DISTINCT FROM NEW.status)) THEN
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
COMMENT ON COLUMN event.published_at IS 'Время последней публикации; сохраняется при снятии в черновик';
