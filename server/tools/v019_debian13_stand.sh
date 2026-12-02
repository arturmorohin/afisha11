#!/usr/bin/env bash
# Адресный V019: используем существующие db/tests/v019_acceptance.py, pytest и health probe.
# Только отдельный каталог/кластер; system PG, сеть и рабочая БД не используются.
set -Eeuo pipefail
umask 077

if [[ ${1:-} == --network ]]; then
  shift
  REPO=$1 WORK=$2 B=$3 PY=$4
  BASE=${WORK%/check}; VENV=${PY%/bin/python}
  # Сначала открываем только два допустимых дерева, затем скрываем домашний
  # каталог и системные Unix-сокеты в отдельном mount namespace.
  exec 3<"$BASE" 4<"$VENV"
  mount --make-rprivate /
  mount -t tmpfs -o "uid=$(id -u),gid=$(id -g),mode=700" tmpfs "$HOME"
  mkdir -p "$BASE" "$VENV"
  mount -c --bind "/proc/$$/fd/3" "$BASE"
  mount -c --bind "/proc/$$/fd/4" "$VENV"
  mount -o remount,bind,ro "$VENV"
  exec 3<&- 4<&-
  mount -t tmpfs -o "uid=$(id -u),gid=$(id -g),mode=700" tmpfs /tmp
  mount -t tmpfs -o "uid=$(id -u),gid=$(id -g),mode=700" tmpfs /run
  cd "$REPO"
  ip link set dev lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all /bin/bash "$0" --inside "$@"
fi

if [[ ${1:-} == --inside ]]; then
  shift
  REPO=$1 WORK=$2 B=$3 PY=$4 EXPECTED_NUM=$5
  export PGHOST="$WORK/socket" PGPORT=55442 PGUSER="$(id -un)" TMPDIR="$WORK/tmp" PATH="$B:/usr/bin:/bin"
  DATA="$WORK/data"; RUNNING=0; SERVER_PID=
  mark() { printf '%s %s\n' "$2" "$3" >"$WORK/status/$1"; }
  run() {
    local name=$1 rc=0; shift
    "$@" >"$WORK/logs/$name.log" 2>&1 || rc=$?
    if ((rc)); then mark "$name" FAIL "$rc"; return "$rc"; fi
    mark "$name" PASS 0
  }
  cleanup() {
    local rc=$? stop_rc=0 safe=1; trap - EXIT HUP INT TERM
    if [[ -n $SERVER_PID ]]; then
      if kill -0 "$SERVER_PID" 2>/dev/null; then kill -TERM "$SERVER_PID" 2>/dev/null || stop_rc=$?; fi
      wait "$SERVER_PID" 2>/dev/null || :
      if ((stop_rc)) || kill -0 "$SERVER_PID" 2>/dev/null; then mark stop_server FAIL 1; rc=1; safe=0
      else mark stop_server PASS 0; fi
    fi
    if ((RUNNING)); then
      if "$B/pg_ctl" -D "$DATA" status >"$WORK/logs/pg-status-before-stop.log" 2>&1; then
        stop_rc=0; "$B/pg_ctl" -D "$DATA" -m fast -w stop >"$WORK/logs/pg-stop.log" 2>&1 || stop_rc=$?
        if ((stop_rc)); then mark stop_db FAIL "$stop_rc"; rc=1; safe=0; else mark stop_db PASS 0; fi
      elif [[ -s "$DATA/postmaster.pid" ]]; then mark stop_db FAIL 1; rc=1; safe=0
      else mark stop_db PASS 0; fi
    fi
    if ((safe)) && [[ ! -e "$DATA/postmaster.pid" ]]; then
      # Удаляются только собственные каталоги, созданные в новом WORK/check.
      if rm -rf -- "$DATA" "$WORK/tmp" "$WORK/app-data" "$WORK/app-logs"; then mark cleanup PASS 0
      else mark cleanup FAIL 1; rc=1; fi
    else mark cleanup 'NOT_RUN' 1; rc=1; fi
    exit "$rc"
  }
  trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' HUP TERM
  mark network PASS 0
  run isolation "$PY" - <<'PY'
import errno, os, socket
from pathlib import Path
assert os.getuid() != 0 and os.geteuid() != 0
caps = [x.split(':',1)[1].strip() for x in Path('/proc/self/status').read_text().splitlines() if x.startswith('Cap')]
assert caps and all(int(x,16)==0 for x in caps)
assert not Path('/run/postgresql').exists()
assert ' - tmpfs ' in next(x for x in Path('/proc/self/mountinfo').read_text().splitlines() if x.split()[4] == '/run')
assert {x.split(':',1)[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in x} == {'lo'}
with socket.socket() as server:
    server.bind(('127.0.0.1',0)); server.listen()
    with socket.create_connection(server.getsockname(),timeout=2) as client:
        with server.accept()[0] as peer:
            client.sendall(b'x'); assert peer.recv(1)==b'x'
for family, dest in ((socket.AF_INET,('192.0.2.1',53)), (socket.AF_INET6,('2001:db8::1',53))):
    try:
        with socket.socket(family,socket.SOCK_DGRAM) as s: s.connect(dest)
    except OSError as e: assert e.errno in (errno.ENETUNREACH, errno.EAFNOSUPPORT)
    else: raise AssertionError('external route')
PY
  run initdb "$B/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync
  RUNNING=1
  run start_db "$B/pg_ctl" -D "$DATA" -l "$WORK/logs/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start
  PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
  if [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') != "$DATA" ]] ||
     [[ -n $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]] ||
     [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW server_version_num') != "$EXPECTED_NUM" ]]; then
    mark identity FAIL 1; exit 1
  fi
  mark identity PASS 0
  run roles "${PSQL[@]}" -d postgres <<'SQL'
CREATE ROLE afisha_owner LOGIN; CREATE ROLE afisha_app LOGIN; CREATE ROLE afisha_readonly LOGIN; CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
CREATE DATABASE afisha_check OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
ALTER DATABASE afisha_check SET search_path=afisha,public;
REVOKE ALL ON DATABASE afisha_check FROM PUBLIC;
GRANT CONNECT ON DATABASE afisha_check TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
SQL
  run extensions "${PSQL[@]}" -d afisha_check <<'SQL'
CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
SQL
  { printf 'SET ROLE afisha_owner;\n'; cat "$REPO/db/out/afisha11_schema_full.sql"; } >"$WORK/tmp/schema.sql"
  run schema "${PSQL[@]}" -d afisha_check -f "$WORK/tmp/schema.sql"
  run clean_sql "${PSQL[@]}" -d afisha_check -f "$REPO/db/tests/clean_install_test.sql"
  run migration "$PY" "$REPO/db/tests/v019_acceptance.py"
  export AFISHA_TEST_DSN="postgresql+psycopg://afisha_app@/afisha_check?host=$PGHOST&port=$PGPORT"
  cd "$REPO/server"
  run pytest "$PY" -m pytest -q -ra -s tests/test_pt27_event_freshness.py \
    tests/test_pt27_pt29_pt30_transport.py::test_error_log_masks_credential_in_database_url \
    tests/test_pt27_pt29_pt30_transport.py::test_known_uri_userinfo_is_masked_but_host_preserved
  run pytest_summary "$PY" - "$WORK/logs/pytest.log" "$WORK/status/pytest-counts" <<'PY'
import pathlib,re,sys
text=pathlib.Path(sys.argv[1]).read_text(encoding='utf8',errors='replace')
lines=[x for x in text.splitlines() if re.search(r'\b\d+ passed\b',x)]
if not lines or not re.search(r'\b7 passed\b',lines[-1]) or re.search(r'\d+ (?:skipped|failed|error)',lines[-1]):
    raise SystemExit('expected 7 passed and 0 skipped/failed/errors')
warning=re.search(r'(\d+) warnings?',lines[-1])
pathlib.Path(sys.argv[2]).write_text('PASSED=7 SKIPPED=0 WARNINGS='+ (warning.group(1) if warning else '0')+'\n')
PY
  export AFISHA_DB_DSN="$AFISHA_TEST_DSN" AFISHA_ENV=prod AFISHA_SCHEDULER=0 AFISHA_RATE_LIMIT=100 AFISHA_AUTH_RATE_LIMIT=10
  export AFISHA_SECRET_KEY="$("$PY" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  export AFISHA_JWT_SECRET="$("$PY" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  export AFISHA_LOG_DIR="$WORK/app-logs" AFISHA_DATA_DIR="$WORK/app-data"
  "$PY" -m uvicorn app.main:app --uds "$WORK/app.sock" --no-access-log >"$WORK/logs/server.log" 2>&1 & SERVER_PID=$!
  run health "$PY" "$REPO/server/tools/health_uds_probe.py" "$WORK/app.sock"
  exit 0
fi

if [[ $# != 2 && $# != 5 ]]; then echo 'usage: v019_debian13_stand.sh HEAD WORK [--agent-test PG_BIN PYTHON]' >&2; exit 2; fi
EXPECTED=$1; BASE=$(realpath -e "$2"); REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[[ $EXPECTED =~ ^[0-9a-f]{40}$ && $REPO == "$BASE/repo" && -d $BASE && ! -L $BASE && $(stat -c %u "$BASE") == $(id -u) && $(id -u) != 0 ]] || { echo 'Неверный HEAD или расходный каталог' >&2; exit 1; }
MODE=debian13; B=/usr/lib/postgresql/17/bin; PY=/home/serv/afisha11-pr3-prepare/repo/.venv/bin/python; EXPECTED_NUM=170011
if [[ $# == 5 ]]; then
  [[ $3 == --agent-test && $(id -un) == user && $BASE == /home/user/afisha11/.agent-work/final-server/a11v019.* ]] || { echo 'agent-test только в песочнице агента' >&2; exit 1; }
  MODE=agent-pg16; B=$(realpath -e "$4"); PY=$(realpath -sm "$5"); EXPECTED_NUM=160002
else
  [[ $(id -un) == serv && $HOME == /home/serv && $BASE == /home/serv/a11v019.* ]] || { echo 'Нужен serv и новый /home/serv/a11v019.*' >&2; exit 1; }
fi
[[ ! -e "$BASE/check" ]] || { echo 'Каталог check уже существует' >&2; exit 1; }
mkdir -m 700 "$BASE/check" "$BASE/check/socket" "$BASE/check/tmp" "$BASE/check/logs" "$BASE/check/status"
WORK="$BASE/check"
mark() { printf '%s %s\n' "$2" "$3" >"$WORK/status/$1"; }
report() {
  local rc=$? name state code; trap - EXIT HUP INT TERM
  {
    printf 'HEAD=%s\nMODE=%s\n' "$EXPECTED" "$MODE"
    [[ ! -f $WORK/status/versions ]] || cat "$WORK/status/versions"
    for name in preconditions network isolation initdb start_db identity roles extensions schema clean_sql migration pytest pytest_summary health stop_server stop_db cleanup; do
      state=NOT_RUN; code=-; [[ ! -f $WORK/status/$name ]] || read -r state code <"$WORK/status/$name"
      printf '%s=%s CODE=%s\n' "$name" "$state" "$code"
    done
    local first_missing=1 migration_state=NOT_RUN
    [[ ! -f $WORK/status/migration ]] || read -r migration_state _ <"$WORK/status/migration"
    for name in clean_verify v018_synthetic_events upgrade_data_acl_null repeat_up guard_atomic down_up_verify; do
      if [[ -f $WORK/logs/migration.log ]] && grep -Fxq "V019_STEP=$name PASS" "$WORK/logs/migration.log"; then echo "v019_$name=PASS"
      elif [[ $migration_state == FAIL && $first_missing == 1 ]]; then echo "v019_$name=FAIL"; first_missing=0
      else echo "v019_$name=NOT_RUN"; fi
    done
    [[ ! -f $WORK/status/pytest-counts ]] || cat "$WORK/status/pytest-counts"
    echo 'FULL_PYTEST=NOT_RUN (не требуется)'
    echo 'BROWSER=NOT_RUN (не требуется)'
    echo "EXIT=$rc"
    echo "PRIVATE_LOGS=$WORK/logs (не передавать без проверки)"
  } >"$BASE/REPORT.txt"
  cat "$BASE/REPORT.txt"
  exit "$rc"
}
trap report EXIT; trap 'exit 130' INT; trap 'exit 143' HUP TERM
# Все проверки до запуска initdb; используем только существующий venv.
if [[ $(git -C "$REPO" rev-parse HEAD) != "$EXPECTED" || -n $(git -C "$REPO" status --porcelain) || ! -x "$PY" ]]; then mark preconditions FAIL 1; exit 1; fi
if [[ $MODE == debian13 ]]; then
  . /etc/os-release
  if [[ ${ID:-} != debian || ${VERSION_ID:-} != 13 || $(git -C "$REPO" remote get-url origin) != 'git@github.com:arturmorohin/afisha11.git' ]]; then mark preconditions FAIL 1; exit 1; fi
fi
for cmd in unshare ip setpriv mount git realpath locale sha256sum; do command -v "$cmd" >/dev/null || { mark preconditions FAIL 1; exit 1; }; done
for cmd in postgres initdb pg_ctl psql pg_dump; do [[ -x $B/$cmd ]] || { mark preconditions FAIL 1; exit 1; }; done
if ! "$PY" - "$MODE" "$REPO/server/requirements.txt" "$REPO/server/requirements-dev.txt" >"$WORK/logs/preconditions.log" 2>&1 <<'PY'
import importlib.metadata as m, pathlib, re, sys
mode=sys.argv[1]
assert sys.version_info[:3] == ((3,13,5) if mode=='debian13' else (3,11,2))
for file in sys.argv[2:]:
    for raw in pathlib.Path(file).read_text(encoding='utf8').splitlines():
        line=raw.split('#',1)[0].strip()
        if not line or line.startswith('-r ') or 'sys_platform == "win32"' in line: continue
        match=re.fullmatch(r'([A-Za-z0-9_.-]+)(?:\[[^]]+\])?==([^; ]+)',line)
        if not match: raise SystemExit('неизвестное требование')
        name, expected=match.groups()
        if m.version(name)!=expected: raise SystemExit('версия зависимости не совпадает: '+name)
for name in ('fastapi','pydantic','sqlalchemy','psycopg','pytest','httpx','pypdf','openpyxl'):
    __import__(name)
PY
then mark preconditions FAIL 1; exit 1; fi
if ! "$PY" -m pip check >>"$WORK/logs/preconditions.log" 2>&1; then mark preconditions FAIL 1; exit 1; fi
VERSION=$("$B/postgres" --version)
if [[ $MODE == debian13 && ! $VERSION =~ ^postgres\ \(PostgreSQL\)\ 17\.11([[:space:]]|$) ]] ||
   [[ $MODE == agent-pg16 && ! $VERSION =~ ^postgres\ \(PostgreSQL\)\ 16\.2([[:space:]]|$) ]]; then mark preconditions FAIL 1; exit 1; fi
printf 'PYTHON=%s\nPOSTGRES=%s\n' "$("$PY" --version 2>&1)" "$VERSION" >"$WORK/status/versions"
mark preconditions PASS 0
rc=0
env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --mount --net --keep-caps /bin/bash "$0" --network "$REPO" "$WORK" "$B" "$PY" "$EXPECTED_NUM" || rc=$?
if [[ ! -f $WORK/status/network ]]; then mark network FAIL "$rc"; fi
exit "$rc"
