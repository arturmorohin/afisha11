-- Афиша 11 · миграция V014 «maintenance_lock» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Общая блокировка прямого вызова SQL и серверного прохода.
CREATE OR REPLACE FUNCTION fn_run_maintenance() RETURNS jsonb LANGUAGE plpgsql AS $fn$
DECLARE
    v_orders integer; v_events integer; v_cache integer; v_sessions integer; v_rec integer; v_trash integer;
BEGIN
    -- Тот же ключ, что у серверного прохода. Блокировка удерживается до конца
    -- внешней транзакции, в которой вызвана атомарная SQL-обёртка.
    IF NOT pg_try_advisory_xact_lock(1095121109, 135) THEN
        RAISE EXCEPTION 'Служебный проход уже выполняется' USING ERRCODE = '55P03';
    END IF;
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
COMMENT ON FUNCTION fn_run_maintenance() IS 'Атомарный SQL-проход с общей блокировкой обслуживания: резервы заказов, завершение мероприятий, очистка кеша, сессий, корзины и рекомендаций';
