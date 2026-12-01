#!/usr/bin/env bash
# Только новые расходные файлы внутри WORK/check, только Unix-сокет и отдельная сеть.
# Тестирует существующую синтетическую БД с V018 после minor-upgrade 15.13 -> 15.20.
# Не использует и не изменяет никакой ранее существовавший кластер.
set -Eeuo pipefail
umask 077
if [[ ${1:-} == --network ]]; then
  shift
  ip link set lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all /bin/bash "$0" --inside "$@"
fi
if [[ ${1:-} == --inside ]]; then
  shift
  WORK=$1 REPO=$2 OLD=$3 NEW=$4 PY=$5
  export PGHOST="$WORK/check/s" PGPORT=55437 PGUSER="$(id -un)" TMPDIR="$WORK/check/tmp"
  DATA="$WORK/check/data"; RUNNING=0; CTL="$OLD/pg_ctl"
  cleanup() {
    local rc=$? stop=0
    trap - EXIT INT TERM HUP
    if ((RUNNING)); then
      "$CTL" -D "$DATA" -m fast -w stop >"$WORK/check/logs/cleanup.log" 2>&1 || stop=$?
      if ((stop)); then echo "CLEANUP=FAIL CODE=$stop"; rc=1; else echo 'CLEANUP=PASS CODE=0'; fi
    else echo 'CLEANUP=NOT RUN'; fi
    echo "EXIT=$rc"
    exit "$rc"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM HUP
  "$OLD/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync >"$WORK/check/logs/initdb.log" 2>&1
  RUNNING=1
  "$CTL" -D "$DATA" -l "$WORK/check/logs/pg-old.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start >"$WORK/check/logs/start-old.log" 2>&1
  PSQL=("$OLD/psql" -X -q -v ON_ERROR_STOP=1)
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$DATA" && -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]]
  "${PSQL[@]}" -d postgres >"$WORK/check/logs/setup.log" 2>&1 <<'SQL'
CREATE ROLE afisha_owner LOGIN; CREATE ROLE afisha_app LOGIN; CREATE ROLE afisha_readonly LOGIN; CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
CREATE DATABASE a11_attver_check OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
ALTER DATABASE a11_attver_check SET search_path=afisha,public;
REVOKE ALL ON DATABASE a11_attver_check FROM PUBLIC;
GRANT CONNECT ON DATABASE a11_attver_check TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
SQL
  "${PSQL[@]}" -d a11_attver_check >>"$WORK/check/logs/setup.log" 2>&1 <<'SQL'
CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
SQL
  { printf 'SET ROLE afisha_owner;\n'; git -C "$REPO" show 0e6712b12bb6af2dd52015f4eb2bb63f758edfbe:db/out/afisha11_schema_full.sql; } |
    "${PSQL[@]}" -d a11_attver_check >"$WORK/check/logs/schema.log" 2>&1
  { printf 'SET ROLE afisha_owner;\n'; cat "$REPO/db/out/seed_demo.sql"; } |
    "${PSQL[@]}" -d a11_attver_check >"$WORK/check/logs/seed.log" 2>&1
  echo 'PG1513_V018_DEMO=PASS'
  old_rc=0
  "${PSQL[@]}" -d postgres -f "$REPO/db/tests/pg15_attver_independent.sql" >"$WORK/check/logs/old-negative.log" 2>&1 || old_rc=$?
  [[ $old_rc == 3 ]] && grep -Fq 'unrecognized parameter "pg_attver"' "$WORK/check/logs/old-negative.log"
  echo 'PG1513_REJECTS_UNKNOWN_ATTVERSION=PASS'
  export AFISHA_DB_DSN="postgresql://afisha_owner@/a11_attver_check?host=$PGHOST&port=$PGPORT"
  "$PY" "$REPO/db/tools/migrate.py" verify >"$WORK/check/logs/old-verify.log" 2>&1
  echo 'PG1513_VERIFY=PASS'
  "$CTL" -D "$DATA" -m fast -w stop >"$WORK/check/logs/stop-old.log" 2>&1
  RUNNING=0
  CTL="$NEW/pg_ctl"; RUNNING=1
  "$CTL" -D "$DATA" -l "$WORK/check/logs/pg-new.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start >"$WORK/check/logs/start-new.log" 2>&1
  PSQL=("$NEW/psql" -X -q -v ON_ERROR_STOP=1)
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$DATA" && -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]]
  "${PSQL[@]}" -d postgres -Atc 'SELECT version()'
  "${PSQL[@]}" -d postgres -f "$REPO/db/tests/pg15_attver_independent.sql" >"$WORK/check/logs/new-independent.log" 2>&1
  echo 'PG1520_INDEPENDENT=PASS'
  "$PY" - "$REPO" "$WORK/check/logs/down.log" <<'PY'
import importlib.util, os, pathlib, subprocess, sys
root=pathlib.Path(sys.argv[1]); log=pathlib.Path(sys.argv[2]); python=sys.executable
spec=importlib.util.spec_from_file_location('acceptance',root/'db/tests/v017_to_v018_acceptance.py')
m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
tool=root/'db/tools/migrate.py'
def run(*args): return subprocess.run([python,str(tool),*args],capture_output=True,text=True,env=os.environ.copy(),timeout=120)
verify=run('verify'); assert verify.returncode==0 and 'контрольные суммы совпадают' in verify.stdout
before=m.snapshot(os.environ['PGUSER'],'a11_attver_check')
assert before['versions'][-1] == ('V018','942540607f46277bf8d34c49ad4626f28ad30f45f386380905194fc7ed39f0d9')
assert before['dtype']=='text' and before['vector_ok'] is True and before['data']['event'][0]>0
print('PG1520_EXISTING_V018_OLD_CHECKSUM_VERIFY=PASS',flush=True)
up=run('up','--to','V018'); assert up.returncode==0
assert before==m.snapshot(os.environ['PGUSER'],'a11_attver_check')
print('PG1520_EXISTING_V018_UP_NOOP=PASS',flush=True)
down=run('down','--steps','1'); log.write_text(down.stdout+down.stderr,encoding='utf8')
assert down.returncode==0, down.stdout+down.stderr
rollback=m.snapshot(os.environ['PGUSER'],'a11_attver_check')
assert rollback['dtype']=='character varying(200)' and rollback['vector_ok'] and rollback['versions'][-1][0]=='V017'
assert run('verify').returncode==0
print('PG1520_EXISTING_ORIGINAL_DOWN=PASS',flush=True)
up=run('up'); assert up.returncode==0, up.stdout+up.stderr
assert run('verify').returncode==0
updated=m.snapshot(os.environ['PGUSER'],'a11_attver_check')
assert updated['versions'][-1] == ('V018','eb318bad54c9992c0ed5cd39ec4f27116f76127b131007c2173fcf2a8ec8164d')
sys.path.insert(0,str(root/'db/tests'))
from v018_candidate_probe import norm
a=norm(before); b=norm(updated)
for key in ('views','meta','cols','indexes','triggers','fts','dtype','expr','definitions','helper'):
    assert a[key]==b[key], key
for key in a['data']:
    if key!='schema_migration': assert a['data'][key]==b['data'][key],key
print('PG1520_EXISTING_DOWN_UP_DATA_METADATA_FTS_VERIFY=PASS',flush=True)
PY
  exit 0
fi
if [[ $# != 4 ]]; then echo 'usage: pg15_minor_v018_policy.sh PG1513_BIN PG1520_BIN PYTHON WORK' >&2; exit 2; fi
OLD=$(realpath -e "$1"); NEW=$(realpath -e "$2"); PY=$(realpath -es "$3"); WORK=$(realpath -e "$4")
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[[ $(id -u) != 0 && $WORK =~ ^/[a-zA-Z0-9_./-]+$ && -d $WORK && -O $WORK && ! -e $WORK/check && ${#WORK} -lt 65 ]] || { echo 'WORK должен быть новым личным каталогом с коротким путём' >&2; exit 1; }
[[ $($OLD/postgres --version) == 'postgres (PostgreSQL) 15.13' && $($NEW/postgres --version) == 'postgres (PostgreSQL) 15.20' && -x $PY ]] || { echo 'Нужны отдельные PostgreSQL 15.13 и 15.20 и Python с psycopg' >&2; exit 1; }
for cmd in unshare setpriv ip git; do command -v "$cmd" >/dev/null; done
"$PY" -c 'import psycopg'
mkdir -m 700 "$WORK/check" "$WORK/check/s" "$WORK/check/tmp" "$WORK/check/logs"
exec env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --net --keep-caps /bin/bash "$0" --network "$WORK" "$REPO" "$OLD" "$NEW" "$PY"
