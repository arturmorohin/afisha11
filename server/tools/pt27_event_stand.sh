#!/usr/bin/env bash
# Расходный synthetic PG и HTTP loopback; никакой реальной сети и рабочей БД.
set -Eeuo pipefail
umask 077
if [[ ${1:-} == --network ]]; then
  shift
  ip link set lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all bash "$0" --inside "$@"
fi
if [[ ${1:-} == --inside ]]; then
  shift
  REPO=$1 WORK=$2 B=$3 PY=$4
  export PGHOST="$WORK/socket" PGPORT=55442 PGUSER="$(id -un)" TMPDIR="$WORK/tmp" PATH="$B:$PATH"
  DATA="$WORK/data" RUNNING=0
  cleanup() {
    rc=$?; trap - EXIT INT TERM HUP
    if ((RUNNING)); then
      if "$B/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
        "$B/pg_ctl" -D "$DATA" -m fast -w stop || rc=1
      elif [[ -s "$DATA/postmaster.pid" ]]; then rc=1; fi
    fi
    echo "STAND_EXIT=$rc"; exit "$rc"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM HUP
  "$PY" - <<'PY'
import errno,socket
from pathlib import Path
assert all(int(x.split(':',1)[1].strip(),16)==0 for x in Path('/proc/self/status').read_text().splitlines() if x.startswith('Cap'))
assert {x.split(':',1)[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in x} == {'lo'}
with socket.socket() as s:
 s.bind(('127.0.0.1',0)); s.listen()
 with socket.create_connection(s.getsockname(),timeout=2) as c:
  with s.accept()[0] as p: c.sendall(b'x'); assert p.recv(1)==b'x'
for family,dst in ((socket.AF_INET,('192.0.2.1',53)),(socket.AF_INET6,('2001:db8::1',53))):
 try:
  with socket.socket(family,socket.SOCK_DGRAM) as s: s.connect(dst)
 except OSError as e: assert e.errno in (errno.ENETUNREACH,errno.EAFNOSUPPORT)
 else: raise AssertionError('external route')
print('ISOLATION=PASS')
PY
  "$B/postgres" --version
  "$PY" --version
  "$B/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync >"$WORK/initdb.log"
  RUNNING=1
  "$B/pg_ctl" -D "$DATA" -l "$WORK/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start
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
  export AFISHA_TEST_DSN="postgresql+psycopg://afisha_app@/afisha_check?host=$PGHOST&port=$PGPORT"
  cd "$REPO/server"
  "$PY" -m pytest -q -s tests/test_pt27_event_freshness.py tests/test_pt27_pt29_pt30_transport.py
  exit 0
fi
[[ $# == 3 ]] || { echo 'usage: stand.sh WORK PG_BIN PYTHON' >&2; exit 2; }
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
WORK=$(realpath -m "$1"); B=$(realpath -e "$2"); PY=$(realpath -sm "$3")
[[ $(id -un) == user && $WORK == /home/user/afisha11/.agent-work/* && ! -e "$WORK" ]] || { echo 'Нужен новый расходный каталог агента' >&2; exit 1; }
for x in unshare ip setpriv; do command -v "$x" >/dev/null; done
for x in postgres initdb pg_ctl psql; do [[ -x $B/$x ]]; done
[[ -x $PY ]]
mkdir -m 700 "$WORK" "$WORK/socket" "$WORK/tmp"
exec unshare --user --map-current-user --net --keep-caps bash "$0" --network "$REPO" "$WORK" "$B" "$PY"
