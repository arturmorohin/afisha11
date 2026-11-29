-- Афиша 11 · миграция V011 «other_category» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Категория по умолчанию для импорта и неизвестных внешних категорий.
-- ID создаётся последовательностью: на существующих базах у другой категории он может быть занят.
-- Существующую запись с кодом other не переименовываем и не заменяем.
DO $migration$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM category WHERE slug = 'other') THEN
        IF EXISTS (SELECT 1 FROM category WHERE name = 'Другое') THEN
            RAISE EXCEPTION 'Категория «Другое» уже существует с другим кодом; согласуйте её код перед миграцией V011';
        END IF;
        -- Как и в V010, установка справочных данных не создаёт пользовательский аудит.
        ALTER TABLE category DISABLE TRIGGER USER;
        INSERT INTO category (name, slug, external_slug, description, sort_order)
        VALUES ('Другое', 'other', NULL, 'Мероприятия без подходящей категории', 120);
        ALTER TABLE category ENABLE TRIGGER USER;
    END IF;
END
$migration$;
