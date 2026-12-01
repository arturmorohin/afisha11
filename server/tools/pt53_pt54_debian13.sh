#!/usr/bin/env bash
# Только отсутствующие доказательства ПТ-53/54 на новой расходной PG17 БД.
# Не обращается к пользовательской БД; не повторяет прежние приёмочные циклы.
set -Eeuo pipefail
umask 077
if [[ ${1:-} == --network ]]; then
  shift
  ip link set dev lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all /bin/bash "$0" --isolated "$@"
fi
if [[ ${1:-} == --isolated ]]; then
  shift
  WORK=$1 REPO=$2 VENV=$3 EXPECTED=$4
  B=/usr/lib/postgresql/17/bin
  export PGHOST="$WORK/check/socket" PGPORT=55432 PGUSER=serv TMPDIR="$WORK/check/tmp"
  PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
  RUNNING=0 STAGE=изоляция STATUS=не_завершено STOP=не_запускался PG15=не_проверен DATA="$WORK/check/data" LOG_SUFFIX=17
  cleanup() {
    local rc=$?
    trap - EXIT INT TERM HUP
    if (( RUNNING )); then
      if "$B/pg_ctl" -D "$DATA" status >"$WORK/check/logs/status.log" 2>&1; then
        if "$B/pg_ctl" -D "$DATA" -m fast -w stop >"$WORK/check/logs/stop.log" 2>&1; then STOP=остановлен
        else STOP=ОШИБКА_ОСТАНОВКИ; rc=1; fi
      else STOP=не_запущен; fi
    fi
    {
      printf 'HEAD=%s\nSTAGE=%s\nEXIT=%s\nCLUSTER=%s\n' "$EXPECTED" "$STAGE" "$rc" "$STOP"
      printf 'PYTEST=%s\nPG15=%s\n' "$STATUS" "$PG15"
      printf 'LOGS=%s/check/logs\n' "$WORK"
      if [[ -f "$WORK/check/artifacts/openapi.json" ]]; then
        printf 'OPENAPI_FILE=%s/check/artifacts/openapi.json\n' "$WORK"
        printf 'OPENAPI_SHA256=%s\n' "$(sha256sum "$WORK/check/artifacts/openapi.json" | awk '{print $1}')"
      fi
    } >"$WORK/check/REPORT.txt"
    cat "$WORK/check/REPORT.txt"
    exit "$rc"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM HUP
  "$VENV/bin/python" - <<'PY'
import errno, os, socket
from pathlib import Path
assert os.getuid() != 0 and os.geteuid() != 0
caps = [x.split(':', 1)[1].strip() for x in Path('/proc/self/status').read_text().splitlines() if x.startswith('Cap')]
assert caps and all(int(x, 16) == 0 for x in caps)
assert {x.split(':', 1)[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in x} == {'lo'}
with socket.socket() as server:
    server.bind(('127.0.0.1', 0)); server.listen()
    with socket.create_connection(server.getsockname(), timeout=2) as client:
        with server.accept()[0] as peer:
            client.sendall(b'x'); assert peer.recv(1) == b'x'
for family, dest in ((socket.AF_INET, ('192.0.2.1', 53)), (socket.AF_INET6, ('2001:db8::1', 53))):
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as s: s.connect(dest)
    except OSError as e: assert e.errno in (errno.ENETUNREACH, errno.EAFNOSUPPORT)
    else: raise AssertionError('external route present')
print('ISOLATION=ok')
PY
  STAGE=initdb
  "$B/initdb" -D "$WORK/check/data" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync >"$WORK/check/logs/initdb.log" 2>&1
  STAGE=запуск
  RUNNING=1
  "$B/pg_ctl" -D "$WORK/check/data" -l "$WORK/check/logs/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start >"$WORK/check/logs/start.log" 2>&1
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$WORK/check/data" ]]
  [[ -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]]
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW server_version') == 17.11* ]]
  STAGE=синтетическая_схема
  setup_database() {
  "${PSQL[@]}" -d postgres >"$WORK/check/logs/setup${LOG_SUFFIX}.log" 2>&1 <<'SQL'
CREATE ROLE afisha_owner LOGIN;
CREATE ROLE afisha_app LOGIN;
CREATE ROLE afisha_readonly LOGIN;
CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
CREATE DATABASE afisha_check OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
ALTER DATABASE afisha_check SET search_path=afisha,public;
REVOKE ALL ON DATABASE afisha_check FROM PUBLIC;
GRANT CONNECT ON DATABASE afisha_check TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
SQL
  "${PSQL[@]}" -d afisha_check >>"$WORK/check/logs/setup${LOG_SUFFIX}.log" 2>&1 <<'SQL'
CREATE EXTENSION pgcrypto;
CREATE EXTENSION pg_trgm;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
SQL
  { printf 'SET ROLE afisha_owner;\n'; cat "$REPO/db/out/afisha11_schema_full.sql"; } |
    "${PSQL[@]}" -d afisha_check >"$WORK/check/logs/schema${LOG_SUFFIX}.log" 2>&1
  }
  setup_database
  STAGE=pt53_pt54
  export AFISHA_TEST_DSN="postgresql+psycopg://afisha_app@/afisha_check?host=$PGHOST&port=$PGPORT"
  export AFISHA_OPENAPI_OUTPUT="$WORK/check/artifacts/openapi.json"
  cd "$REPO/server"
  set +e
  "$VENV/bin/python" -m pytest -q -ra tests/test_pt53_pt54_acceptance.py >"$WORK/check/logs/pytest.log" 2>&1
  test_rc=$?
  set -e
  STATUS=$("$VENV/bin/python" - "$WORK/check/logs/pytest.log" <<'PY'
import pathlib, re, sys
s = pathlib.Path(sys.argv[1]).read_text(encoding='utf8', errors='replace')
lines = [x.strip('= ') for x in s.splitlines() if re.search(r'\d+ (?:passed|failed|skipped)', x)]
print(lines[-1] if lines else 'нет_итога_см_журнал')
PY
  )
  # Продолжать PG15 даже при провале ПТ-53/54: проверки независимы.
  STAGE=остановка_PG17
  "$B/pg_ctl" -D "$DATA" -m fast -w stop >"$WORK/check/logs/stop17.log" 2>&1
  RUNNING=0 STOP=PG17_остановлен
  B15=/usr/lib/postgresql/15/bin
  if [[ -x "$B15/postgres" && -x "$B15/initdb" && -x "$B15/pg_ctl" && -x "$B15/psql" ]]; then
    PG15=начато
    B=$B15 DATA="$WORK/check/data15" LOG_SUFFIX=15
    PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
    export PATH="$B:/usr/bin:/bin"
    STAGE=PG15_initdb
    "$B/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync >"$WORK/check/logs/initdb15.log" 2>&1
    STAGE=PG15_запуск
    RUNNING=1
    "$B/pg_ctl" -D "$DATA" -l "$WORK/check/logs/postgres15.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start >"$WORK/check/logs/start15.log" 2>&1
    [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$DATA" ]]
    [[ -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]]
    [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW server_version') == 15.* ]]
    PG15_VERSION=$("${PSQL[@]}" -d postgres -Atc 'SHOW server_version')
    STAGE=PG15_схема
    setup_database
    "${PSQL[@]}" -d afisha_check -f "$REPO/db/tests/clean_install_test.sql" >"$WORK/check/logs/clean15.log" 2>&1
    STAGE=PG15_upgrade
    "$VENV/bin/python" "$REPO/db/tests/v017_to_v018_acceptance.py" --admin-user "$PGUSER" >"$WORK/check/logs/upgrade15.log" 2>&1
    STAGE=PG15_регрессия
    export AFISHA_TEST_DSN="postgresql+psycopg://afisha_app@/afisha_check?host=$PGHOST&port=$PGPORT"
    "$VENV/bin/python" -m pytest -q -ra tests/test_pt59_event_boundaries.py tests/test_organizer_events.py::test_title_and_description_are_trimmed_and_limits_are_exact tests/test_external_sync.py::test_external_source_can_publish_short_title_and_missing_description tests/test_external_sync.py::test_external_title_raw_limit_is_checked_without_truncation >"$WORK/check/logs/pytest15.log" 2>&1
    PG15_SUMMARY=$("$VENV/bin/python" - "$WORK/check/logs/pytest15.log" <<'PY15'
import pathlib, re, sys
text = pathlib.Path(sys.argv[1]).read_text(encoding='utf8', errors='replace')
lines = [x.strip('= ') for x in text.splitlines() if re.search(r'\d+ passed', x)]
if not lines or re.search(r'\d+ skipped', lines[-1]): raise SystemExit('PG15: нет итогов или есть пропуск')
print(lines[-1])
PY15
    )
    PG15="успешно_${PG15_VERSION}; ${PG15_SUMMARY}"
  else
    PG15=пропуск_бинарные_файлы_отсутствуют
  fi
  if (( test_rc )); then
    "$VENV/bin/python" - "$WORK/check/logs/pytest.log" <<'PYTEST_REPORT'
import pathlib, re, sys
for line in pathlib.Path(sys.argv[1]).read_text(encoding='utf8', errors='replace').splitlines():
    m = re.match(r'^FAILED (tests/[A-Za-z0-9_./:\[\]-]+)', line)
    if m: print('FAILED_TEST=' + m.group(1))
PYTEST_REPORT
    exit "$test_rc"
  fi
  [[ $STATUS == *'5 passed'* && $STATUS != *'skipped'* && -s $AFISHA_OPENAPI_OUTPUT ]] || { echo 'Тесты пропущены или артефакт не создан' >&2; exit 1; }
  STAGE=завершено
  exit 0
fi
if [[ $# != 3 ]]; then echo 'Использование: bash pt53_pt54_debian13.sh HEAD VENV WORK' >&2; exit 2; fi
EXPECTED=$1 VENV=$(realpath -e "$2") WORK=$(realpath -e "$3")
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[[ $(id -un) == serv && $(id -u) != 0 && $HOME == /home/serv ]] || { echo 'Нужен обычный пользователь serv' >&2; exit 1; }
[[ $EXPECTED =~ ^[0-9a-f]{40}$ && $WORK == /home/serv/afisha11-pt53-pt54-* && $REPO == "$WORK/repo" ]] || { echo 'Неверный HEAD или каталог' >&2; exit 1; }
[[ $(git -C "$REPO" rev-parse HEAD) == "$EXPECTED" && -z $(git -C "$REPO" status --porcelain) ]] || { echo 'HEAD или чистота не совпадают' >&2; exit 1; }
[[ -x "$VENV/bin/python" && ! -e "$WORK/check" ]] || { echo 'Venv отсутствует или каталог уже занят' >&2; exit 1; }
. /etc/os-release
[[ ${ID:-} == debian && ${VERSION_ID:-} == 13 ]] || { echo 'Нужен Debian 13' >&2; exit 1; }
for cmd in unshare setpriv ip git realpath locale sha256sum awk; do command -v "$cmd" >/dev/null; done
locale -a | grep -Ei '^C\.(utf8|utf-8)$' >/dev/null || { echo 'Нет C.UTF-8' >&2; exit 1; }
for cmd in postgres initdb pg_ctl psql; do [[ -x /usr/lib/postgresql/17/bin/$cmd ]]; done
[[ $(/usr/lib/postgresql/17/bin/postgres --version) == *' 17.11'* ]] || { echo 'Нужен PostgreSQL 17.11' >&2; exit 1; }
"$VENV/bin/python" - "$REPO/server/requirements.txt" "$REPO/server/requirements-dev.txt" <<'PY'
import importlib.metadata as m, pathlib, re, sys
assert sys.version_info[:3] == (3, 13, 5), sys.version
for file in sys.argv[1:]:
    for raw in pathlib.Path(file).read_text(encoding='utf8').splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line or line.startswith('-r ') or 'sys_platform == "win32"' in line: continue
        match = re.fullmatch(r'([A-Za-z0-9_.-]+)(?:\[[^]]+\])?==([^; ]+)', line)
        if not match: raise SystemExit('неизвестное требование: ' + line)
        name, expected = match.groups()
        if m.version(name) != expected: raise SystemExit('версия зависимости не совпадает: ' + name)
for name in ('fastapi', 'pydantic', 'sqlalchemy', 'psycopg', 'pytest', 'httpx', 'pypdf', 'openpyxl'):
    __import__(name)
print('PRECONDITIONS=ok')
PY
mkdir -m 700 "$WORK/check" "$WORK/check/socket" "$WORK/check/tmp" "$WORK/check/logs" "$WORK/check/artifacts"
printf 'HEAD=%s\nSTAGE=создание_изоляции\nEXIT=не_завершено\nCLUSTER=не_запускался\nPG15=не_проверен\n' "$EXPECTED" >"$WORK/check/REPORT.txt"
env -i HOME=/home/serv USER=serv LOGNAME=serv PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --net --keep-caps /bin/bash "$0" --network "$WORK" "$REPO" "$VENV" "$EXPECTED" || {
  code=$?
  echo "Запуск не завершён, отчёт: $WORK/check/REPORT.txt" >&2
  exit "$code"
}
