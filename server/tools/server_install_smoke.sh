#!/usr/bin/env bash
# Расходный кластер, штатный install.sql, мигратор, настоящее приложение и health по Unix socket.
set -Eeuo pipefail
umask 077
if [[ ${1:-} == --network ]]; then
  shift; ip link set lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all bash "$0" --inside "$@"
fi
if [[ ${1:-} == --inside ]]; then
  shift; REPO=$1 WORK=$2 B=$3 PY=$4
  export PGHOST="$WORK/socket" PGPORT=55445 PGUSER="$(id -un)" TMPDIR="$WORK/tmp" PATH="$B:$PATH"
  DATA="$WORK/data"; RUNNING=0; SERVER_PID=
  mark() { printf '%s %s\n' "$2" "$3" >"$WORK/status/$1"; }
  run() { local n=$1 rc=0; shift; "$@" >"$WORK/logs/$n.log" 2>&1 || rc=$?; if ((rc)); then mark "$n" FAIL "$rc"; return "$rc"; fi; mark "$n" PASS 0; }
  cleanup() {
    local rc=$? s=0; trap - EXIT INT TERM HUP
    if [[ -n $SERVER_PID ]]; then
      if kill -0 "$SERVER_PID" 2>/dev/null; then kill -TERM "$SERVER_PID" 2>/dev/null || s=$?; fi
      wait "$SERVER_PID" 2>/dev/null || :
      if ((s)); then mark stop_server FAIL "$s"; rc=1; else mark stop_server PASS 0; fi
    fi
    if ((RUNNING)); then
      if "$B/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
        s=0; "$B/pg_ctl" -D "$DATA" -m fast -w stop >"$WORK/logs/stop_db.log" 2>&1 || s=$?
        if ((s)); then mark stop_db FAIL "$s"; rc=1; else mark stop_db PASS 0; fi
      elif [[ -s "$DATA/postmaster.pid" ]]; then mark stop_db FAIL 1; rc=1
      else mark stop_db PASS 0; fi
    fi
    exit "$rc"
  }
  trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' TERM HUP
  run isolation "$PY" - <<'PY'
import errno,os,socket
from pathlib import Path
assert os.getuid() and os.geteuid()
assert all(int(x.split(':',1)[1].strip(),16)==0 for x in Path('/proc/self/status').read_text().splitlines() if x.startswith('Cap'))
assert {x.split(':',1)[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in x} == {'lo'}
for family,dst in ((socket.AF_INET,('192.0.2.1',53)),(socket.AF_INET6,('2001:db8::1',53))):
 try:
  with socket.socket(family,socket.SOCK_DGRAM) as s:s.connect(dst)
 except OSError as e:assert e.errno in (errno.ENETUNREACH,errno.EAFNOSUPPORT)
 else:raise AssertionError('external route')
PY
  run initdb "$B/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync
  RUNNING=1
  run start_db "$B/pg_ctl" -D "$DATA" -l "$WORK/logs/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start
  [[ $("$B/psql" -X -q -d postgres -Atc 'SHOW data_directory') == "$DATA" && -z $("$B/psql" -X -q -d postgres -Atc 'SHOW listen_addresses') ]] || { mark identity FAIL 1; exit 1; }
  mark identity PASS 0
  # Значения только синтетические, временные и не печатаются в отчёте.
  pass=$("$PY" -c 'import secrets;print(secrets.token_hex(20))')
  run install "$B/psql" -X -q -v ON_ERROR_STOP=1 -d postgres -v "owner_password=$pass" -v "app_password=$pass" -v "readonly_password=$pass" -v "backup_password=$pass" -v no_seed=1 -f "$REPO/db/install.sql"
  unset pass
  [[ $("$B/psql" -X -q -d afisha11 -Atc 'SELECT count(*) FROM afisha.user_account') == 0 ]] || { mark clean_users FAIL 1; exit 1; }
  mark clean_users PASS 0
  export AFISHA_DB_DSN="postgresql://afisha_owner@/afisha11?host=$PGHOST&port=$PGPORT"
  run migration_verify "$PY" "$REPO/db/tools/migrate.py" verify
  run migration_up "$PY" "$REPO/db/tools/migrate.py" up
  export AFISHA_DB_DSN="postgresql+psycopg://afisha_app@/afisha11?host=$PGHOST&port=$PGPORT"
  export AFISHA_ENV=prod AFISHA_SCHEDULER=0 AFISHA_RATE_LIMIT=100 AFISHA_AUTH_RATE_LIMIT=10
  export AFISHA_SECRET_KEY="$("$PY" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  export AFISHA_JWT_SECRET="$("$PY" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  export AFISHA_LOG_DIR="$WORK/app-logs" AFISHA_DATA_DIR="$WORK/app-data"
  cd "$REPO/server"
  "$PY" -m uvicorn app.main:app --uds "$WORK/app.sock" --no-access-log >"$WORK/logs/server.log" 2>&1 & SERVER_PID=$!
  run health "$PY" - "$WORK/app.sock" <<'PY'
import sys,time,httpx
with httpx.Client(base_url='http://localhost',transport=httpx.HTTPTransport(uds=sys.argv[1]),timeout=3) as c:
 for _ in range(60):
  try:
   health=c.get('/api/v1/health');ready=c.get('/api/v1/health/ready')
   if health.status_code==200 and ready.status_code==200:break
  except httpx.TransportError:pass
  time.sleep(.5)
 else:raise RuntimeError('health/readiness failed')
 assert health.json()['status']=='ok'
 r=ready.json();assert r['status']=='ready' and r['database']=='ok' and r['locale']=='ok' and r['schema_version']=='V019'
 print('LIVENESS=PASS READINESS=PASS DB=PASS LOCALE=PASS V019=PASS')
PY
  exit 0
fi
[[ $# == 4 ]] || { echo 'usage: server_install_smoke.sh HEAD NEW_WORK PG_BIN PYTHON' >&2; exit 2; }
EXPECTED=$1; WORK=$(realpath -m "$2"); B=$(realpath -e "$3"); PY=$(realpath -sm "$4"); REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[[ $EXPECTED =~ ^[0-9a-f]{40}$ && $(git -C "$REPO" rev-parse HEAD) == "$EXPECTED" && -z $(git -C "$REPO" status --porcelain) ]] || { echo 'Неверный HEAD или грязный клон' >&2; exit 1; }
[[ $(id -un) == user && $WORK == /home/user/afisha11/.agent-work/* && ! -e "$WORK" ]] || { echo 'Нужен новый расходный каталог агента' >&2; exit 1; }
for x in unshare ip setpriv; do command -v "$x" >/dev/null; done
for x in postgres initdb pg_ctl psql; do [[ -x $B/$x ]]; done
[[ -x $PY ]]
mkdir -m 700 "$WORK" "$WORK/socket" "$WORK/tmp" "$WORK/logs" "$WORK/status"
rc=0
env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" PATH=/usr/bin:/bin LANG=C.UTF-8 unshare --user --map-current-user --net --keep-caps bash "$0" --network "$REPO" "$WORK" "$B" "$PY" || rc=$?
{
  echo "HEAD=$EXPECTED"; "$PY" --version; "$B/postgres" --version
  for n in isolation initdb start_db identity install clean_users migration_verify migration_up health stop_server stop_db; do
    state=NOT_RUN; code=-; if [[ -f "$WORK/status/$n" ]]; then read -r state code <"$WORK/status/$n"; fi
    echo "$n=$state CODE=$code"
  done
  echo "EXIT=$rc"; echo "LOGS=$WORK/logs"
} | tee "$WORK/REPORT.txt"
exit "$rc"
