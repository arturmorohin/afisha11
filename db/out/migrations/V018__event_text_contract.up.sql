-- Афиша 11 · миграция V018 «event_text_contract» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- Действует на весь UPDATE/INSERT, в том числе в обход API. Данные не исправляются.
-- ВНЕ-07: источник публикует внешние события; текст источника может быть короче
-- или отсутствовать. Остальные CHECK/FK к внешним событиям по-прежнему применяются.
-- Один DO — атомарен также при выполнении psql без внешнего BEGIN.
DO $migration$
DECLARE bad_title bigint; bad_description bigint; bad_external_title bigint;
BEGIN
    -- Блокировка исключает запись между предварительной проверкой и ADD CONSTRAINT.
    LOCK TABLE event IN ACCESS EXCLUSIVE MODE;
    -- Точный набор символов Python str.strip() для Python 3.11/3.13: U+0009..000D,
    -- U+001C..001F, U+0020, U+0085, U+00A0, U+1680, U+2000..200A,
    -- U+2028..2029, U+202F, U+205F, U+3000. Не нормализует сохранённую строку.
    EXECUTE $ddl$
        CREATE FUNCTION fn_event_strip(p_text text) RETURNS text
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $body$
            SELECT btrim(p_text, U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000')
        $body$
    $ddl$;
    SELECT count(*) FILTER (WHERE api_source_id IS NULL AND char_length(fn_event_strip(title)) NOT BETWEEN 5 AND 120),
           count(*) FILTER (WHERE api_source_id IS NULL AND
               ((description IS NULL AND status <> 'draft') OR
                (description IS NOT NULL AND char_length(fn_event_strip(description)) NOT BETWEEN 20 AND 5000))),
           count(*) FILTER (WHERE api_source_id IS NOT NULL AND char_length(fn_event_strip(title)) NOT BETWEEN 1 AND 200)
      INTO bad_title, bad_description, bad_external_title FROM event;
    IF bad_title + bad_description + bad_external_title > 0 THEN
        RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = format(
          'V018: несовместимые события: локальное название=%s, локальное описание/статус=%s, внешнее название=%s. Данные не изменены; исправьте записи владельцем до повторной миграции.',
          bad_title, bad_description, bad_external_title);
    END IF;
    -- Вспомогательная функция сохраняет DDL зависимостей для обратной миграции.
    EXECUTE $helper$
CREATE FUNCTION fn_v018_change_title_type(target text) RETURNS void LANGUAGE plpgsql AS $fn$
DECLARE
    r record; a record; q text; opts text; grantee text;
    vec_expr text; vec_comment text; vec_acl aclitem[]; vec_stats integer; vec_storage "char"; vec_compression "char"; vec_options text[]; restored_options text[]; vec_notnull boolean; idx_def text; idx_comment text;
    vec_num smallint; title_num smallint; saved_expr jsonb; new_expr text;
    expected_views text[] := ARRAY['v_event_catalog','v_event_sales','v_event_trash','v_order_summary','v_review_queue','v_user_ticket'];
    expected_triggers text[] := ARRAY['trg_event_audit','trg_event_set_updated_at'];
BEGIN
    IF target NOT IN ('text', 'character varying(200)') THEN RAISE EXCEPTION 'V018: недопустимый тип'; END IF;
    LOCK TABLE event IN ACCESS EXCLUSIVE MODE;
    -- PostgreSQL может молча отбросить конечные пробелы при преобразовании в varchar(200).
    -- Проверка до DDL защищает и БД с изменённым/отсутствующим ограничением.
    IF target = 'character varying(200)' AND EXISTS (SELECT 1 FROM event WHERE char_length(title)>200)
    THEN RAISE EXCEPTION 'V018: откат невозможен: длина title превышает 200 символов; данные не изменены'; END IF;
    SELECT attnum INTO vec_num FROM pg_attribute WHERE attrelid='afisha.event'::regclass AND attname='search_vector' AND NOT attisdropped;
    SELECT attnum INTO title_num FROM pg_attribute WHERE attrelid='afisha.event'::regclass AND attname='title' AND NOT attisdropped;
    SELECT pg_get_expr(d.adbin,d.adrelid), col_description(d.adrelid,d.adnum),
           col.attacl,col.attstattarget,col.attstorage,col.attcompression,col.attoptions,col.attnotnull
      INTO vec_expr,vec_comment,vec_acl,vec_stats,vec_storage,vec_compression,vec_options,vec_notnull
      FROM pg_attribute col JOIN pg_attrdef d ON d.adrelid=col.attrelid AND d.adnum=col.attnum
     WHERE col.attrelid='afisha.event'::regclass AND col.attnum=vec_num
       AND col.atttypid='pg_catalog.tsvector'::regtype AND col.attgenerated='s';
    -- PostgreSQL хранит зарезервированную внутреннюю версию как pg_attver=<uint>.
    -- Только этот точный ключ исключается; неизвестные и пользовательские опции сохраняются.
    IF (SELECT count(*) FROM unnest(vec_options) x WHERE split_part(x,'=',1)='pg_attver') > 1
       OR EXISTS (SELECT 1 FROM unnest(vec_options) x WHERE split_part(x,'=',1)='pg_attver'
                     AND CASE WHEN x ~ '^pg_attver=[0-9]+$'
                              THEN substring(x FROM 11)::numeric > 18446744073709551615
                              ELSE true END)
    THEN RAISE EXCEPTION 'V018: некорректная внутренняя версия атрибута'; END IF;
    SELECT array_agg(x ORDER BY n) INTO vec_options
      FROM unnest(vec_options) WITH ORDINALITY AS o(x,n) WHERE split_part(x,'=',1) <> 'pg_attver';
    IF vec_expr IS NULL OR EXISTS (SELECT 1 FROM aclexplode(vec_acl) x
        WHERE x.grantor <> (SELECT relowner FROM pg_class WHERE oid='afisha.event'::regclass)) THEN
        RAISE EXCEPTION 'V018: нестандартный search_vector или grantor прав';
    END IF;
    IF target = 'text' THEN
        -- Только штатное выражение: произвольный пользовательский SQL мог бы при
        -- повторном разборе после изменения типа выбрать другую перегрузку функции.
        CREATE TEMP TABLE v018_expression_reference (
            title varchar(200), description text,
            search_vector tsvector GENERATED ALWAYS AS
                (to_tsvector('russian', coalesce(title, '') || ' ' || coalesce(description, ''))) STORED
        ) ON COMMIT DROP;
        SELECT pg_get_expr(adbin,adrelid) INTO new_expr FROM pg_attrdef
         WHERE adrelid='pg_temp.v018_expression_reference'::regclass AND adnum=(
           SELECT attnum FROM pg_attribute WHERE attrelid='pg_temp.v018_expression_reference'::regclass AND attname='search_vector');
        IF vec_expr IS DISTINCT FROM new_expr THEN
            RAISE EXCEPTION 'V018: нестандартное выражение search_vector; требуется ручная проверка';
        END IF;
        DROP TABLE pg_temp.v018_expression_reference RESTRICT;
    END IF;
    IF target = 'character varying(200)' THEN
        SELECT obj_description('afisha.fn_v018_change_title_type(text)'::regprocedure,'pg_proc')::jsonb INTO saved_expr;
        IF saved_expr IS NULL OR saved_expr->>'new' IS DISTINCT FROM vec_expr OR saved_expr->>'old' IS NULL THEN
            RAISE EXCEPTION 'V018: выражение search_vector изменилось после миграции; откат остановлен';
        END IF;
        vec_expr := saved_expr->>'old';
    END IF;
    IF (SELECT count(*) FROM pg_depend d JOIN pg_class c ON c.oid=d.objid AND d.classid='pg_class'::regclass
        WHERE d.refobjid='afisha.event'::regclass AND d.refobjsubid=vec_num AND c.relkind IN ('i','I')) <> 1
       OR NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_class'::regclass AND d.objid='afisha.ft_event_search_vector'::regclass
        AND d.refobjid='afisha.event'::regclass AND d.refobjsubid=vec_num) THEN
        RAISE EXCEPTION 'V018: неизвестные индексы search_vector';
    END IF;
    SELECT pg_get_indexdef(c.oid), obj_description(c.oid,'pg_class') INTO idx_def,idx_comment
      FROM pg_class c JOIN pg_index i ON i.indexrelid=c.oid
     WHERE c.oid='afisha.ft_event_search_vector'::regclass AND i.indisvalid AND i.indisready
       AND NOT i.indisclustered AND NOT i.indisreplident
       AND NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conindid=c.oid);
    IF EXISTS (SELECT 1 FROM pg_depend WHERE refclassid='pg_class'::regclass
                AND refobjid='afisha.ft_event_search_vector'::regclass) THEN
        RAISE EXCEPTION 'V018: найдены дополнительные зависимости индекса search_vector';
    END IF;
    IF idx_def IS NULL OR EXISTS (SELECT 1 FROM pg_seclabel WHERE classoid='pg_class'::regclass AND objoid='afisha.ft_event_search_vector'::regclass) THEN RAISE EXCEPTION 'V018: нестандартный индекс search_vector'; END IF;
    -- Штатные определения: изменённые view не переинтерпретируем под новым типом.
    EXECUTE $v018ref$CREATE TEMP VIEW v018_ref_v_event_catalog AS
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
 WHERE e.status = 'published' AND e.deleted_at IS NULL AND e.end_at > now()$v018ref$;
    EXECUTE $v018ref$CREATE TEMP VIEW v018_ref_v_event_sales AS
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
          FROM order_item oi JOIN order_header o ON o.id = oi.order_id WHERE oi.ticket_type_id = tt.id) s ON TRUE$v018ref$;
    EXECUTE $v018ref$CREATE TEMP VIEW v018_ref_v_event_trash AS
SELECT e.id, e.title, e.status, e.start_at, e.deleted_at, e.deleted_by, u.login AS deleted_by_login, e.organizer_id
  FROM event e LEFT JOIN user_account u ON u.id = e.deleted_by
 WHERE e.deleted_at IS NOT NULL$v018ref$;
    EXECUTE $v018ref$CREATE TEMP VIEW v018_ref_v_order_summary AS
SELECT o.id, o.order_number, o.user_id, u.login AS user_login, o.status, o.total_amount, o.payment_method,
       o.created_at, o.paid_at, o.expires_at, o.cancel_reason,
       min(e.id) AS event_id, min(e.title) AS event_title, min(e.start_at) AS event_start_at,
       sum(oi.quantity)::integer AS tickets_count
  FROM order_header o
  JOIN user_account u ON u.id = o.user_id
  JOIN order_item oi ON oi.order_id = o.id
  JOIN ticket_type tt ON tt.id = oi.ticket_type_id
  JOIN event e ON e.id = tt.event_id
 GROUP BY o.id, u.login$v018ref$;
    EXECUTE $v018ref$CREATE TEMP VIEW v018_ref_v_review_queue AS
SELECT r.id, r.rating, r.content, r.created_at, r.user_id, u.login AS author_login, r.event_id, e.title AS event_title
  FROM review r JOIN user_account u ON u.id = r.user_id JOIN event e ON e.id = r.event_id
 WHERE r.status = 'pending' AND r.deleted_at IS NULL$v018ref$;
    EXECUTE $v018ref$CREATE TEMP VIEW v018_ref_v_user_ticket AS
SELECT t.id AS ticket_id, t.ticket_code, t.status AS ticket_status, t.seat_label, t.holder_name, t.issued_at, t.used_at,
       o.id AS order_id, o.order_number, o.user_id, tt.name AS ticket_type_name, oi.unit_price,
       e.id AS event_id, e.title AS event_title, e.start_at, v.name AS venue_name, v.address AS venue_address
  FROM ticket t
  JOIN order_item oi ON oi.id = t.order_item_id
  JOIN order_header o ON o.id = oi.order_id
  JOIN ticket_type tt ON tt.id = oi.ticket_type_id
  JOIN event e ON e.id = tt.event_id
  JOIN venue v ON v.id = e.venue_id$v018ref$;
    IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
       WHERE n.nspname='afisha' AND c.relname=ANY(expected_views) AND c.relkind='v'
         AND pg_get_viewdef(c.oid,false) IS DISTINCT FROM
             pg_get_viewdef(to_regclass('pg_temp.v018_ref_'||c.relname),false)) THEN
        RAISE EXCEPTION 'V018: нестандартное определение зависимого представления; требуется ручная проверка';
    END IF;
    DROP VIEW pg_temp.v018_ref_v_event_catalog RESTRICT;
    DROP VIEW pg_temp.v018_ref_v_event_sales RESTRICT;
    DROP VIEW pg_temp.v018_ref_v_event_trash RESTRICT;
    DROP VIEW pg_temp.v018_ref_v_order_summary RESTRICT;
    DROP VIEW pg_temp.v018_ref_v_review_queue RESTRICT;
    DROP VIEW pg_temp.v018_ref_v_user_ticket RESTRICT;
    -- Проверяем все прямые зависимости двух столбцов до любых изменений.
    IF EXISTS (
      SELECT 1 FROM pg_depend d
      WHERE d.refobjid='afisha.event'::regclass AND d.refobjsubid IN (title_num,vec_num)
        AND NOT (
          (d.classid='pg_attrdef'::regclass AND d.objid IN
             (SELECT oid FROM pg_attrdef WHERE adrelid='afisha.event'::regclass AND adnum=vec_num))
          OR (d.classid='pg_class'::regclass AND d.objid IN
             ('afisha.ft_event_title_trgm'::regclass, 'afisha.ft_event_search_vector'::regclass))
          OR (d.classid='pg_constraint'::regclass AND d.objid IN (SELECT oid FROM pg_constraint WHERE conrelid='afisha.event'::regclass AND conname IN ('chk_event_title_raw_length','chk_event_local_title_length','chk_event_local_description_length','chk_event_external_title_length')))
          OR (d.classid='pg_trigger'::regclass AND d.objid IN
             (SELECT oid FROM pg_trigger WHERE tgrelid='afisha.event'::regclass AND tgname=ANY(expected_triggers)))
          OR (d.classid='pg_rewrite'::regclass AND d.objid IN
             (SELECT w.oid FROM pg_rewrite w JOIN pg_class c ON c.oid=w.ev_class JOIN pg_namespace n ON n.oid=c.relnamespace
               WHERE n.nspname='afisha' AND c.relname=ANY(expected_views) AND w.rulename='_RETURN'))
        )
    ) THEN RAISE EXCEPTION 'V018: найдены неизвестные прямые зависимости столбцов event'; END IF;
    IF EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid='afisha.event'::regclass AND attnum > vec_num AND NOT attisdropped)
      OR EXISTS (SELECT 1 FROM pg_seclabel WHERE classoid='pg_class'::regclass AND objoid='afisha.event'::regclass AND objsubid=vec_num)
      THEN RAISE EXCEPTION 'V018: нестандартное расположение или свойства search_vector'; END IF;
    -- Известный набор view и триггеров, которые ссылаются на title/search_vector.
    IF EXISTS (
        SELECT 1 FROM pg_depend d JOIN pg_rewrite w ON d.classid='pg_rewrite'::regclass AND w.oid=d.objid
        JOIN pg_class c ON c.oid=w.ev_class JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE d.refobjid='afisha.event'::regclass AND d.refobjsubid IN (title_num,vec_num)
          AND (n.nspname <> 'afisha' OR NOT (c.relname=ANY(expected_views)) OR w.rulename <> '_RETURN')
    ) OR EXISTS (
        SELECT 1 FROM pg_depend d JOIN pg_trigger t ON d.classid='pg_trigger'::regclass AND t.oid=d.objid
        WHERE d.refobjid='afisha.event'::regclass AND d.refobjsubid IN (title_num,vec_num)
          AND (t.tgrelid <> 'afisha.event'::regclass OR NOT (t.tgname=ANY(expected_triggers)))
    ) THEN RAISE EXCEPTION 'V018: неизвестные зависимости event.title/search_vector'; END IF;
    CREATE TEMP TABLE v018_views ON COMMIT DROP AS
      SELECT c.oid,c.relname,c.relowner,c.relacl,c.reloptions,pg_get_viewdef(c.oid,false) AS definition,
             obj_description(c.oid,'pg_class') AS comment
      FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname='afisha' AND c.relname=ANY(expected_views) AND c.relkind='v';
    IF (SELECT count(*) FROM v018_views) <> cardinality(expected_views) OR EXISTS (
        SELECT 1 FROM v018_views v WHERE v.relowner <> (SELECT oid FROM pg_roles WHERE rolname=current_user)
         OR EXISTS (SELECT 1 FROM pg_trigger t WHERE t.tgrelid=v.oid AND NOT t.tgisinternal)
         OR EXISTS (SELECT 1 FROM pg_rewrite w WHERE w.ev_class=v.oid AND w.rulename <> '_RETURN')
         OR EXISTS (SELECT 1 FROM pg_seclabel s WHERE s.classoid='pg_class'::regclass AND s.objoid=v.oid)
    ) THEN RAISE EXCEPTION 'V018: нестандартные владельцы или объекты зависимых представлений'; END IF;
    -- DROP RESTRICT также защищает от нераспознанных объектов; ссылки других view выявляем заранее.
    IF EXISTS (SELECT 1 FROM pg_depend d JOIN pg_rewrite w ON d.classid='pg_rewrite'::regclass AND w.oid=d.objid
       WHERE d.refobjid IN (SELECT oid FROM v018_views) AND w.ev_class <> d.refobjid)
    THEN RAISE EXCEPTION 'V018: найдены дополнительные зависимости представлений'; END IF;
    IF EXISTS (
      SELECT 1 FROM pg_depend d JOIN v018_views v ON v.oid=d.refobjid
      WHERE d.refclassid='pg_class'::regclass AND NOT (
        (d.classid='pg_rewrite'::regclass AND d.objid IN (SELECT oid FROM pg_rewrite WHERE ev_class=v.oid AND rulename='_RETURN'))
        OR (d.classid='pg_type'::regclass AND d.objid=(SELECT reltype FROM pg_class WHERE oid=v.oid))
      )
    ) OR EXISTS (
      SELECT 1 FROM pg_depend d JOIN pg_class c ON c.reltype=d.refobjid JOIN v018_views v ON v.oid=c.oid
      JOIN pg_type t ON t.oid=c.reltype
      WHERE d.refclassid='pg_type'::regclass AND NOT (d.classid='pg_type'::regclass AND d.objid=t.typarray)
    ) THEN RAISE EXCEPTION 'V018: обнаружены дополнительные объекты, зависящие от представлений'; END IF;
    CREATE TEMP TABLE v018_view_cols ON COMMIT DROP AS
      SELECT col.attrelid,col.attnum,col.attname,col.attacl,col_description(col.attrelid,col.attnum) AS comment,
             pg_get_expr(ad.adbin,ad.adrelid) AS def
        FROM pg_attribute col LEFT JOIN pg_attrdef ad ON ad.adrelid=col.attrelid AND ad.adnum=col.attnum
       WHERE col.attrelid IN (SELECT oid FROM v018_views) AND col.attnum>0 AND NOT col.attisdropped;
    CREATE TEMP TABLE v018_triggers ON COMMIT DROP AS
       SELECT t.tgname,t.tgenabled,pg_get_triggerdef(t.oid,false) AS definition,obj_description(t.oid,'pg_trigger') AS comment
       FROM pg_trigger t WHERE t.tgrelid='afisha.event'::regclass AND t.tgname=ANY(expected_triggers) AND NOT t.tgisinternal;
    IF (SELECT count(*) FROM v018_triggers) <> cardinality(expected_triggers) THEN
        RAISE EXCEPTION 'V018: отсутствует стандартный триггер event';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_seclabel l JOIN pg_trigger t ON t.oid=l.objoid
       WHERE l.classoid='pg_trigger'::regclass AND t.tgrelid='afisha.event'::regclass AND t.tgname=ANY(expected_triggers))
       OR EXISTS (SELECT 1 FROM pg_depend d JOIN pg_trigger t ON t.oid=d.refobjid
       WHERE d.refclassid='pg_trigger'::regclass AND t.tgrelid='afisha.event'::regclass AND t.tgname=ANY(expected_triggers))
    THEN RAISE EXCEPTION 'V018: дополнительные свойства или зависимости триггеров event'; END IF;
    -- Доступы с нестандартным grantor нельзя точно восстановить от имени владельца.
    IF EXISTS (SELECT 1 FROM v018_views v CROSS JOIN LATERAL aclexplode(v.relacl) x WHERE x.grantor<>v.relowner)
       OR EXISTS (SELECT 1 FROM v018_view_cols c JOIN v018_views v ON v.oid=c.attrelid CROSS JOIN LATERAL aclexplode(c.attacl) x WHERE x.grantor<>v.relowner)
    THEN RAISE EXCEPTION 'V018: права выданы не владельцем; требуется ручная проверка'; END IF;
    FOR r IN SELECT * FROM v018_views ORDER BY relname LOOP
        EXECUTE format('DROP VIEW afisha.%I RESTRICT',r.relname);
    END LOOP;
    FOR r IN SELECT * FROM v018_triggers ORDER BY tgname LOOP
        EXECUTE format('DROP TRIGGER %I ON afisha.event RESTRICT',r.tgname);
    END LOOP;
    ALTER TABLE afisha.event DROP COLUMN search_vector RESTRICT;
    EXECUTE format('ALTER TABLE afisha.event ALTER COLUMN title TYPE %s',target);
    EXECUTE format('ALTER TABLE afisha.event ADD COLUMN search_vector tsvector GENERATED ALWAYS AS (%s) STORED',vec_expr);
    IF target = 'text' THEN
        SELECT pg_get_expr(adbin,adrelid) INTO new_expr FROM pg_attrdef
         WHERE adrelid='afisha.event'::regclass AND adnum=(SELECT attnum FROM pg_attribute
             WHERE attrelid='afisha.event'::regclass AND attname='search_vector' AND NOT attisdropped);
        EXECUTE format('COMMENT ON FUNCTION afisha.fn_v018_change_title_type(text) IS %L',
                       jsonb_build_object('old',vec_expr,'new',new_expr)::text);
    END IF;
    EXECUTE format('COMMENT ON COLUMN afisha.event.search_vector IS %L',vec_comment);
    IF vec_notnull THEN ALTER TABLE afisha.event ALTER COLUMN search_vector SET NOT NULL; END IF;
    IF vec_stats <> -1 THEN EXECUTE format('ALTER TABLE afisha.event ALTER COLUMN search_vector SET STATISTICS %s',vec_stats); END IF;
    EXECUTE format('ALTER TABLE afisha.event ALTER COLUMN search_vector SET STORAGE %s',
                   CASE vec_storage WHEN 'p' THEN 'PLAIN' WHEN 'm' THEN 'MAIN' WHEN 'e' THEN 'EXTERNAL' WHEN 'x' THEN 'EXTENDED' END);
    IF vec_compression::text <> '' THEN
       EXECUTE format('ALTER TABLE afisha.event ALTER COLUMN search_vector SET COMPRESSION %s',
                      CASE vec_compression WHEN 'p' THEN 'pglz' WHEN 'l' THEN 'lz4' END);
    END IF;
    SELECT string_agg(format('%I=%L',split_part(x,'=',1),substr(x,length(split_part(x,'=',1))+2)),', ')
      INTO opts FROM unnest(vec_options) x;
    IF opts IS NOT NULL THEN EXECUTE format('ALTER TABLE afisha.event ALTER COLUMN search_vector SET (%s)',opts); END IF;
    FOR a IN SELECT * FROM aclexplode(vec_acl) LOOP
        grantee := CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END;
        EXECUTE format('GRANT %s (search_vector) ON afisha.event TO %s %s',a.privilege_type,grantee,
                       CASE WHEN a.is_grantable THEN 'WITH GRANT OPTION' ELSE '' END);
    END LOOP;
    EXECUTE idx_def;
    EXECUTE format('COMMENT ON INDEX afisha.ft_event_search_vector IS %L',idx_comment);
    FOR r IN SELECT * FROM v018_triggers ORDER BY tgname LOOP
        EXECUTE r.definition;
        EXECUTE format('COMMENT ON TRIGGER %I ON afisha.event IS %L',r.tgname,r.comment);
        IF r.tgenabled='D' THEN EXECUTE format('ALTER TABLE afisha.event DISABLE TRIGGER %I',r.tgname);
        ELSIF r.tgenabled='A' THEN EXECUTE format('ALTER TABLE afisha.event ENABLE ALWAYS TRIGGER %I',r.tgname);
        ELSIF r.tgenabled='R' THEN EXECUTE format('ALTER TABLE afisha.event ENABLE REPLICA TRIGGER %I',r.tgname); END IF;
    END LOOP;
    FOR r IN SELECT * FROM v018_views ORDER BY relname LOOP
        SELECT string_agg(format('%I',attname),', ' ORDER BY attnum) INTO q FROM v018_view_cols WHERE attrelid=r.oid;
        SELECT string_agg(format('%I=%L',split_part(x,'=',1),substr(x,length(split_part(x,'=',1))+2)),', ')
          INTO opts FROM unnest(r.reloptions) x;
        EXECUTE format('CREATE VIEW afisha.%I (%s) %s AS %s',r.relname,q,
             CASE WHEN opts IS NULL THEN '' ELSE 'WITH ('||opts||')' END,r.definition);
        EXECUTE format('COMMENT ON VIEW afisha.%I IS %L',r.relname,r.comment);
        -- Сначала убрать права по умолчанию, затем восстановить точные ACL владельца.
        FOR a IN SELECT DISTINCT x.grantee FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) x
                   WHERE c.oid=format('afisha.%I',r.relname)::regclass LOOP
            grantee := CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END;
            EXECUTE format('REVOKE ALL ON afisha.%I FROM %s',r.relname,grantee);
        END LOOP;
        FOR a IN SELECT * FROM aclexplode(r.relacl) LOOP
            grantee := CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END;
            EXECUTE format('GRANT %s ON afisha.%I TO %s %s',a.privilege_type,r.relname,grantee,
                           CASE WHEN a.is_grantable THEN 'WITH GRANT OPTION' ELSE '' END);
        END LOOP;
        FOR a IN SELECT * FROM v018_view_cols WHERE attrelid=r.oid ORDER BY attnum LOOP
            EXECUTE format('COMMENT ON COLUMN afisha.%I.%I IS %L',r.relname,a.attname,a.comment);
            IF a.def IS NOT NULL THEN EXECUTE format('ALTER VIEW afisha.%I ALTER COLUMN %I SET DEFAULT %s',r.relname,a.attname,a.def); END IF;
            FOR q,grantee,opts IN SELECT x.privilege_type,
                   CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(x.grantee)) END,
                   CASE WHEN x.is_grantable THEN 'WITH GRANT OPTION' ELSE '' END FROM aclexplode(a.attacl) x LOOP
                EXECUTE format('GRANT %s (%I) ON afisha.%I TO %s %s',q,a.attname,r.relname,grantee,opts);
            END LOOP;
        END LOOP;
    END LOOP;
    SELECT col.attoptions INTO restored_options FROM pg_attribute col
     WHERE col.attrelid='afisha.event'::regclass AND col.attname='search_vector' AND NOT col.attisdropped;
    IF (SELECT count(*) FROM unnest(restored_options) x WHERE split_part(x,'=',1)='pg_attver') > 1
       OR EXISTS (SELECT 1 FROM unnest(restored_options) x WHERE split_part(x,'=',1)='pg_attver'
                     AND CASE WHEN x ~ '^pg_attver=[0-9]+$'
                              THEN substring(x FROM 11)::numeric > 18446744073709551615
                              ELSE true END)
    THEN RAISE EXCEPTION 'V018: некорректная восстановленная внутренняя версия атрибута'; END IF;
    SELECT array_agg(x ORDER BY n) INTO restored_options
      FROM unnest(restored_options) WITH ORDINALITY AS o(x,n) WHERE split_part(x,'=',1) <> 'pg_attver';
    -- Отказ вместо приблизительного восстановления, даже если PostgreSQL принял DDL.
    IF EXISTS (SELECT 1 FROM v018_views old JOIN pg_class c ON c.oid=format('afisha.%I',old.relname)::regclass
        WHERE c.relowner IS DISTINCT FROM old.relowner OR c.relacl IS DISTINCT FROM old.relacl
           OR c.reloptions IS DISTINCT FROM old.reloptions OR obj_description(c.oid,'pg_class') IS DISTINCT FROM old.comment)
       OR EXISTS (SELECT 1 FROM v018_view_cols old JOIN v018_views v ON v.oid=old.attrelid
           LEFT JOIN pg_attribute col ON col.attrelid=format('afisha.%I',v.relname)::regclass AND col.attname=old.attname AND NOT col.attisdropped
           LEFT JOIN pg_attrdef ad ON ad.adrelid=col.attrelid AND ad.adnum=col.attnum
           WHERE col.attnum IS NULL OR col.attacl IS DISTINCT FROM old.attacl
              OR col_description(col.attrelid,col.attnum) IS DISTINCT FROM old.comment
              OR pg_get_expr(ad.adbin,ad.adrelid) IS DISTINCT FROM old.def)
       OR EXISTS (SELECT 1 FROM v018_triggers old JOIN pg_trigger t ON t.tgrelid='afisha.event'::regclass AND t.tgname=old.tgname
           WHERE t.tgenabled IS DISTINCT FROM old.tgenabled OR pg_get_triggerdef(t.oid,false) IS DISTINCT FROM old.definition
              OR obj_description(t.oid,'pg_trigger') IS DISTINCT FROM old.comment)
       OR NOT EXISTS (SELECT 1 FROM pg_attribute col WHERE col.attrelid='afisha.event'::regclass AND col.attname='search_vector'
           -- PG15/16: статистика по умолчанию -1; PG17+: NULL. Сравниваем NULL как значение.
           AND NOT col.attisdropped AND col.attacl IS NOT DISTINCT FROM vec_acl AND col.attstattarget IS NOT DISTINCT FROM vec_stats
           AND col.attstorage=vec_storage AND col.attcompression=vec_compression AND restored_options IS NOT DISTINCT FROM vec_options
           AND col.attnotnull=vec_notnull AND col_description(col.attrelid,col.attnum) IS NOT DISTINCT FROM vec_comment)
       OR pg_get_indexdef('afisha.ft_event_search_vector'::regclass) IS DISTINCT FROM idx_def
       OR obj_description('afisha.ft_event_search_vector'::regclass,'pg_class') IS DISTINCT FROM idx_comment
    THEN RAISE EXCEPTION 'V018: свойства объектов не восстановлены точно; транзакция откатывается'; END IF;
END
$fn$;

    $helper$;
    REVOKE ALL ON FUNCTION fn_v018_change_title_type(text) FROM PUBLIC, afisha_app, afisha_readonly;
    PERFORM fn_v018_change_title_type('text');
    ALTER TABLE event
        ADD CONSTRAINT chk_event_title_raw_length CHECK (char_length(title) <= 200),
        ADD CONSTRAINT chk_event_local_title_length CHECK
          (api_source_id IS NOT NULL OR char_length(fn_event_strip(title)) BETWEEN 5 AND 120),
        ADD CONSTRAINT chk_event_local_description_length CHECK
          (api_source_id IS NOT NULL OR
           ((description IS NULL AND status = 'draft') OR
            (description IS NOT NULL AND char_length(fn_event_strip(description)) BETWEEN 20 AND 5000))),
        ADD CONSTRAINT chk_event_external_title_length CHECK
          (api_source_id IS NULL OR char_length(fn_event_strip(title)) BETWEEN 1 AND 200);
END
$migration$;
