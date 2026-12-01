#!/usr/bin/env bash
# НЕ ГОТОВ К ЗАПУСКУ: сначала требуется сгенерировать и проверить server/openapi.json.
# Диагностические проверки ПТ-53/54; основной кластер и пользовательские БД не используются.
set -Eeuo pipefail
umask 077

if [[ ${1:-} == --network ]]; then
  shift
  ip link set dev lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all /bin/bash "$0" --isolated "$@"
fi

if [[ ${1:-} == --isolated ]]; then
  shift
  WORK=$1 REPO=$2 VENV=$3
  B=/usr/lib/postgresql/17/bin
  DATA="$WORK/check/data"
  export PGHOST="$WORK/check/socket" PGPORT=55432 PGUSER=serv TMPDIR="$WORK/check/tmp"
  PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
  RUNNING=0
  printf 'PASS 0\n' >"$WORK/check/status/network"
  mark() { printf '%s %s\n' "$2" "$3" >"$WORK/check/status/$1"; }
  cleanup_inner() {
    local rc=$? stop_rc=0
    trap - EXIT HUP INT TERM
    if (( RUNNING )); then
      if "$B/pg_ctl" -D "$DATA" status >"$WORK/check/logs/status.log" 2>&1; then
        "$B/pg_ctl" -D "$DATA" -m fast -w stop >"$WORK/check/logs/stop.log" 2>&1 || stop_rc=$?
        if (( stop_rc )); then mark stop FAIL "$stop_rc"; rc=1; else mark stop PASS 0; fi
      elif [[ -s "$DATA/postmaster.pid" ]]; then
        # Статус не подтверждён: нельзя объявить процесс остановленным.
        mark stop FAIL 1; rc=1
      else
        mark stop PASS 0
      fi
    fi
    exit "$rc"
  }
  trap cleanup_inner EXIT
  trap 'exit 130' INT
  trap 'exit 143' HUP TERM
  run() {
    local name=$1 rc=0
    shift
    "$@" >"$WORK/check/logs/$name.log" 2>&1 || rc=$?
    if (( rc )); then mark "$name" FAIL "$rc"; return "$rc"; fi
    mark "$name" PASS 0
  }
  run isolation "$VENV/bin/python" -c '
import errno, os, socket
from pathlib import Path
assert os.getuid() != 0 and os.geteuid() != 0
caps = [x.split(":", 1)[1].strip() for x in Path("/proc/self/status").read_text().splitlines() if x.startswith("Cap")]
assert caps and all(int(x, 16) == 0 for x in caps)
assert {x.split(":", 1)[0].strip() for x in Path("/proc/net/dev").read_text().splitlines()[2:] if ":" in x} == {"lo"}
with socket.socket() as server:
    server.bind(("127.0.0.1", 0)); server.listen()
    with socket.create_connection(server.getsockname(), timeout=2) as client:
        with server.accept()[0] as peer:
            client.sendall(b"x"); assert peer.recv(1) == b"x"
for family, dest in ((socket.AF_INET, ("192.0.2.1", 53)), (socket.AF_INET6, ("2001:db8::1", 53))):
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as s: s.connect(dest)
    except OSError as e: assert e.errno in (errno.ENETUNREACH, errno.EAFNOSUPPORT)
    else: raise AssertionError("external route present")
'
  run initdb "$B/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync
  RUNNING=1
  run start "$B/pg_ctl" -D "$DATA" -l "$WORK/check/logs/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start
  if [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') != "$DATA" ]] ||
     [[ -n $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]] ||
     [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW server_version') != 17.* ]]; then
    mark identity FAIL 1; exit 1
  fi
  mark identity PASS 0
  run roles "${PSQL[@]}" -d postgres <<'SQL'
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
  run extensions "${PSQL[@]}" -d afisha_check <<'SQL'
CREATE EXTENSION pgcrypto;
CREATE EXTENSION pg_trgm;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
SQL
  # Передача SQL по stdin, без перезаписи файлов репозитория.
  { printf 'SET ROLE afisha_owner;\n'; cat "$REPO/db/out/afisha11_schema_full.sql"; } >"$WORK/check/tmp/schema.sql"
  run schema "${PSQL[@]}" -d afisha_check -f "$WORK/check/tmp/schema.sql"
  export AFISHA_TEST_DSN="postgresql+psycopg://afisha_app@/afisha_check?host=$PGHOST&port=$PGPORT"
  export AFISHA_OPENAPI_OUTPUT="$WORK/check/artifacts/openapi.json"
  cd "$REPO/server"
  failed=0
  # Отдельные результаты: отказ одного сценария не скрывает другие.
  pytest_one() {
    local name=$1 expected=$2 test=$3 rc=0
    "$VENV/bin/python" -m pytest -q -ra "$test" >"$WORK/check/logs/$name.log" 2>&1 || rc=$?
    if (( rc == 0 )); then
      "$VENV/bin/python" - "$WORK/check/logs/$name.log" "$expected" <<'PY' || rc=$?
import pathlib, re, sys
text = pathlib.Path(sys.argv[1]).read_text(encoding='utf8', errors='replace')
lines = [x for x in text.splitlines() if re.search(r'\d+ passed', x)]
if not lines or not re.search(r'\b' + re.escape(sys.argv[2]) + r' passed\b', lines[-1]) or re.search(r'\d+ (?:skipped|failed|error)', lines[-1]):
    raise SystemExit(1)
PY
    fi
    if (( rc )); then mark "$name" FAIL "$rc"; return "$rc"; fi
    mark "$name" PASS 0
  }
  pytest_one docs 1 tests/test_pt53_pt54_acceptance.py::test_pt53_docs_openapi_and_defined_paths || failed=1
  pytest_one snapshot 1 tests/test_pt53_pt54_acceptance.py::test_pt53_committed_openapi_snapshot_matches_generated || failed=1
  pytest_one example 1 tests/test_pt53_pt54_acceptance.py::test_pt53_execute_order_example_from_spec || failed=1
  pytest_one ua001 1 tests/test_pt53_pt54_acceptance.py::test_pt54_ua001_problem_and_log || failed=1
  pytest_one error500 1 tests/test_pt53_pt54_acceptance.py::test_pt54_unhandled_500_problem_and_log || failed=1
  pytest_one request_id_regression 4 tests/test_request_id_logging.py || failed=1
  exit "$failed"
fi

if [[ $# != 2 ]]; then echo 'Использование: bash pt53_pt54_debian13.sh HEAD WORK' >&2; exit 2; fi
EXPECTED=$1
WORK=$(realpath -e "$2")
VENV=/home/serv/afisha11-pr3-prepare/repo/.venv
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[[ $(id -un) == serv && $(id -u) != 0 && $HOME == /home/serv ]] || { echo 'Нужен обычный пользователь serv' >&2; exit 1; }
[[ $EXPECTED =~ ^[0-9a-f]{40}$ && $WORK == /home/serv/afisha11-pt53-pt54-* && $REPO == "$WORK/repo" ]] || { echo 'Неверный HEAD или каталог' >&2; exit 1; }
[[ ! -e "$WORK/check" ]] || { echo 'Каталог check уже занят' >&2; exit 1; }
mkdir -m 700 "$WORK/check" "$WORK/check/socket" "$WORK/check/tmp" "$WORK/check/logs" "$WORK/check/artifacts" "$WORK/check/status"
mark() { printf '%s %s\n' "$2" "$3" >"$WORK/check/status/$1"; }
report() {
  local rc=$? name state code
  trap - EXIT HUP INT TERM
  {
    printf 'HEAD=%s\n' "$EXPECTED"
    if [[ -f "$WORK/check/status/versions" ]]; then cat "$WORK/check/status/versions"; fi
    for name in preconditions network isolation initdb start identity roles extensions schema docs snapshot example ua001 error500 request_id_regression stop; do
      state='NOT RUN'; code='-'
      if [[ -f "$WORK/check/status/$name" ]]; then read -r state code <"$WORK/check/status/$name"; fi
      printf '%s=%s CODE=%s\n' "$name" "$state" "$code"
    done
    printf 'PG15=NOT RUN CODE=- причина: PG15 на ВМ отсутствует\n'
    printf 'SWAGGER_UI_BROWSER=NOT RUN CODE=- причина: нет браузерного сценария в пакете\n'
    printf 'EXIT=%s\nLOGS=%s/check/logs\n' "$rc" "$WORK"
    if [[ -f "$WORK/check/artifacts/openapi.json" ]]; then
      printf 'OPENAPI=%s/check/artifacts/openapi.json\n' "$WORK"
      printf 'OPENAPI_SHA256=%s\n' "$(sha256sum "$WORK/check/artifacts/openapi.json" | awk '{print $1}')"
    fi
  } >"$WORK/check/REPORT.txt"
  cat "$WORK/check/REPORT.txt"
  exit "$rc"
}
trap report EXIT
trap 'exit 130' INT
trap 'exit 143' HUP TERM
# Снимок является требованием SRS, а не необязательной проверкой.
if [[ ! -s "$REPO/server/openapi.json" ]] || ! git -C "$REPO" ls-files --error-unmatch server/openapi.json >/dev/null 2>&1; then mark preconditions FAIL 1; echo 'Пакет не готов: в Git отсутствует снимок OpenAPI.' >&2; exit 1; fi
if [[ $(git -C "$REPO" rev-parse HEAD) != "$EXPECTED" || -n $(git -C "$REPO" status --porcelain) || ! -x "$VENV/bin/python" ]]; then
  mark preconditions FAIL 1; echo 'HEAD, чистота или venv не соответствуют условиям.' >&2; exit 1
fi
. /etc/os-release
if [[ ${ID:-} != debian || ${VERSION_ID:-} != 13 ]]; then mark preconditions FAIL 1; exit 1; fi
for cmd in unshare setpriv ip git realpath locale sha256sum awk; do command -v "$cmd" >/dev/null || { mark preconditions FAIL 1; exit 1; }; done
for cmd in postgres initdb pg_ctl psql; do [[ -x /usr/lib/postgresql/17/bin/$cmd ]] || { mark preconditions FAIL 1; exit 1; }; done
if ! "$VENV/bin/python" - "$REPO/server/requirements.txt" "$REPO/server/requirements-dev.txt" >"$WORK/check/logs/preconditions.log" 2>&1 <<'PY'
import importlib.metadata as m, pathlib, re, sys
assert sys.version_info[:3] == (3, 13, 5)
for file in sys.argv[1:]:
    for raw in pathlib.Path(file).read_text(encoding='utf8').splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line or line.startswith('-r ') or 'sys_platform == "win32"' in line: continue
        match = re.fullmatch(r'([A-Za-z0-9_.-]+)(?:\[[^]]+\])?==([^; ]+)', line)
        if not match: raise SystemExit('неизвестное требование')
        name, expected = match.groups()
        if m.version(name) != expected: raise SystemExit('версия зависимости не совпадает: ' + name)
for name in ('fastapi', 'pydantic', 'sqlalchemy', 'psycopg', 'pytest', 'httpx', 'pypdf', 'openpyxl'):
    __import__(name)
PY
then mark preconditions FAIL 1; exit 1; fi
{
  printf 'PYTHON=%s\n' "$("$VENV/bin/python" --version 2>&1)"
  printf 'POSTGRES=%s\n' "$(/usr/lib/postgresql/17/bin/postgres --version)"
} >"$WORK/check/status/versions"
mark preconditions PASS 0
rc=0
env -i HOME=/home/serv USER=serv LOGNAME=serv PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --net --keep-caps /bin/bash "$0" --network "$WORK" "$REPO" "$VENV" || rc=$?
if [[ ! -f "$WORK/check/status/network" ]]; then mark network FAIL "${rc:-1}"; fi
exit "$rc"
