#!/usr/bin/env bash
# Только sandbox агента: новый расходный кластер, loopback-netns и TLS с временным CA.
set -Eeuo pipefail; umask 077
if [[ ${1:-} == --network ]]; then
  shift; ip link set lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all bash "$0" --inside "$@"
fi
if [[ ${1:-} == --inside ]]; then
  shift; REPO=$1 WORK=$2 B=$3 SPY=$4 CPY=$5
  export PGHOST="$WORK/socket" PGPORT=55448 PGUSER="$(id -un)" TMPDIR="$WORK/tmp" PATH="$B:/usr/bin:/bin"
  DATA="$WORK/data"; RUNNING=0; SERVER_PID=
  cleanup() {
    rc=$?; safe=1; trap - EXIT INT TERM HUP
    if [[ -n $SERVER_PID ]]; then
      kill -TERM "$SERVER_PID" 2>/dev/null || :
      wait "$SERVER_PID" 2>/dev/null || :
      if kill -0 "$SERVER_PID" 2>/dev/null; then echo SERVER_STOP=FAIL; rc=1; safe=0; else echo SERVER_STOP=PASS; fi
    fi
    if ((RUNNING)); then
      if "$B/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
        if "$B/pg_ctl" -D "$DATA" -m fast -w stop >"$WORK/stop.log" 2>&1; then echo PG_STOP=PASS; else echo PG_STOP=FAIL; rc=1; safe=0; fi
      elif [[ -s $DATA/postmaster.pid ]]; then echo PG_STOP=FAIL; rc=1; safe=0; fi
    fi
    if ((safe)) && [[ ! -e "$DATA/postmaster.pid" ]]; then
      if rm -rf -- "$DATA" "$WORK/tmp" "$WORK/tls.key" "$WORK/app-data"; then echo CLEANUP=PASS; else echo CLEANUP=FAIL; rc=1; fi
    else echo CLEANUP=NOT_RUN; fi
    echo "EXIT=$rc"; exit "$rc"
  }
  trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' TERM HUP
  "$CPY" - <<'PY'
import errno, socket
from pathlib import Path
assert all(int(x.split(':',1)[1],16)==0 for x in Path('/proc/self/status').read_text().splitlines() if x.startswith('Cap'))
assert {x.split(':',1)[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in x} == {'lo'}
try:
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s: s.connect(('192.0.2.1', 53))
except OSError as e: assert e.errno == errno.ENETUNREACH
else: raise AssertionError('external route')
print('ISOLATION=PASS')
PY
  "$B/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync >"$WORK/initdb.log"
  RUNNING=1; "$B/pg_ctl" -D "$DATA" -l "$WORK/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start
  PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$DATA" && -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]]
  "${PSQL[@]}" -d postgres <<'SQL'
CREATE ROLE afisha_owner LOGIN; CREATE ROLE afisha_app LOGIN; CREATE ROLE afisha_readonly LOGIN; CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
CREATE DATABASE afisha_check OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
ALTER DATABASE afisha_check SET search_path=afisha,public;
REVOKE ALL ON DATABASE afisha_check FROM PUBLIC;
GRANT CONNECT ON DATABASE afisha_check TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
SQL
  "${PSQL[@]}" -d afisha_check <<'SQL'
CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
SQL
  { printf 'SET ROLE afisha_owner;\n'; cat "$REPO/db/out/afisha11_schema_full.sql"; } | "${PSQL[@]}" -d afisha_check >"$WORK/schema.log"
  "${PSQL[@]}" -d afisha_check -f "$REPO/db/out/seed_demo.sql" >"$WORK/seed.log"
  openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=127.0.0.1' -addext 'subjectAltName=IP:127.0.0.1' \
    -keyout "$WORK/tls.key" -out "$WORK/tls.crt" >"$WORK/openssl.log" 2>&1
  export AFISHA_DB_DSN="postgresql+psycopg://afisha_app@/afisha_check?host=$PGHOST&port=$PGPORT"
  export AFISHA_ENV=prod AFISHA_SCHEDULER=0 AFISHA_RATE_LIMIT=1000 AFISHA_AUTH_RATE_LIMIT=100
  export AFISHA_SECRET_KEY="$("$SPY" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  export AFISHA_JWT_SECRET="$("$SPY" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  export AFISHA_LOG_DIR="$WORK/app-logs" AFISHA_DATA_DIR="$WORK/app-data"
  cd "$REPO/server"
  "$SPY" -m uvicorn app.main:app --host 127.0.0.1 --port 54637 --ssl-keyfile "$WORK/tls.key" --ssl-certfile "$WORK/tls.crt" --no-access-log >"$WORK/server.log" 2>&1 & SERVER_PID=$!
  export AFISHA_CLIENT_TEST_URL=https://127.0.0.1:54637 AFISHA_CLIENT_TEST_CA="$WORK/tls.crt" AFISHA_DISPOSABLE_STAND=YES PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
  "$CPY" - <<'PY'
import os,time,requests
for _ in range(80):
    try:
        r=requests.get(os.environ['AFISHA_CLIENT_TEST_URL']+'/api/v1/health/ready',verify=os.environ['AFISHA_CLIENT_TEST_CA'],timeout=1)
        if r.status_code==200 and r.json()['schema_version']=='V019': break
    except requests.RequestException: pass
    time.sleep(.25)
else: raise SystemExit('SERVER_READY=FAIL')
print('SERVER_READY=PASS')
PY
  cd "$REPO"
  "$CPY" -m pytest -q -ra client/tests/test_api.py client/tests/test_config.py client/tests/test_operations.py client/tests/test_real_server.py
  echo 'CLIENT_API_INTEGRATION=PASS'
  exit 0
fi
[[ $# == 4 ]] || { echo 'usage: agent_integration.sh NEW_WORK PG_BIN SERVER_PY CLIENT_PY' >&2; exit 2; }
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
WORK=$(realpath -m "$1"); B=$(realpath -e "$2"); SPY=$(realpath -sm "$3"); CPY=$(realpath -sm "$4")
[[ $(id -un) == user && $WORK == /home/user/afisha11/.agent-work/client-block1/* && ! -e $WORK ]] || { echo 'Нужен новый каталог sandbox агента' >&2; exit 1; }
mkdir -m 700 "$WORK" "$WORK/socket" "$WORK/tmp"
exec env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --net --keep-caps bash "$0" --network "$REPO" "$WORK" "$B" "$SPY" "$CPY"
