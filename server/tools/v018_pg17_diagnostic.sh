#!/usr/bin/env bash
# Короткая диагностика V018 на новом расходном PG17, без пользовательских данных.
# Ничего в существующих кластерах/каталогах не меняет; не является приёмкой.
set -Eeuo pipefail
umask 077
if [[ ${1:-} == --network ]]; then
  shift
  ip link set dev lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all /bin/bash "$0" --isolated "$@"
fi
if [[ ${1:-} == --isolated ]]; then
  shift
  WORK=$1 REPO=$2 EXPECTED=$3
  B=/usr/lib/postgresql/17/bin
  export PGHOST="$WORK/diag/socket" PGPORT=55432 PGUSER=serv TMPDIR="$WORK/diag/tmp"
  PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
  RUNNING=0 STAGE=изоляция
  cleanup() {
    local rc=$?
    trap - EXIT INT TERM HUP
    if (( RUNNING )); then
      if "$B/pg_ctl" -D "$WORK/diag/data" status >"$WORK/diag/logs/status.log" 2>&1; then
        if "$B/pg_ctl" -D "$WORK/diag/data" -m fast -w stop >"$WORK/diag/logs/stop.log" 2>&1; then
          echo 'DIAG_CLUSTER=stopped'
        else
          echo 'DIAG_CLUSTER=STOP_FAILED'; rc=1
        fi
      else echo 'DIAG_CLUSTER=not_running'; fi
    else
      echo 'DIAG_CLUSTER=not_started'
    fi
    echo "DIAG_STAGE=$STAGE"
    echo "DIAG_EXIT=$rc"
    exit "$rc"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM HUP
  python3 - <<'PY'
import errno, os, socket
from pathlib import Path
assert os.getuid() != 0 and os.geteuid() != 0
lines = Path('/proc/self/status').read_text().splitlines()
caps = [line.split(':', 1)[1].strip() for line in lines if line.startswith('Cap')]
assert caps and all(int(value, 16) == 0 for value in caps)
assert {line.split(':', 1)[0].strip() for line in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in line} == {'lo'}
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
print('DIAG_ISOLATION=ok')
PY
  STAGE=initdb
  "$B/initdb" -D "$WORK/diag/data" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync >"$WORK/diag/logs/initdb.log" 2>&1
  STAGE=запуск
  RUNNING=1
  "$B/pg_ctl" -D "$WORK/diag/data" -l "$WORK/diag/logs/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start >"$WORK/diag/logs/start.log" 2>&1
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$WORK/diag/data" ]]
  [[ -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]]
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW server_version') == 17.11* ]]
  STAGE=роли_и_расширения
  "${PSQL[@]}" -d postgres >"$WORK/diag/logs/setup.log" 2>&1 <<'SQL'
CREATE ROLE afisha_owner LOGIN;
CREATE ROLE afisha_app LOGIN;
CREATE ROLE afisha_readonly LOGIN;
CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
CREATE DATABASE afisha_clean OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
ALTER DATABASE afisha_clean SET search_path=afisha,public;
REVOKE ALL ON DATABASE afisha_clean FROM PUBLIC;
GRANT CONNECT ON DATABASE afisha_clean TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
SQL
  "${PSQL[@]}" -d afisha_clean >>"$WORK/diag/logs/setup.log" 2>&1 <<'SQL'
CREATE EXTENSION pgcrypto;
CREATE EXTENSION pg_trgm;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
SQL
  STAGE=инструментирование
  # Модифицируется только временная копия сводной схемы: исходное сравнение и RAISE остаются.
  python3 "$REPO/server/tools/v018_pg17_diagnostic_instrument.py" \
    "$REPO/db/out/afisha11_schema_full.sql" "$WORK/diag/schema.sql"
  STAGE=чистая_схема
  set +e
  { printf 'SET ROLE afisha_owner;\n'; cat "$WORK/diag/schema.sql"; } |
    "${PSQL[@]}" -d afisha_clean >"$WORK/diag/logs/schema.log" 2>&1
  schema_rc=$?
  set -e
  echo "DIAG_SCHEMA_EXIT=$schema_rc"
  if grep -Fq 'V018: свойства объектов не восстановлены точно; транзакция откатывается' "$WORK/diag/logs/schema.log"; then
    echo 'DIAG_ERROR=V018_metadata_mismatch'
  elif (( schema_rc )); then
    echo 'DIAG_ERROR=other_see_schema_log'
  else
    echo 'DIAG_ERROR=none'
  fi
  # Печатаются исключительно отфильтрованные поля синтетических метаданных.
  python3 "$REPO/server/tools/v018_pg17_diagnostic_instrument.py" --report "$WORK/diag/logs/schema.log"
  rollback=$("${PSQL[@]}" -d afisha_clean -At -F '|' -c "SELECT COALESCE((SELECT max(version) FROM afisha.schema_migration),'none'), (SELECT count(*) FROM afisha.schema_migration WHERE version='V018'), (SELECT format_type(atttypid,atttypmod) FROM pg_attribute WHERE attrelid='afisha.event'::regclass AND attname='title' AND NOT attisdropped), (to_regprocedure('afisha.fn_v018_change_title_type(text)') IS NOT NULL)" 2>/dev/null) || rollback=unavailable
  echo "DIAG_SCHEMA_STATE=$rollback"
  echo "DIAG_HEAD=$EXPECTED"
  echo "DIAG_WORK=$WORK/diag"
  # 0 означает, что диагностический сценарий отработал, а не что схема прошла.
  exit 0
fi
if [[ $# != 2 ]]; then echo 'Использование: bash v018_pg17_diagnostic.sh НОВЫЙ_WORK EXPECTED_HEAD' >&2; exit 2; fi
WORK=$(realpath -e "$1") EXPECTED=$2
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[[ $(id -un) == serv && $(id -u) != 0 && $HOME == /home/serv ]] || { echo 'Нужен обычный пользователь serv' >&2; exit 1; }
[[ $WORK == /home/serv/afisha11-v018diag-* && $REPO == "$WORK/repo" && $EXPECTED =~ ^[0-9a-f]{40}$ ]] || { echo 'Неверный WORK или HEAD' >&2; exit 1; }
[[ $(git -C "$REPO" rev-parse HEAD) == "$EXPECTED" && -z $(git -C "$REPO" status --porcelain) ]] || { echo 'HEAD или чистота не совпадают' >&2; exit 1; }
[[ ! -e "$WORK/diag" ]] || { echo 'Диагностический каталог уже существует' >&2; exit 1; }
. /etc/os-release
[[ ${ID:-} == debian && ${VERSION_ID:-} == 13 ]] || { echo 'Нужен Debian 13' >&2; exit 1; }
for cmd in unshare setpriv ip python3 locale git; do command -v "$cmd" >/dev/null; done
locale -a | grep -Ei '^C\.(utf8|utf-8)$' >/dev/null || { echo 'Нет C.UTF-8' >&2; exit 1; }
for cmd in postgres initdb pg_ctl psql; do [[ -x /usr/lib/postgresql/17/bin/$cmd ]]; done
[[ $(/usr/lib/postgresql/17/bin/postgres --version) == *' 17.11'* ]] || { echo 'Нужен PostgreSQL 17.11' >&2; exit 1; }
mkdir -m 700 "$WORK/diag" "$WORK/diag/socket" "$WORK/diag/tmp" "$WORK/diag/logs"
exec env -i HOME=/home/serv USER=serv LOGNAME=serv PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --net --keep-caps /bin/bash "$0" --network "$WORK" "$REPO" "$EXPECTED"
