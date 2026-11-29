-- Проверка V011 на расходной чистой базе, установленной через install.sql -v no_seed=1.
-- Все изменения откатываются. Запуск: psql -v ON_ERROR_STOP=1 -d afisha11 -f tests/v011_other_category_test.sql
\set ON_ERROR_STOP on
SET search_path = afisha, public;
BEGIN;

DO $test$
BEGIN
    IF (SELECT count(*) FROM category WHERE slug = 'other') <> 1 THEN
        RAISE EXCEPTION 'V011: категория other должна существовать ровно один раз';
    END IF;
END
$test$;

-- Откат не должен удалять существующую категорию, в том числе используемую данными.
UPDATE category SET name = 'Проверочная категория V011' WHERE slug = 'other';
INSERT INTO interest (category_id, name, slug)
SELECT id, 'Проверочный интерес V011', 'v011-test-interest' FROM category WHERE slug = 'other';
\ir ../out/migrations/V011__other_category.down.sql
\ir ../out/migrations/V011__other_category.up.sql
DO $test$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM category c JOIN interest i ON i.category_id = c.id
                    WHERE c.slug = 'other' AND c.name = 'Проверочная категория V011' AND i.slug = 'v011-test-interest') THEN
        RAISE EXCEPTION 'V011: откат/up должны сохранять существующую категорию и ссылки';
    END IF;
END
$test$;

-- Если категории нет, up добавляет её; повторный up не создаёт дублей.
DELETE FROM interest WHERE slug = 'v011-test-interest';
DELETE FROM category WHERE slug = 'other';
\ir ../out/migrations/V011__other_category.up.sql
\ir ../out/migrations/V011__other_category.up.sql
DO $test$
BEGIN
    IF (SELECT count(*) FROM category WHERE slug = 'other' AND name = 'Другое') <> 1 THEN
        RAISE EXCEPTION 'V011: up должен создавать ровно одну категорию other';
    END IF;
END
$test$;
ROLLBACK;
\echo '=== V011: ДАННЫЕ И ПОВТОРНОЕ ПРИМЕНЕНИЕ ПРОВЕРЕНЫ ==='
