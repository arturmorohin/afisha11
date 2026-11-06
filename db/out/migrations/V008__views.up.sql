-- Афиша 11 · миграция V008 «views» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- ============================================================================================
-- Представления для приложения и отчётов
-- ============================================================================================
CREATE VIEW v_event_catalog AS
SELECT e.id, e.title, e.description, e.start_at, e.end_at, e.age_limit, e.image_url,
       e.rating_avg, e.rating_count, e.views_count, e.source_url, e.api_source_id, e.organizer_id,
       c.id AS category_id, c.name AS category_name,
       v.id AS venue_id, v.name AS venue_name, v.address AS venue_address, v.latitude, v.longitude,
       ci.id AS city_id, ci.name AS city_name,
       tp.min_price, tp.max_price, tp.tickets_left, e.search_vector
  FROM event e
  JOIN category c ON c.id = e.category_id
  JOIN venue v ON v.id = e.venue_id
  JOIN city ci ON ci.id = v.city_id
  LEFT JOIN LATERAL (SELECT min(t.price) AS min_price, max(t.price) AS max_price,
                            COALESCE(sum(t.quantity_available), 0)::integer AS tickets_left
                       FROM ticket_type t WHERE t.event_id = e.id AND t.is_active) tp ON TRUE
 WHERE e.status = 'published' AND e.deleted_at IS NULL AND e.end_at > now();
COMMENT ON VIEW v_event_catalog IS 'Каталог афиши: опубликованные предстоящие мероприятия с площадкой, городом, ценами и остатком билетов';

CREATE VIEW v_event_trash AS
SELECT e.id, e.title, e.status, e.start_at, e.deleted_at, e.deleted_by, u.login AS deleted_by_login, e.organizer_id
  FROM event e LEFT JOIN user_account u ON u.id = e.deleted_by
 WHERE e.deleted_at IS NOT NULL;
COMMENT ON VIEW v_event_trash IS 'Корзина мероприятий (мягко удалённые) с указанием, кто удалил';

CREATE VIEW v_order_summary AS
SELECT o.id, o.order_number, o.user_id, u.login AS user_login, o.status, o.total_amount, o.payment_method,
       o.created_at, o.paid_at, o.expires_at, o.cancel_reason,
       min(e.id) AS event_id, min(e.title) AS event_title, min(e.start_at) AS event_start_at,
       sum(oi.quantity)::integer AS tickets_count
  FROM order_header o
  JOIN user_account u ON u.id = o.user_id
  JOIN order_item oi ON oi.order_id = o.id
  JOIN ticket_type tt ON tt.id = oi.ticket_type_id
  JOIN event e ON e.id = tt.event_id
 GROUP BY o.id, u.login;
COMMENT ON VIEW v_order_summary IS 'Заказы с покупателем, мероприятием и числом билетов (список «Мои заказы»)';

CREATE VIEW v_user_ticket AS
SELECT t.id AS ticket_id, t.ticket_code, t.status AS ticket_status, t.seat_label, t.holder_name, t.issued_at, t.used_at,
       o.id AS order_id, o.order_number, o.user_id, tt.name AS ticket_type_name, oi.unit_price,
       e.id AS event_id, e.title AS event_title, e.start_at, v.name AS venue_name, v.address AS venue_address
  FROM ticket t
  JOIN order_item oi ON oi.id = t.order_item_id
  JOIN order_header o ON o.id = oi.order_id
  JOIN ticket_type tt ON tt.id = oi.ticket_type_id
  JOIN event e ON e.id = tt.event_id
  JOIN venue v ON v.id = e.venue_id;
COMMENT ON VIEW v_user_ticket IS 'Билеты пользователя с данными мероприятия и площадки (раздел «Мои билеты»)';

CREATE VIEW v_review_queue AS
SELECT r.id, r.rating, r.content, r.created_at, r.user_id, u.login AS author_login, r.event_id, e.title AS event_title
  FROM review r JOIN user_account u ON u.id = r.user_id JOIN event e ON e.id = r.event_id
 WHERE r.status = 'pending' AND r.deleted_at IS NULL;
COMMENT ON VIEW v_review_queue IS 'Очередь модерации: отзывы в статусе pending';

CREATE VIEW v_event_sales AS
SELECT e.id AS event_id, e.title, tt.id AS ticket_type_id, tt.name AS ticket_type_name, tt.price,
       tt.quantity_total, tt.quantity_available,
       COALESCE(s.sold, 0)::integer AS sold, COALESCE(s.revenue, 0)::numeric(12,2) AS revenue,
       COALESCE(s.reserved, 0)::integer AS reserved
  FROM event e
  JOIN ticket_type tt ON tt.event_id = e.id
  LEFT JOIN LATERAL (
        SELECT sum(oi.quantity) FILTER (WHERE o.status IN ('paid', 'completed')) AS sold,
               sum(oi.quantity * oi.unit_price) FILTER (WHERE o.status IN ('paid', 'completed')) AS revenue,
               sum(oi.quantity) FILTER (WHERE o.status = 'new') AS reserved
          FROM order_item oi JOIN order_header o ON o.id = oi.order_id WHERE oi.ticket_type_id = tt.id) s ON TRUE;
COMMENT ON VIEW v_event_sales IS 'Продажи по типам билетов: продано, зарезервировано, выручка (экран «Продажи по мероприятию»)';

CREATE VIEW v_venue_rating AS
SELECT v.id AS venue_id, v.name AS venue_name,
       round(sum(e.rating_avg * e.rating_count) / NULLIF(sum(e.rating_count), 0), 2) AS rating_avg,
       COALESCE(sum(e.rating_count), 0)::integer AS reviews_count
  FROM venue v LEFT JOIN event e ON e.venue_id = v.id AND e.deleted_at IS NULL AND e.rating_count > 0
 WHERE v.deleted_at IS NULL
 GROUP BY v.id, v.name;
COMMENT ON VIEW v_venue_rating IS 'Рейтинг площадки как средневзвешенный по отзывам её мероприятий';

CREATE VIEW v_api_cache_stats AS
SELECT s.id AS api_source_id, s.code, s.name,
       count(c.id)::integer AS entries,
       count(c.id) FILTER (WHERE c.status = 'ok' AND c.expires_at > now())::integer AS fresh,
       count(c.id) FILTER (WHERE c.status = 'ok' AND c.expires_at <= now())::integer AS stale,
       count(c.id) FILTER (WHERE c.status = 'error')::integer AS errors,
       count(c.id) FILTER (WHERE c.status = 'invalidated')::integer AS invalidated,
       COALESCE(sum(c.size_bytes), 0)::bigint AS size_bytes,
       max(c.fetched_at) AS last_fetched_at, s.cache_ttl_sec
  FROM api_source s LEFT JOIN api_cache c ON c.api_source_id = s.id
 GROUP BY s.id;
COMMENT ON VIEW v_api_cache_stats IS 'Состояние кеша по источникам API: записи, актуальные, устаревшие, ошибки, размер';

CREATE VIEW v_audit_view AS
SELECT a.id, a.created_at, a.user_id, u.login AS user_login, a.action, a.entity_type, a.entity_id, a.severity,
       a.old_values, a.new_values, a.ip_address
  FROM audit_log a LEFT JOIN user_account u ON u.id = a.user_id;
COMMENT ON VIEW v_audit_view IS 'Журнал аудита с логином автора (экран администратора)';

CREATE VIEW v_admin_dashboard AS
SELECT u.total::integer AS users_total,
       u.blocked::integer AS users_blocked,
       e.total::integer AS events_total,
       e.published::integer AS events_published,
       (SELECT count(*) FROM order_header WHERE created_at > now() - interval '1 day')::integer AS orders_24h,
       (SELECT COALESCE(sum(total_amount), 0) FROM order_header
         WHERE status IN ('paid', 'completed') AND paid_at > now() - interval '1 day')::numeric(12,2) AS revenue_24h,
       (SELECT count(*) FROM review WHERE status = 'pending' AND deleted_at IS NULL)::integer AS reviews_pending,
       (SELECT count(*) FROM api_request_log WHERE created_at > now() - interval '1 day' AND error_message IS NOT NULL)::integer AS api_errors_24h,
       (SELECT count(*) FROM api_cache)::integer AS cache_entries,
       (SELECT count(*) FROM import_job WHERE status = 'failed' AND created_at > now() - interval '7 days')::integer AS import_failed_7d,
       (SELECT count(*) FROM sync_operation WHERE status IN ('pending', 'conflict', 'failed'))::integer AS sync_open
  FROM (SELECT count(*) AS total, count(*) FILTER (WHERE NOT is_active) AS blocked
          FROM user_account WHERE deleted_at IS NULL) u,
       (SELECT count(*) AS total, count(*) FILTER (WHERE status = 'published') AS published
          FROM event WHERE deleted_at IS NULL) e;
COMMENT ON VIEW v_admin_dashboard IS 'Счётчики для дашборда администратора (одна строка)';
