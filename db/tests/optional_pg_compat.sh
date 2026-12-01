#!/usr/bin/env bash
# Только отдельная расходная сеть/кластер; вызывается из swagger_stand.sh.
set -Eeuo pipefail
umask 077
[[ $# == 4 ]] || { echo 'usage: optional_pg_compat.sh REPO WORK PG_BIN PYTHON' >&2; exit 2; }
REPO=$1 WORK=$2 B=$3 PY=$4
[[ $(id -u) != 0 && -d "$WORK/check" && ! -e "$WORK/check/pg16" ]] || exit 1
for exe in postgres initdb pg_ctl psql; do [[ -x "$B/$exe" ]] || { echo "не найден $exe" >&2; exit 1; }; done
"$PY" - <<'PY'
from pathlib import Path
assert all(int(x.split(':',1)[1].strip(),16)==0 for x in Path('/proc/self/status').read_text().splitlines() if x.startswith('Cap'))
assert {x.split(':',1)[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in x} == {'lo'}
PY
mkdir -m 700 "$WORK/check/pg16" "$WORK/check/pg16/socket" "$WORK/check/pg16/tmp"
export PGHOST="$WORK/check/pg16/socket" PGPORT=55433 PGUSER="$(id -un)" TMPDIR="$WORK/check/pg16/tmp" PATH="$B:$PATH"
DATA="$WORK/check/pg16/data"; RUNNING=0
cleanup() {
  rc=$?; trap - EXIT INT TERM HUP
  if (( RUNNING )); then
    if "$B/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then "$B/pg_ctl" -D "$DATA" -m fast -w stop || rc=1
    elif [[ -s "$DATA/postmaster.pid" ]]; then rc=1; fi
  fi
  echo "OPTIONAL_PG_CLEANUP_EXIT=$rc"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
"$B/postgres" --version
"$B/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync
RUNNING=1
"$B/pg_ctl" -D "$DATA" -l "$WORK/check/pg16/server.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start
PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
[[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$DATA" && -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]]
"${PSQL[@]}" -d postgres <<'SQL'
CREATE ROLE afisha_owner LOGIN; CREATE ROLE afisha_app LOGIN; CREATE ROLE afisha_readonly LOGIN; CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
CREATE DATABASE afisha_optional OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
ALTER DATABASE afisha_optional SET search_path=afisha,public;
REVOKE ALL ON DATABASE afisha_optional FROM PUBLIC;
GRANT CONNECT ON DATABASE afisha_optional TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
SQL
"${PSQL[@]}" -d afisha_optional <<'SQL'
CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
SQL
{ printf 'SET ROLE afisha_owner;\n'; cat "$REPO/db/out/afisha11_schema_full.sql"; } | "${PSQL[@]}" -d afisha_optional
"${PSQL[@]}" -d afisha_optional -f "$REPO/db/tests/clean_install_test.sql"
export AFISHA_DB_DSN="postgresql://afisha_owner@/afisha_optional?host=$PGHOST&port=$PGPORT"
"$PY" "$REPO/db/tools/migrate.py" verify
"$PY" "$REPO/db/tools/migrate.py" up
"$PY" "$REPO/db/tests/v018_candidate_probe.py" --admin-user "$PGUSER"
"$PY" "$REPO/db/tests/v017_to_v018_acceptance.py" --admin-user "$PGUSER"
echo 'OPTIONAL_PG_SQL_AND_MIGRATIONS=PASS'
