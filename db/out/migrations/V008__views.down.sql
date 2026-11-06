-- Афиша 11 · миграция V008 «views» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

DROP VIEW IF EXISTS v_admin_dashboard, v_audit_view, v_api_cache_stats, v_venue_rating, v_event_sales,
    v_review_queue, v_user_ticket, v_order_summary, v_event_trash, v_event_catalog;
