-- ============================================================================================
-- Афиша 11 · EXPLAIN ANALYZE ключевых запросов на нагрузочной базе (≈100 000 мероприятий)
-- Запуск: psql -U postgres -d afisha11_perf -f perf/explain_analyze.sql > perf/explain_results.txt
-- Цель SRS 2.9: каждый запрос ≤ 200 мс.  Каждый запрос выполняется дважды (холодный/тёплый кэш), показан второй.
-- ============================================================================================
SET search_path = afisha, public;
\pset pager off
\timing off
SET jit = off;

\echo '=== Q1. Каталог: фильтр (город, категория, дата) + сортировка по дате + пагинация ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, title, start_at, venue_name, min_price, rating_avg FROM v_event_catalog
 WHERE city_id = 1 AND category_id = 2 AND start_at >= now() ORDER BY start_at LIMIT 20 OFFSET 40;

\echo '=== Q2. Каталог: сортировка по рейтингу, без фильтров, первая страница ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, title, start_at, rating_avg, min_price FROM v_event_catalog WHERE start_at >= now()
 ORDER BY rating_avg DESC, rating_count DESC LIMIT 20;

\echo '=== Q3. Полнотекстовый поиск по названию и описанию ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, title, start_at FROM v_event_catalog
 WHERE search_vector @@ plainto_tsquery('russian', 'концерт тестового') ORDER BY start_at LIMIT 20;

\echo '=== Q3b. Полнотекстовый поиск по редкому слову (GIN-индекс) ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, title, start_at FROM v_event_catalog
 WHERE search_vector @@ plainto_tsquery('russian', 'фестиваль 77777') ORDER BY start_at LIMIT 20;

\echo '=== Q4. Нечёткий поиск по названию (триграммы, опечатка) ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, title, similarity(title, 'Концерд №12345') AS sim FROM event
 WHERE deleted_at IS NULL AND title % 'Концерд №12345' ORDER BY sim DESC LIMIT 10;

\echo '=== Q5. Мои заказы (история, пагинация) ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT * FROM v_order_summary WHERE user_id = 5000 ORDER BY created_at DESC LIMIT 20;

\echo '=== Q6. Мои билеты ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT * FROM v_user_ticket WHERE user_id = 5000 ORDER BY start_at DESC LIMIT 20;

\echo '=== Q7. Персональные рекомендации (функция fn_recommend_events) ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT * FROM fn_recommend_events(5000, 20);

\echo '=== Q8. Лента уведомлений пользователя (непрочитанные) ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, title, created_at FROM notification WHERE user_id = 5000 AND NOT is_read ORDER BY created_at DESC LIMIT 20;

\echo '=== Q9. Кэш внешних API: поиск актуальной записи по ключу ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT response_body, fetched_at, expires_at FROM api_cache
 WHERE api_source_id = 2 AND cache_key = md5('bulk77') || md5('x77') AND expires_at > now();

\echo '=== Q10. Журнал аудита: фильтр по действию и периоду, постранично ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, created_at, user_id, action, entity_type, entity_id FROM audit_log
 WHERE action = 'status_change' AND created_at >= now() - interval '7 days' ORDER BY created_at DESC LIMIT 50;

\echo '=== Q11. Панель администратора: сводка ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT * FROM v_admin_dashboard;

\echo '=== Q12. Отчёт по продажам мероприятий организатора ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT * FROM v_event_sales WHERE event_id IN (SELECT id FROM event WHERE organizer_id = 1050) ORDER BY revenue DESC NULLS LAST LIMIT 20;

\echo '=== Q13. Очередь модерации отзывов ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT * FROM v_review_queue LIMIT 50;
