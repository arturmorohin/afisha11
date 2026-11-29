-- Афиша 11 · миграция V013 «audit_coverage» · up
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

-- События безопасности и полный аудит редактируемых полей площадки и шаблонов.
CREATE OR REPLACE FUNCTION fn_audit_row() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
    c_secret  text[] := ARRAY['password_hash', 'two_factor_secret_enc', 'api_key_encrypted', 'refresh_token_hash', 'search_vector'];
    v_old_all jsonb;
    v_new_all jsonb;
    v_old     jsonb;
    v_new     jsonb;
    v_action  varchar(20);
    v_id      bigint;
    v_sev     varchar(10) := 'info';
    k         text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        v_new := to_jsonb(NEW) - c_secret;
        v_id := NEW.id;
        v_action := 'insert';
    ELSIF TG_OP = 'DELETE' THEN
        v_old := to_jsonb(OLD) - c_secret;
        v_id := OLD.id;
        v_action := 'delete';
        v_sev := 'warning';
    ELSE
        v_old_all := to_jsonb(OLD) - c_secret;
        v_new_all := to_jsonb(NEW) - c_secret;
        SELECT jsonb_object_agg(n.key, n.value), jsonb_object_agg(n.key, v_old_all -> n.key)
          INTO v_new, v_old
          FROM jsonb_each(v_new_all) AS n
         WHERE n.value IS DISTINCT FROM (v_old_all -> n.key) AND n.key <> 'updated_at';
        -- изменения секретных полей фиксируются без значений
        FOREACH k IN ARRAY c_secret LOOP
            IF (to_jsonb(OLD) ->> k) IS DISTINCT FROM (to_jsonb(NEW) ->> k) THEN
                v_new := COALESCE(v_new, '{}'::jsonb) || jsonb_build_object(k, '***изменено***');
                v_sev := 'security';
            END IF;
        END LOOP;
        IF v_new IS NULL THEN
            RETURN NULL;
        END IF;
        v_id := NEW.id;
        v_action := 'update';
        IF (to_jsonb(OLD) ->> 'deleted_at') IS NULL AND (to_jsonb(NEW) ->> 'deleted_at') IS NOT NULL THEN
            v_action := 'delete'; v_sev := 'warning';
        ELSIF (to_jsonb(OLD) ->> 'deleted_at') IS NOT NULL AND (to_jsonb(NEW) ->> 'deleted_at') IS NULL THEN
            v_action := 'restore';
        ELSIF v_new ? 'status' THEN
            v_action := 'status_change';
        END IF;
        IF TG_TABLE_NAME = 'user_account' AND (v_new ? 'role_id' OR v_new ? 'is_active') THEN
            v_sev := 'security';
        END IF;
    END IF;
    INSERT INTO audit_log (user_id, action, entity_type, entity_id, severity, old_values, new_values, ip_address)
    VALUES (fn_current_user_id(), v_action, TG_TABLE_NAME, v_id, v_sev, v_old, v_new,
            NULLIF(current_setting('afisha.ip', true), '')::inet);
    RETURN NULL;
END
$fn$;
DROP TRIGGER trg_venue_audit ON venue;
CREATE TRIGGER trg_venue_audit AFTER INSERT OR DELETE OR UPDATE OF city_id, name, address, latitude, longitude,
    capacity, phone, website_url, description, is_ready, geocoded_at, deleted_at
    ON venue FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
CREATE TRIGGER trg_data_template_audit AFTER INSERT OR UPDATE OR DELETE ON data_template
    FOR EACH ROW EXECUTE FUNCTION fn_audit_row();
