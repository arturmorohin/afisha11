#!/usr/bin/env bash
# Штатное приложение без HTML-обёртки. Раздельные статусы HTTP и браузера.
set -Eeuo pipefail
umask 077
source "$(dirname "${BASH_SOURCE[0]}")/pg_version.sh"
if [[ ${1:-} == --network ]]; then
  shift; ip link set lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all /bin/bash "$0" --inside "$@"
fi
if [[ ${1:-} == --inside ]]; then
  shift; MODE=$1 WORK=$2 REPO=$3 B=$4 V=$5
  export PGHOST="$WORK/check/socket" PGPORT=55444 PGUSER="$(id -un)" TMPDIR="$WORK/check/tmp" PATH="$B:$PATH"
  DATA="$WORK/check/data"; RUNNING=0; SERVER_PID=
  mark() { printf '%s %s\n' "$2" "$3" >"$WORK/check/status/$1"; }
  run() { local n=$1 rc=0; shift; "$@" >"$WORK/check/logs/$n.log" 2>&1 || rc=$?; if ((rc)); then mark "$n" FAIL "$rc"; return "$rc"; fi; mark "$n" PASS 0; }
  cleanup() {
    local rc=$? s=0; trap - EXIT INT TERM HUP
    if [[ -n $SERVER_PID ]]; then
      if kill -0 "$SERVER_PID" 2>/dev/null; then kill -TERM "$SERVER_PID" 2>/dev/null || s=$?; fi
      wait "$SERVER_PID" 2>/dev/null || :
      if ((s)); then mark stop_server FAIL "$s"; rc=1; else mark stop_server PASS 0; fi
    fi
    if ((RUNNING)); then
      if "$B/pg_ctl" -D "$DATA" status >"$WORK/check/logs/status.log" 2>&1; then
        s=0; "$B/pg_ctl" -D "$DATA" -m fast -w stop >"$WORK/check/logs/stop_db.log" 2>&1 || s=$?
        if ((s)); then mark stop_db FAIL "$s"; rc=1; else mark stop_db PASS 0; fi
      elif [[ -s "$DATA/postmaster.pid" ]]; then mark stop_db FAIL 1; rc=1
      else mark stop_db PASS 0; fi
    fi
    exit "$rc"
  }
  trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' TERM HUP
  mark network PASS 0
  run isolation "$V/bin/python" - <<'PY'
import errno,os,socket
from pathlib import Path
assert os.getuid() and os.geteuid()
assert all(int(x.split(':',1)[1].strip(),16)==0 for x in Path('/proc/self/status').read_text().splitlines() if x.startswith('Cap'))
assert {x.split(':',1)[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in x}=={'lo'}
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
  run start_db "$B/pg_ctl" -D "$DATA" -l "$WORK/check/logs/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start
  PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$DATA" && -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]] || { mark identity FAIL 1; exit 1; }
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
  { printf 'SET ROLE afisha_owner;\n'; cat "$REPO/db/out/afisha11_schema_full.sql"; } >"$WORK/check/tmp/schema.sql"
  run schema "${PSQL[@]}" -d afisha_check -f "$WORK/check/tmp/schema.sql"
  export AFISHA_DB_DSN="postgresql+psycopg://afisha_app@/afisha_check?host=$PGHOST&port=$PGPORT"
  export AFISHA_ENV=dev AFISHA_SCHEDULER=0 AFISHA_RATE_LIMIT=0 AFISHA_AUTH_RATE_LIMIT=0
  export AFISHA_SECRET_KEY="$("$V/bin/python" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  export AFISHA_JWT_SECRET="$("$V/bin/python" -c 'import secrets;print(secrets.token_urlsafe(32))')"
  export AFISHA_LOG_DIR="$WORK/check/app-logs" AFISHA_DATA_DIR="$WORK/check/data-files"
  cd "$REPO/server"
  "$V/bin/python" -m uvicorn app.main:app --uds "$WORK/check/app.sock" --no-access-log >"$WORK/check/logs/server.log" 2>&1 & SERVER_PID=$!
  run fixture "$V/bin/python" "$REPO/server/tools/pt53_native_fixture.py" create "$WORK"
  mark stock_http PASS 0
  neg_rc=0; "$V/bin/python" "$REPO/server/tools/pt53_native_fixture.py" verify "$WORK" >"$WORK/check/logs/negative_verify.log" 2>&1 || neg_rc=$?
  if [[ $neg_rc != 1 ]] || ! grep -Fxq 'FIXTURE=FAIL error=ExpectedChangeMissing' "$WORK/check/logs/negative_verify.log"; then mark negative_verify FAIL 1; exit 1; fi
  mark negative_verify PASS 0
  if [[ $MODE == automatic ]]; then
    run automatic "$V/bin/python" "$REPO/server/tools/pt53_native_fixture.py" automatic "$WORK"
    mark verify PASS 0
    exit 0
  fi
  cat <<EOF
Штатный FastAPI, расходная БД и закрытый Unix-сокет; HTML не изменён.
На компьютере с браузером откройте отдельный терминал и SSH-туннель:
  ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18765:$WORK/check/app.sock serv@АДРЕС_DEBIAN
Не закрывая туннель, откройте http://127.0.0.1:18765/api/v1/docs
Браузер (не Debian-сервер) должен получить JS/CSS с CDN. В DevTools Network проверьте успешную загрузку JS/CSS и /api/v1/openapi.json и наличие списка методов. При недоступности CDN — NOT RUN, а не дефект.
Только в локальном терминале Debian прочитайте временные тестовые данные:
  cat $WORK/check/credentials.txt
Никому не отправляйте пароль или токен. В Swagger выполните POST /auth/login с этими данными, скопируйте access_token. В Authorize вставьте только токен, без слова Bearer. Затем PATCH /me → Try it out, тело:
  {"full_name":"Проверенный профиль ПТ-53"}
Execute один раз: HTTP 200, full_name равен значению выше.
В том же браузерном сеансе откройте http://127.0.0.1:18765/api/v1/redoc ; проверьте, что методы отображаются, а в Network успешно загружены CDN JS и /api/v1/openapi.json.
При Ctrl+C стенд останавливает свои процессы. Туннель закройте отдельно.
EOF
  swagger=; redoc=
  if ! read -r -p 'Swagger: PASS / FAIL / NOT RUN: ' swagger; then swagger='NOT RUN'; fi
  if ! read -r -p 'ReDoc: PASS / FAIL / NOT RUN: ' redoc; then redoc='NOT RUN'; fi
  result=0
  case $swagger in
    PASS) mark browser_swagger PASS 0; if ! run verify "$V/bin/python" "$REPO/server/tools/pt53_native_fixture.py" verify "$WORK"; then result=1; fi ;;
    FAIL) mark browser_swagger FAIL 1; result=1 ;;
    *) mark browser_swagger NOT_RUN -; result=3 ;;
  esac
  case $redoc in
    PASS) mark browser_redoc PASS 0 ;;
    FAIL) mark browser_redoc FAIL 1; result=1 ;;
    *) mark browser_redoc NOT_RUN -; if ((result == 0)); then result=3; fi ;;
  esac
  exit "$result"
fi

if [[ $# != 4 || ($1 != browser && $1 != automatic) ]]; then echo 'usage: pt53_native_stand.sh browser|automatic HEAD WORK PG_BIN' >&2; exit 2; fi
MODE=$1 EXPECTED=$2 WORK=$(realpath -e "$3") B=$(realpath -e "$4")
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
if [[ $MODE == browser ]]; then
  [[ $(id -un) == serv && $HOME == /home/serv && $WORK == /home/serv/afisha11-native-* && $B == /usr/lib/postgresql/17/bin ]] || { echo 'Нужен serv, /home/serv/afisha11-native-* и PG17' >&2; exit 1; }
  V=/home/serv/afisha11-pr3-prepare/repo/.venv
else
  [[ $WORK == /home/user/afisha11/.agent-work/* && $(id -un) == user ]] || { echo 'automatic разрешён только в песочнице' >&2; exit 1; }
  V=/home/user/afisha11/.agent-work/pt262855/venv
fi
[[ $EXPECTED =~ ^[0-9a-f]{40}$ && $REPO == "$WORK/repo" && $(git -C "$REPO" rev-parse HEAD) == "$EXPECTED" && -z $(git -C "$REPO" status --porcelain) && ! -e "$WORK/check" ]] || { echo 'Неверные HEAD, чистота или каталог' >&2; exit 1; }
for cmd in unshare setpriv ip git realpath; do command -v "$cmd" >/dev/null; done
for cmd in postgres initdb pg_ctl psql; do [[ -x $B/$cmd ]]; done
[[ -x $V/bin/python ]]
mkdir -m 700 "$WORK/check" "$WORK/check/socket" "$WORK/check/tmp" "$WORK/check/logs" "$WORK/check/status"
mark() { printf '%s %s\n' "$2" "$3" >"$WORK/check/status/$1"; }
report() {
  local rc=$? n state code; trap - EXIT INT TERM HUP
  {
    echo "HEAD=$EXPECTED"; "$V/bin/python" --version; "$B/postgres" --version
    for n in preconditions network isolation initdb start_db identity roles extensions schema fixture stock_http negative_verify automatic browser_swagger browser_redoc verify stop_server stop_db; do
      state=NOT_RUN; code=-; if [[ -f "$WORK/check/status/$n" ]]; then read -r state code <"$WORK/check/status/$n"; fi
      [[ $state != NOT_RUN ]] || state='NOT RUN'; echo "$n=$state CODE=$code"
    done
    echo "EXIT=$rc"; echo "LOGS=$WORK/check/logs"
  } >"$WORK/check/REPORT.txt"
  cat "$WORK/check/REPORT.txt"; exit "$rc"
}
trap report EXIT; trap 'exit 130' INT; trap 'exit 143' TERM HUP
if [[ $MODE == browser ]]; then
  . /etc/os-release
  [[ ${ID:-} == debian && ${VERSION_ID:-} == 13 && $("$V/bin/python" -c 'import sys; print(".".join(map(str,sys.version_info[:3])))') == 3.13.5 ]] && pg_legacy_version_is "$("$B/postgres" --version)" 17.11 || { mark preconditions FAIL 1; exit 1; }
fi
if ! "$V/bin/python" - "$REPO/server/requirements.txt" "$REPO/server/requirements-dev.txt" >"$WORK/check/logs/preconditions.log" 2>&1 <<'PY'
import importlib.metadata as m,pathlib,re,sys
for file in sys.argv[1:]:
 for raw in pathlib.Path(file).read_text(encoding='utf8').splitlines():
  line=raw.split('#',1)[0].strip()
  if not line or line.startswith('-r ') or 'sys_platform == "win32"' in line:continue
  match=re.fullmatch(r'([A-Za-z0-9_.-]+)(?:\[[^]]+\])?==([^; ]+)',line)
  if not match or m.version(match[1])!=match[2]:raise SystemExit('несовместимые требования')
for name in ('fastapi','pydantic','sqlalchemy','psycopg','pytest','httpx','uvicorn'):__import__(name)
PY
then mark preconditions FAIL 1; exit 1; fi
mark preconditions PASS 0
rc=0
env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --net --keep-caps /bin/bash "$0" --network "$MODE" "$WORK" "$REPO" "$B" "$V" || rc=$?
if [[ ! -f "$WORK/check/status/network" ]]; then mark network FAIL "$rc"; fi
exit "$rc"
