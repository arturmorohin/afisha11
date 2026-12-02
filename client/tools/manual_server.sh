#!/usr/bin/env bash
# Изолированный расходный сервер для desktop-приёмки. Системный PG не трогаем.
set -Eeuo pipefail
umask 077
if [[ ${1:-} == --namespace ]]; then
  shift; REPO=$1 WORK=$2 B=$3 PY=$4
  BASE=${WORK%/run}; VENV=${PY%/bin/python}
  exec 3<"$BASE" 4<"$VENV"
  # В песочнице агента бинарники PG лежат в HOME, скрываемом ниже.
  PG_HOME_BIND=0; PG_ROOT=${B%/bin}
  if [[ $B == "$HOME/"* ]]; then exec 5<"$PG_ROOT"; PG_HOME_BIND=1; fi
  mount --make-rprivate /
  mount -t tmpfs -o "uid=$(id -u),gid=$(id -g),mode=700" tmpfs "$HOME"
  mkdir -p "$BASE" "$VENV"
  mount -c --bind "/proc/$$/fd/3" "$BASE"
  mount -c --bind "/proc/$$/fd/4" "$VENV"
  mount -o remount,bind,ro "$VENV"
  if ((PG_HOME_BIND)); then
    mkdir -p "$PG_ROOT"
    mount -c --bind "/proc/$$/fd/5" "$PG_ROOT"
    mount -o remount,bind,ro "$PG_ROOT"
    exec 5<&-
  fi
  exec 3<&- 4<&-
  mount -t tmpfs -o "uid=$(id -u),gid=$(id -g),mode=700" tmpfs /tmp
  mount -t tmpfs -o "uid=$(id -u),gid=$(id -g),mode=700" tmpfs /run
  cd "$REPO"
  ip link set dev lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all /bin/bash "$0" --inside "$@"
fi
if [[ ${1:-} == --inside ]]; then
  shift; REPO=$1 WORK=$2 B=$3 PY=$4 EXPECTED_NUM=$5 HEAD=$6 MODE=$7
  export PGHOST="$WORK/socket" PGPORT=55449 PGUSER="$(id -un)" TMPDIR="$WORK/tmp" PATH="$B:/usr/bin:/bin"
  DATA="$WORK/data"; RUN_ID=$("$PY" -c "import secrets;print(secrets.token_hex(16))"); CERT="$WORK/ca-$RUN_ID.crt"; RUNNING=0; SERVER_PID=; STAGE=ISOLATION; READY=NOT_RUN
  printf '%s\n' "$$" >"$WORK/runner.pid"
  cleanup() {
    local rc=$? safe=1 result=FAIL; trap - EXIT INT TERM HUP
    if [[ -n $SERVER_PID ]]; then
      if kill -0 "$SERVER_PID" 2>/dev/null; then kill -TERM "$SERVER_PID" 2>/dev/null || safe=0; fi
      wait "$SERVER_PID" 2>/dev/null || :
      if kill -0 "$SERVER_PID" 2>/dev/null; then safe=0; fi
    fi
    if ((RUNNING)); then
      if "$B/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
        "$B/pg_ctl" -D "$DATA" -m fast -w stop >"$WORK/logs/stop_db.log" 2>&1 || safe=0
      elif [[ -s "$DATA/postmaster.pid" ]]; then safe=0; fi
    fi
    if ((safe)) && [[ ! -e "$DATA/postmaster.pid" ]]; then
      rm -rf -- "$DATA" "$WORK/tmp" "$WORK/app-data" "$WORK/app-logs" "$WORK/tls.key" "$WORK/runner.pid" "$WORK/app.sock" || safe=0
    else safe=0; fi
    if ((safe)) && [[ $rc == 0 && $READY == PASS ]]; then result=PASS; else rc=1; fi
    {
      printf 'SERVER_STATUS=%s\nEXIT=%s\nSTAGE=%s\nMODE=%s\nHEAD=%s\nRUN_ID=%s\nREADY=%s\n' "$result" "$rc" "$STAGE" "$MODE" "$HEAD" "$RUN_ID" "$READY"
      if ((safe)); then echo 'STOP_AND_CLEANUP=PASS'; else echo 'STOP_AND_CLEANUP=FAIL'; fi
      echo "PRIVATE_LOGS=$WORK/logs"
    } >"${WORK%/run}/REPORT.txt"
    cat "${WORK%/run}/REPORT.txt"
    exit "$rc"
  }
  trap cleanup EXIT
  trap 'STAGE=STOP_REQUESTED; exit 0' INT TERM HUP
  "$PY" - <<'PY'
import errno, os, socket
from pathlib import Path
assert os.getuid() != 0 and os.geteuid() != 0
assert all(int(x.split(':', 1)[1],16)==0 for x in Path('/proc/self/status').read_text().splitlines() if x.startswith('Cap'))
assert {x.split(':',1)[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in x} == {'lo'}
assert not Path('/run/postgresql').exists()
for family, address in ((socket.AF_INET, ('192.0.2.1', 53)), (socket.AF_INET6, ('2001:db8::1', 53))):
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as s: s.connect(address)
    except OSError as e: assert e.errno in (errno.ENETUNREACH, errno.EAFNOSUPPORT)
    else: raise AssertionError('external route')
PY
  STAGE=INITDB
  "$B/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync >"$WORK/logs/initdb.log"
  RUNNING=1
  "$B/pg_ctl" -D "$DATA" -l "$WORK/logs/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start >"$WORK/logs/start_db.log"
  PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
  STAGE=IDENTITY
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$DATA" && -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') && $("${PSQL[@]}" -d postgres -Atc 'SHOW server_version_num') == "$EXPECTED_NUM" ]]
  STAGE=SCHEMA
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
  { printf 'SET ROLE afisha_owner;\n'; cat "$REPO/db/out/afisha11_schema_full.sql"; } | "${PSQL[@]}" -d afisha_check >"$WORK/logs/schema.log"
  "${PSQL[@]}" -d afisha_check -f "$REPO/db/out/seed_demo.sql" >"$WORK/logs/seed.log"
  # Только после проверки идентичности именно этой новой базы.
  [[ $("${PSQL[@]}" -d afisha_check -Atc "SELECT current_database() || '|' || current_setting('data_directory') || '|' || current_setting('port') || '|' || current_setting('unix_socket_directories')") == "afisha_check|$DATA|$PGPORT|$PGHOST" ]]
  "${PSQL[@]}" -d afisha_check -c "UPDATE afisha.user_account SET two_factor_enabled=false,two_factor_secret_enc=NULL WHERE login='admin'"
  "${PSQL[@]}" -d afisha_check -c "UPDATE afisha.user_account SET must_change_password=true WHERE login='sofia'"
  STAGE=TLS
  openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=127.0.0.1' -addext 'subjectAltName=IP:127.0.0.1' \
    -keyout "$WORK/tls.key" -out "$CERT" >"$WORK/logs/openssl.log" 2>&1
  export AFISHA_DB_DSN="postgresql+psycopg://afisha_app@/afisha_check?host=$PGHOST&port=$PGPORT"
  export AFISHA_ENV=prod AFISHA_SCHEDULER=0 AFISHA_RATE_LIMIT=1000 AFISHA_AUTH_RATE_LIMIT=100
  export AFISHA_SECRET_KEY="$("$PY" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  export AFISHA_JWT_SECRET="$("$PY" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  export AFISHA_LOG_DIR="$WORK/app-logs" AFISHA_DATA_DIR="$WORK/app-data"
  STAGE=SERVER
  cd "$REPO/server"
  "$PY" -m uvicorn app.main:app --uds "$WORK/app.sock" --ssl-keyfile "$WORK/tls.key" --ssl-certfile "$CERT" --no-access-log >"$WORK/logs/server.log" 2>&1 & SERVER_PID=$!
  STAGE=READINESS
  "$PY" - "$WORK/app.sock" "$CERT" <<'PY'
import sys, time, httpx
transport = httpx.HTTPTransport(uds=sys.argv[1], verify=sys.argv[2])
with httpx.Client(transport=transport, base_url='https://127.0.0.1', timeout=2) as client:
    for _ in range(80):
        try:
            response = client.get('/api/v1/health/ready')
            if response.status_code == 200 and response.json()['schema_version'] == 'V019': break
        except httpx.TransportError: pass
        time.sleep(.25)
    else: raise SystemExit('readiness failed')
PY
  "$PY" - "$HEAD" "$RUN_ID" "$CERT" "$WORK/app.sock" "${WORK%/run}/manifest.json" <<'PYMANIFEST'
import hashlib, json, pathlib, sys
head, run_id, cert, sock, dest = sys.argv[1:]
data = {'head': head, 'run_id': run_id, 'public_cert': cert, 'cert_sha256': hashlib.sha256(pathlib.Path(cert).read_bytes()).hexdigest(), 'socket': sock}
pathlib.Path(dest).write_text(json.dumps(data) + '\n', encoding='utf-8')
PYMANIFEST
  STAGE=RUNNING; READY=PASS
  echo "READY_FOR_CLIENT=PASS"
  echo "SOCKET=$WORK/app.sock"
  echo "PUBLIC_CA=$CERT"
  echo "MANIFEST=${WORK%/run}/manifest.json"
  echo 'Сервер расходный. После проверки остановите этот терминал Ctrl+C.'
  # Не завершаем сервер, пока пользователь проводит проверку.
  if wait "$SERVER_PID"; then :; fi
  STAGE=SERVER_EXITED_UNEXPECTEDLY
  exit 1
fi
[[ $# == 2 || $# == 3 ]] || { echo 'usage: manual_server.sh EXPECTED_HEAD NEW_BASE [--agent-test]' >&2; exit 2; }
HEAD=$1; BASE=$(realpath -e "$2"); REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[[ $HEAD =~ ^[0-9a-f]{40}$ && $REPO == "$BASE/repo" && $(git -C "$REPO" rev-parse HEAD) == "$HEAD" && -z $(git -C "$REPO" status --porcelain) && $(stat -c %u "$BASE") == $(id -u) && $(id -u) != 0 ]] || { echo 'Нужны чистый клон exact HEAD и собственный отдельный каталог' >&2; exit 1; }
if [[ $# == 3 ]]; then
  [[ $3 == --agent-test && $(id -un) == user && $BASE == /home/user/afisha11/.agent-work/client-block1/a11ui.* ]] || exit 1
  MODE=agent-pg17; B=/home/user/afisha11/.agent-work/nuget/pg17/postgresql-17.11.0-x86_64-unknown-linux-gnu/bin; PY=/home/user/afisha11/.agent-work/nuget/server-venv/bin/python; EXPECTED_NUM=170011
else
  [[ $(id -un) == serv && $HOME == /home/serv && $BASE == /home/serv/a11ui.* && $(git -C "$REPO" remote get-url origin) == 'git@github.com:arturmorohin/afisha11.git' ]] || { echo 'Нужен serv, новый /home/serv/a11ui.* и SSH origin' >&2; exit 1; }
  MODE=debian13-pg17; B=/usr/lib/postgresql/17/bin; PY=/home/serv/afisha11-pr3-prepare/repo/.venv/bin/python; EXPECTED_NUM=170011
  . /etc/os-release
  [[ ${ID:-} == debian && ${VERSION_ID:-} == 13 && $("$PY" -c 'import sys;print(".".join(map(str,sys.version_info[:3])))') == 3.13.5 ]] || exit 1
fi
[[ ! -e $BASE/run && -x $PY ]] || { echo 'run уже существует или нет серверного Python' >&2; exit 1; }
for command in unshare mount ip setpriv openssl git; do command -v "$command" >/dev/null; done
for binary in postgres initdb pg_ctl psql; do [[ -x $B/$binary ]]; done
[[ $("$B/postgres" --version) =~ ^postgres\ \(PostgreSQL\)\ (16\.2|17\.11)([[:space:]]|$) ]] || exit 1
"$PY" -m pip check > /dev/null
"$PY" -c 'import httpx, uvicorn' || { echo "SERVER_VENV_MISSING_HTTPX_OR_UVICORN" >&2; exit 1; }
mkdir -m 700 "$BASE/run" "$BASE/run/socket" "$BASE/run/tmp" "$BASE/run/logs"
WORK="$BASE/run"
# unshare при отображении UID создаёт дочерний процесс: сигнал оболочке
# нужно явно доставить внутреннему runner, иначе БД останется работающей.
stop_requested=0
stop_runner() {
  stop_requested=1
  if [[ -s $WORK/runner.pid ]]; then
    local pid; read -r pid <"$WORK/runner.pid"
    [[ $pid =~ ^[0-9]+$ ]] && kill -TERM "$pid" 2>/dev/null || :
  fi
}
trap stop_runner INT TERM HUP
env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --mount --net --keep-caps /bin/bash "$0" --namespace "$REPO" "$WORK" "$B" "$PY" "$EXPECTED_NUM" "$HEAD" "$MODE" & child=$!
# Если сигнал пришёл во время запуска, дождаться pid и доставить его один раз.
while kill -0 "$child" 2>/dev/null && [[ ! -s $WORK/runner.pid && ! -e $BASE/REPORT.txt ]]; do
  if ((stop_requested)); then kill -TERM "$child" 2>/dev/null || :; break; fi
  sleep .1
done
if ((stop_requested)); then stop_runner; fi
rc=0
wait "$child" || rc=$?
# wait может прерваться trap-сигналом до окончания уборки.
if ((stop_requested)) && kill -0 "$child" 2>/dev/null; then rc=0; wait "$child" || rc=$?; fi
exit "$rc"
