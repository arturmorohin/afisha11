-- Независимое воспроизведение для PostgreSQL 15.20. Не использует схему проекта.
-- Только временные таблицы, транзакция всегда откатывается. Запуск:
-- psql -X -v ON_ERROR_STOP=1 -d postgres -f db/tests/pg15_attver_independent.sql
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path=pg_temp,pg_catalog;
CREATE TEMP TABLE attver_repro (
  id integer PRIMARY KEY,
  title varchar(200) NOT NULL,
  search_vector tsvector GENERATED ALWAYS AS
      (to_tsvector('simple'::regconfig, coalesce(title::text, ''))) STORED
);
ALTER TABLE attver_repro ALTER COLUMN search_vector SET (n_distinct=0.5, n_distinct_inherited=0.25);
CREATE INDEX attver_repro_gin ON attver_repro USING gin(search_vector);
INSERT INTO attver_repro(id,title) VALUES (1,'alpha beta'),(2,'beta gamma'),(3,'delta');

CREATE TEMP TABLE before_repro AS
SELECT a.attoptions, pg_get_expr(d.adbin,d.adrelid) AS generated_expression,
       pg_get_indexdef('attver_repro_gin'::regclass) AS index_definition,
       (SELECT array_agg(search_vector::text ORDER BY id) FROM attver_repro) AS vectors,
       (SELECT array_agg(id ORDER BY id) FROM attver_repro WHERE search_vector @@ to_tsquery('simple','beta')) AS hits
FROM pg_attribute a JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
WHERE a.attrelid='attver_repro'::regclass AND a.attname='search_vector' AND NOT a.attisdropped;

-- Как в проблемном действии: зависимый индекс и generated-столбец удаляются,
-- тип исходного столбца изменяется, затем оба объекта создаются заново.
DROP INDEX attver_repro_gin;
ALTER TABLE attver_repro DROP COLUMN search_vector;
ALTER TABLE attver_repro ALTER COLUMN title TYPE text;
ALTER TABLE attver_repro ADD COLUMN search_vector tsvector GENERATED ALWAYS AS
    (to_tsvector('simple'::regconfig, coalesce(title::text, ''))) STORED;
ALTER TABLE attver_repro ALTER COLUMN search_vector SET (n_distinct=0.5, n_distinct_inherited=0.25);
CREATE INDEX attver_repro_gin ON attver_repro USING gin(search_vector);

CREATE TEMP TABLE after_repro AS
SELECT a.attoptions, pg_get_expr(d.adbin,d.adrelid) AS generated_expression,
       pg_get_indexdef('attver_repro_gin'::regclass) AS index_definition,
       (SELECT array_agg(search_vector::text ORDER BY id) FROM attver_repro) AS vectors,
       (SELECT array_agg(id ORDER BY id) FROM attver_repro WHERE search_vector @@ to_tsquery('simple','beta')) AS hits
FROM pg_attribute a JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
WHERE a.attrelid='attver_repro'::regclass AND a.attname='search_vector' AND NOT a.attisdropped;

-- Попытка назначить зарезервированный ключ через DDL: PostgreSQL должен её игнорировать,
-- не меняя версии и пользовательские параметры. Не изменяем каталоги напрямую.
ALTER TABLE attver_repro ALTER COLUMN search_vector SET (pg_attver='1');

DO $test$
DECLARE
  b before_repro%ROWTYPE; a after_repro%ROWTYPE;
  b_user text[]; a_user text[]; b_internal text[]; a_internal text[];
  current_options text[]; plan json;
BEGIN
  SELECT * INTO STRICT b FROM before_repro;
  SELECT * INTO STRICT a FROM after_repro;
  SELECT array_agg(x ORDER BY x) INTO b_user FROM unnest(b.attoptions) x WHERE split_part(x,'=',1) <> 'pg_attver';
  SELECT array_agg(x ORDER BY x) INTO a_user FROM unnest(a.attoptions) x WHERE split_part(x,'=',1) <> 'pg_attver';
  SELECT array_agg(x ORDER BY x) INTO b_internal FROM unnest(b.attoptions) x WHERE split_part(x,'=',1) = 'pg_attver';
  SELECT array_agg(x ORDER BY x) INTO a_internal FROM unnest(a.attoptions) x WHERE split_part(x,'=',1) = 'pg_attver';
  SELECT attoptions INTO STRICT current_options FROM pg_attribute
    WHERE attrelid='attver_repro'::regclass AND attname='search_vector' AND NOT attisdropped;
  IF b.attoptions IS NOT DISTINCT FROM a.attoptions THEN RAISE EXCEPTION 'Отрицательный контроль: полные attoptions совпали'; END IF;
  IF b_internal IS NULL OR cardinality(b_internal) <> 1 OR a_internal IS NULL OR cardinality(a_internal) <> 1
     OR b_internal IS NOT DISTINCT FROM a_internal THEN RAISE EXCEPTION 'Нет разных одиночных pg_attver до и после'; END IF;
  IF b_user IS DISTINCT FROM ARRAY['n_distinct=0.5','n_distinct_inherited=0.25']::text[]
     OR a_user IS DISTINCT FROM b_user THEN RAISE EXCEPTION 'Пользовательские или другие опции отличаются'; END IF;
  IF current_options IS DISTINCT FROM a.attoptions THEN RAISE EXCEPTION 'Попытка выставить зарезервированный pg_attver изменила опции'; END IF;
  IF b.generated_expression IS DISTINCT FROM a.generated_expression THEN RAISE EXCEPTION 'Выражения generated отличаются'; END IF;
  IF b.index_definition IS DISTINCT FROM a.index_definition THEN RAISE EXCEPTION 'Определения индекса отличаются'; END IF;
  IF b.vectors IS DISTINCT FROM a.vectors OR b.hits IS DISTINCT FROM ARRAY[1,2]::integer[] OR a.hits IS DISTINCT FROM b.hits
    THEN RAISE EXCEPTION 'Вычисленные данные или FTS отличаются'; END IF;
  PERFORM set_config('enable_seqscan','off',true);
  EXECUTE 'EXPLAIN (FORMAT JSON, COSTS OFF) SELECT id FROM attver_repro WHERE search_vector @@ to_tsquery(''simple'',''beta'')' INTO plan;
  IF plan::text NOT LIKE '%attver_repro_gin%' THEN RAISE EXCEPTION 'GIN не участвует в тестовом плане'; END IF;
  RAISE NOTICE 'BEFORE_ATTOPTIONS=%',b.attoptions;
  RAISE NOTICE 'AFTER_ATTOPTIONS=%',a.attoptions;
  RAISE NOTICE 'USER_OPTIONS_EQUAL=PASS; INTERNAL_PG_ATTVER_CHANGED=PASS; RESERVED_SET_IGNORED=PASS';
  RAISE NOTICE 'GENERATED_EXPRESSION_EQUAL=PASS; VECTOR_VALUES_EQUAL=PASS; FTS_HITS=PASS; INDEX_DEFINITION_AND_PLAN=PASS';
END
$test$;
ROLLBACK;
\echo PG15_ATTVERSION_INDEPENDENT=PASS
