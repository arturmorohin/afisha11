-- ============================================================================================
-- Афиша 11 · нагрузочные данные (≈100 000 мероприятий, 20 000 пользователей, ≈130 000 заказов)
-- Для проверки требования SRS 2.9 (запросы по 100 000+ записей ≤ 200 мс). Выполнять суперпользователем
-- в ОТДЕЛЬНОЙ базе поверх демо-данных (НЕ в рабочей базе!):  psql -U postgres -d afisha11_perf -f perf/bulk_seed.sql
-- ============================================================================================
\set ON_ERROR_STOP on
\timing on
BEGIN;
SET search_path = afisha, public;
SET synchronous_commit = off;
SET maintenance_work_mem = '256MB';

DO $do$ DECLARE r record; BEGIN
  FOR r IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'afisha' AND c.relkind = 'r' LOOP
    EXECUTE format('ALTER TABLE afisha.%I DISABLE TRIGGER USER', r.relname);
  END LOOP;
END $do$;

-- пользователи: 200 организаторов + 19 800 покупателей
INSERT INTO user_account (id, role_id, city_id, login, email, password_hash, full_name, birth_date, created_at)
SELECT 1000 + g, CASE WHEN g <= 200 THEN 3 ELSE 2 END, 1 + (g % 5), 'bulk_user_' || g, 'bulk' || g || '@example.com',
       '$argon2id$v=19$m=65536,t=3,p=4$bulk$bulkbulkbulkbulk', 'Пользователь ' || g,
       date '1970-01-01' + (g * 37 % 12000), now() - (g % 400) * interval '1 day'
  FROM generate_series(1, 20000) g;

INSERT INTO venue (id, city_id, name, address, latitude, longitude, capacity, is_ready, created_at)
SELECT 1000 + g, 1 + (g % 5), 'Площадка ' || g, 'ул. Тестовая, ' || g, 55 + (g % 100) / 100.0, 37 + (g % 100) / 100.0,
       100 + (g % 50) * 100, TRUE, now() - interval '200 days'
  FROM generate_series(1, 300) g;

-- мероприятия: начало от -120 до +240 суток от текущего момента
INSERT INTO event (id, organizer_id, venue_id, category_id, title, description, start_at, end_at, age_limit, status,
                   views_count, published_at, created_at, deleted_at)
SELECT 1000 + g, 1000 + 1 + (g % 200), 1000 + 1 + (g % 300), 1 + (g % 8),
       (ARRAY['Концерт', 'Спектакль', 'Лекция', 'Матч', 'Выставка', 'Фестиваль', 'Стендап', 'Кинопоказ'])[1 + (g % 8)] || ' №' || g,
       'Описание тестового мероприятия номер ' || g || ' для проверки полнотекстового поиска и производительности запросов',
       s.start_at, s.start_at + interval '3 hours', (ARRAY[0, 6, 12, 16, 18])[1 + (g % 5)],
       (CASE WHEN s.start_at + interval '3 hours' < now() THEN 'finished'
             WHEN g % 20 = 0 THEN 'draft' WHEN g % 33 = 0 THEN 'cancelled' ELSE 'published' END)::event_status,
       (g * 7) % 1000, s.start_at - interval '30 days', s.start_at - interval '40 days',
       CASE WHEN g % 50 = 0 THEN now() - interval '3 days' END
  FROM generate_series(1, 100000) g
 CROSS JOIN LATERAL (SELECT now() - interval '120 days' + ((g::bigint * 2654435761) % 518400) * interval '1 minute' AS start_at) s;

INSERT INTO event_interest (event_id, interest_id)
SELECT 1000 + g, 1 + (g % 16) FROM generate_series(1, 100000) g
UNION ALL SELECT 1000 + g, 1 + ((g + 5) % 16) FROM generate_series(1, 100000) g;

INSERT INTO user_interest (user_id, interest_id, weight)
SELECT 1000 + u, 1 + ((u + k) % 16), 1 + ((u + k) % 5) FROM generate_series(1, 20000) u, unnest(ARRAY[0, 3, 7]) k;

INSERT INTO ticket_type (id, event_id, name, price, quantity_total, quantity_available)
SELECT 1000 + 2 * g - 1, 1000 + g, 'Стандарт', 500 + (g % 40) * 100, 500, 500 FROM generate_series(1, 100000) g
UNION ALL SELECT 1000 + 2 * g, 1000 + g, 'VIP', 2000 + (g % 40) * 100, 50, 50 FROM generate_series(1, 100000) g;

-- заказы: только на опубликованные и завершённые мероприятия
CREATE TEMP TABLE bulk_orders AS
SELECT row_number() OVER () AS n, s.g, s.tt_id, s.user_id, s.qty, tt.price, e.status AS ev_status, e.start_at, e.id AS event_id
  FROM (SELECT g, 1000 + 1 + (g::bigint * 7919 % 200000)::int AS tt_id, 1000 + 201 + (g::bigint * 104729 % 19800)::int AS user_id, 1 + (g % 4) AS qty
          FROM generate_series(1, 150000) g) s
  JOIN ticket_type tt ON tt.id = s.tt_id JOIN event e ON e.id = tt.event_id
 WHERE e.status IN ('published', 'finished') AND e.deleted_at IS NULL;

INSERT INTO order_header (id, order_number, user_id, status, total_amount, payment_method, created_at, paid_at, completed_at)
SELECT 10000 + n, 'A11-' || (200000 + n), user_id,
       CASE WHEN ev_status = 'finished' THEN 'completed' ELSE 'paid' END::order_status,
       price * qty, (ARRAY['card', 'sbp', 'wallet'])[1 + (n % 3)],
       least(start_at - interval '5 days', now() - interval '1 hour'),
       least(start_at - interval '5 days', now() - interval '1 hour') + interval '3 minutes',
       CASE WHEN ev_status = 'finished' THEN start_at + interval '4 hours' END
  FROM bulk_orders;
INSERT INTO order_item (id, order_id, ticket_type_id, quantity, unit_price)
SELECT 10000 + n, 10000 + n, tt_id, qty, price FROM bulk_orders;
INSERT INTO ticket (order_item_id, ticket_code, holder_name, status, issued_at, used_at)
SELECT 10000 + b.n, upper(substr(md5('B' || b.n || '-' || q), 1, 16)), 'Покупатель',
       (CASE WHEN b.ev_status = 'finished' THEN 'used' ELSE 'valid' END)::ticket_status,
       least(b.start_at - interval '5 days', now() - interval '1 hour'),
       CASE WHEN b.ev_status = 'finished' THEN b.start_at END
  FROM bulk_orders b CROSS JOIN LATERAL generate_series(1, b.qty) q;

UPDATE ticket_type tt SET quantity_available = tt.quantity_total - s.sold
  FROM (SELECT oi.ticket_type_id, sum(oi.quantity)::int AS sold FROM order_item oi GROUP BY 1) s WHERE s.ticket_type_id = tt.id;

-- отзывы на завершённые мероприятия (по одному на пару пользователь-мероприятие)
INSERT INTO review (user_id, event_id, rating, content, status, moderated_by, moderated_at, reject_reason, created_at)
SELECT DISTINCT ON (b.user_id, b.event_id) b.user_id, b.event_id, 1 + (b.n % 5),
       'Тестовый отзыв номер ' || b.n || ': впечатления от мероприятия и организации.',
       (CASE WHEN b.n % 20 = 0 THEN 'rejected' WHEN b.n % 7 = 0 THEN 'pending' ELSE 'approved' END)::review_status,
       CASE WHEN b.n % 7 <> 0 THEN 4 END, CASE WHEN b.n % 7 <> 0 THEN b.start_at + interval '1 day' END,
       CASE WHEN b.n % 20 = 0 THEN 'Нарушение правил' END, b.start_at + interval '5 hours'
  FROM bulk_orders b WHERE b.ev_status = 'finished' AND b.n % 3 = 0
 ORDER BY b.user_id, b.event_id;
UPDATE event e SET rating_avg = s.a, rating_count = s.c
  FROM (SELECT event_id, round(avg(rating)::numeric, 2) AS a, count(*)::int AS c FROM review
         WHERE status = 'approved' AND deleted_at IS NULL GROUP BY event_id) s WHERE s.event_id = e.id;

INSERT INTO favorite (user_id, event_id)
SELECT DISTINCT 1000 + 201 + (g::bigint * 31 % 19800)::int, 1000 + 1 + (g::bigint * 7919 % 100000)::int FROM generate_series(1, 100000) g
ON CONFLICT DO NOTHING;
INSERT INTO subscription (user_id, category_id)
SELECT 1000 + u, 1 + ((u + k) % 8) FROM generate_series(1, 20000) u, unnest(ARRAY[0, 3]) k ON CONFLICT DO NOTHING;
INSERT INTO notification (user_id, notification_type, title, event_id, is_read, created_at, read_at)
SELECT 1000 + 201 + (g::bigint * 17 % 19800)::int, 'new_event', 'Новое мероприятие №' || g, 1000 + 1 + (g::bigint * 13 % 100000)::int,
       g % 3 = 0, now() - (g % 90) * interval '1 day', CASE WHEN g % 3 = 0 THEN now() - (g % 90) * interval '1 day' + interval '1 hour' END
  FROM generate_series(1, 200000) g;
INSERT INTO audit_log (user_id, action, entity_type, entity_id, severity, new_values, created_at)
SELECT 1000 + 1 + (g % 200), (ARRAY['update', 'insert', 'status_change', 'login'])[1 + (g % 4)], 'event', 1000 + 1 + (g % 100000), 'info',
       '{"title": "тест"}', now() - (g % 180) * interval '1 day' - (g % 1440) * interval '1 minute'
  FROM generate_series(1, 200000) g;
INSERT INTO api_cache (api_source_id, cache_key, request_url, response_body, http_status, status, fetched_at, expires_at)
SELECT 1 + (g % 3), md5('bulk' || g) || md5('x' || g), 'https://kudago.com/public-api/v1.4/events/?page=' || g, jsonb_build_object('page', g), 200, 'ok',
       now() - (g % 50) * interval '1 hour', now() - (g % 50) * interval '1 hour' + (1 + g % 48) * interval '1 hour' FROM generate_series(1, 5000) g;
INSERT INTO api_request_log (api_source_id, request_url, http_status, duration_ms, from_cache, error_message, created_at)
SELECT 1 + (g % 3), 'https://kudago.com/public-api/v1.4/events/?page=' || (g % 500), CASE WHEN g % 40 = 0 THEN 503 ELSE 200 END,
       50 + (g % 900), g % 5 = 0, CASE WHEN g % 40 = 0 THEN 'HTTP 503' END, now() - (g % 30) * interval '1 day' - (g % 86400) * interval '1 second'
  FROM generate_series(1, 100000) g;

DO $do$ DECLARE r record; BEGIN
  FOR r IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'afisha' AND c.relkind = 'r' AND c.relname <> 'schema_migration'
              AND EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'id' AND a.attidentity <> '') LOOP
    EXECUTE format('SELECT setval(pg_get_serial_sequence(%L, ''id''), COALESCE((SELECT max(id) FROM afisha.%I), 1), TRUE)', 'afisha.' || r.relname, r.relname);
  END LOOP;
  PERFORM setval('afisha.order_number_seq', 400000, TRUE);
  FOR r IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'afisha' AND c.relkind = 'r' LOOP
    EXECUTE format('ALTER TABLE afisha.%I ENABLE TRIGGER USER', r.relname);
  END LOOP;
END $do$;
COMMIT;
ANALYZE;
SELECT 'events' AS t, count(*) FROM event UNION ALL SELECT 'users', count(*) FROM user_account UNION ALL SELECT 'orders', count(*) FROM order_header
UNION ALL SELECT 'tickets', count(*) FROM ticket UNION ALL SELECT 'reviews', count(*) FROM review UNION ALL SELECT 'audit_log', count(*) FROM audit_log
UNION ALL SELECT 'notifications', count(*) FROM notification;
