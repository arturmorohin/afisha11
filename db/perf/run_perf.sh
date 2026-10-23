#!/bin/bash
# Нагрузочная проверка (SRS 2.9): создаёт отдельную базу afisha11_perf, грузит ≈100 000 мероприятий
# и сохраняет планы EXPLAIN ANALYZE в perf/explain_results.txt.
# Использование (из папки db):  PGHOST=localhost PGPORT=5432 bash perf/run_perf.sh
# Требуется суперпользователь postgres без пароля или с PGPASSWORD; роли afisha_* уже созданы install.sql.
set -euo pipefail
cd "$(dirname "$0")/.."
PSQL="psql -U ${PGUSER:-postgres} -v ON_ERROR_STOP=1 -q"
$PSQL -c "DROP DATABASE IF EXISTS afisha11_perf"
$PSQL -c "CREATE DATABASE afisha11_perf OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8'"
$PSQL -d afisha11_perf -c "CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; GRANT CREATE ON SCHEMA public TO afisha_owner"
$PSQL -d afisha11_perf -c "SET ROLE afisha_owner" -f out/afisha11_schema_full.sql
$PSQL -d afisha11_perf -f out/seed_demo.sql
$PSQL -d afisha11_perf -f perf/bulk_seed.sql | grep -v '^Time'
$PSQL -d afisha11_perf -f perf/explain_analyze.sql > /dev/null   # прогрев кэша
$PSQL -d afisha11_perf -f perf/explain_analyze.sql > perf/explain_results.txt
grep -E '^===|Execution Time' perf/explain_results.txt | paste - - | sed 's/Execution Time: //' | tee perf/summary.txt
