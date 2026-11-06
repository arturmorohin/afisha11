-- Афиша 11 · миграция V009 «grants» · down
-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).

SET search_path = afisha, public;

ALTER DEFAULT PRIVILEGES IN SCHEMA afisha REVOKE ALL ON TABLES FROM afisha_app, afisha_readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA afisha REVOKE ALL ON SEQUENCES FROM afisha_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA afisha REVOKE ALL ON FUNCTIONS FROM afisha_app;
REVOKE ALL ON ALL TABLES IN SCHEMA afisha FROM afisha_app, afisha_readonly, afisha_backup;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA afisha FROM afisha_app, afisha_readonly, afisha_backup;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA afisha FROM afisha_app;
REVOKE USAGE ON SCHEMA afisha FROM afisha_app, afisha_readonly, afisha_backup;
