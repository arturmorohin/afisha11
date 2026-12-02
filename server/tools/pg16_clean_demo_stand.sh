#!/usr/bin/env bash
# Полные pytest чистой и demo-БД на отдельном PG в изолированном netns.
set -Eeuo pipefail
umask 077
if [[ ${1:-} == --network ]]; then
  shift
  ip link set lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all bash "$0" --inside "$@"
fi
if [[ ${1:-} == --inside ]]; then
  shift
  REPO=$1 WORK=$2 B=$3 PY=$4 EXPECTED=$5
  export PGHOST="$WORK/socket" PGPORT=55443 PGUSER="$(id -un)" TMPDIR="$WORK/tmp" PATH="$B:$PATH"
  DATA="$WORK/data" RUNNING=0
  mark() { printf '%s %s\n' "$2" "$3" >"$WORK/status/$1"; }
  run() { local n=$1 rc=0; shift; "$@" >"$WORK/logs/$n.log" 2>&1 || rc=$?; if ((rc)); then mark "$n" FAIL "$rc"; return "$rc"; fi; mark "$n" PASS 0; }
  cleanup() {
    local rc=$? s=0; trap - EXIT INT TERM HUP
    if ((RUNNING)); then
      if "$B/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
        "$B/pg_ctl" -D "$DATA" -m fast -w stop >"$WORK/logs/stop.log" 2>&1 || s=$?
        if ((s)); then mark stop FAIL "$s"; rc=1; else mark stop PASS 0; fi
      elif [[ -s "$DATA/postmaster.pid" ]]; then mark stop FAIL 1; rc=1
      else mark stop PASS 0; fi
    fi
    echo "$rc" >"$WORK/inner-exit"
    exit "$rc"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM HUP
  mark network PASS 0
  run isolation "$PY" - <<'PY'
import errno,os,socket
from pathlib import Path
assert os.getuid() and os.geteuid()
assert all(int(x.split(':',1)[1].strip(),16)==0 for x in Path('/proc/self/status').read_text().splitlines() if x.startswith('Cap'))
assert {x.split(':',1)[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in x} == {'lo'}
with socket.socket() as s:
 s.bind(('127.0.0.1',0));s.listen()
 with socket.create_connection(s.getsockname(),timeout=2) as c:
  with s.accept()[0] as p:c.sendall(b'x');assert p.recv(1)==b'x'
for family,dst in ((socket.AF_INET,('192.0.2.1',53)),(socket.AF_INET6,('2001:db8::1',53))):
 try:
  with socket.socket(family,socket.SOCK_DGRAM) as s:s.connect(dst)
 except OSError as e:assert e.errno in (errno.ENETUNREACH,errno.EAFNOSUPPORT)
 else:raise AssertionError('external route')
PY
  run initdb "$B/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync
  RUNNING=1
  run start "$B/pg_ctl" -D "$DATA" -l "$WORK/logs/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start
  PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$DATA" && -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]]
  mark identity PASS 0
  run roles "${PSQL[@]}" -d postgres <<'SQL'
CREATE ROLE afisha_owner LOGIN; CREATE ROLE afisha_app LOGIN; CREATE ROLE afisha_readonly LOGIN; CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
CREATE DATABASE afisha_clean OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
CREATE DATABASE afisha_demo OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
ALTER DATABASE afisha_clean SET search_path=afisha,public;
ALTER DATABASE afisha_demo SET search_path=afisha,public;
REVOKE ALL ON DATABASE afisha_clean,afisha_demo FROM PUBLIC;
GRANT CONNECT ON DATABASE afisha_clean,afisha_demo TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
SQL
  for db in afisha_clean afisha_demo; do
    run "$db-extensions" "${PSQL[@]}" -d "$db" <<'SQL'
CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
SQL
    { printf 'SET ROLE afisha_owner;\n'; cat "$REPO/db/out/afisha11_schema_full.sql"; } >"$WORK/tmp/schema.sql"
    run "$db-schema" "${PSQL[@]}" -d "$db" -f "$WORK/tmp/schema.sql"
  done
  run clean-sql "${PSQL[@]}" -d afisha_clean -f "$REPO/db/tests/clean_install_test.sql"
  run demo-seed "${PSQL[@]}" -d afisha_demo -f "$REPO/db/out/seed_demo.sql"
  run demo-sql "${PSQL[@]}" -d afisha_demo -f "$REPO/db/tests/smoke_test.sql"
  cd "$REPO/server"
  overall=0
  for db in afisha_clean afisha_demo; do
    export AFISHA_TEST_DSN="postgresql+psycopg://afisha_app@/$db?host=$PGHOST&port=$PGPORT"
    rc=0
    "$PY" -m pytest -q -ra tests >"$WORK/logs/$db-pytest.log" 2>&1 || rc=$?
    if ((rc)); then mark "$db-pytest" FAIL "$rc"; overall=1
    else mark "$db-pytest" PASS 0; fi
    "$PY" - "$WORK/logs/$db-pytest.log" <<'PY' >"$WORK/status/$db-summary"
import pathlib,re,sys
s=pathlib.Path(sys.argv[1]).read_text(encoding='utf8',errors='replace')
lines=[x.strip('= ') for x in s.splitlines() if re.search(r'\b\d+ (?:passed|failed|error|skipped)\b',x)]
print(lines[-1] if lines else 'SUMMARY NOT FOUND')
PY
  done
  exit "$overall"
fi
[[ $# == 4 ]] || { echo 'usage: pg16_clean_demo_stand.sh EXPECTED_HEAD NEW_WORK PG_BIN PYTHON' >&2; exit 2; }
EXPECTED=$1; WORK=$(realpath -m "$2"); B=$(realpath -e "$3"); PY=$(realpath -sm "$4")
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[[ $EXPECTED =~ ^[0-9a-f]{40}$ && $(git -C "$REPO" rev-parse HEAD) == "$EXPECTED" && -z $(git -C "$REPO" status --porcelain) ]] || { echo 'Неверный HEAD или грязный клон' >&2; exit 1; }
[[ $(id -un) == user && $WORK == /home/user/afisha11/.agent-work/* && ! -e "$WORK" ]] || { echo 'Нужен новый расходный каталог агента' >&2; exit 1; }
for x in unshare ip setpriv; do command -v "$x" >/dev/null; done
for x in postgres initdb pg_ctl psql; do [[ -x $B/$x ]]; done
[[ -x $PY && $("$B/postgres" --version) == 'postgres (PostgreSQL) 16.'* ]]
mkdir -m 700 "$WORK" "$WORK/socket" "$WORK/tmp" "$WORK/logs" "$WORK/status"
"$PY" -m pip freeze >"$WORK/logs/python-versions.txt"
rc=0
env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --net --keep-caps /bin/bash "$0" --network "$REPO" "$WORK" "$B" "$PY" "$EXPECTED" || rc=$?
{
 echo "HEAD=$EXPECTED"; "$PY" --version; "$B/postgres" --version
 for n in network isolation initdb start identity roles afisha_clean-extensions afisha_demo-extensions afisha_clean-schema afisha_demo-schema clean-sql demo-seed demo-sql afisha_clean-pytest afisha_demo-pytest stop; do
   state=NOT_RUN; code=-; if [[ -f "$WORK/status/$n" ]]; then read -r state code <"$WORK/status/$n"; fi
   echo "$n=$state CODE=$code"
 done
 for n in afisha_clean afisha_demo; do [[ ! -f "$WORK/status/$n-summary" ]] || printf '%s: %s\n' "$n" "$(cat "$WORK/status/$n-summary")"; done
 echo "EXIT=$rc"; echo "LOGS=$WORK/logs"
} | tee "$WORK/REPORT.txt"
exit "$rc"
