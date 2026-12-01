#!/usr/bin/env bash
# Только отдельный расходный PG17 кластер; никаких Swagger и рабочих баз.
set -Eeuo pipefail
umask 077
source "$(dirname "${BASH_SOURCE[0]}")/pg_version.sh"
if [[ ${1:-} == --network ]]; then
  shift
  ip link set lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all /bin/bash "$0" --inside "$@"
fi
if [[ ${1:-} == --inside ]]; then
  shift
  WORK=$1 REPO=$2 B=$3 V=$4
  export PGHOST="$WORK/check/socket" PGPORT=55431 PGUSER="$(id -un)" TMPDIR="$WORK/check/tmp" PATH="$B:$PATH"
  DATA="$WORK/check/data"; RUNNING=0
  mark() { printf '%s %s\n' "$2" "$3" >"$WORK/check/status/$1"; }
  run() { local n=$1 rc=0; shift; "$@" >"$WORK/check/logs/$n.log" 2>&1 || rc=$?; if ((rc)); then mark "$n" FAIL "$rc"; return "$rc"; fi; mark "$n" PASS 0; }
  cleanup() {
    local rc=$? s=0
    trap - EXIT INT TERM HUP
    if ((RUNNING)); then
      if "$B/pg_ctl" -D "$DATA" status >"$WORK/check/logs/status.log" 2>&1; then
        "$B/pg_ctl" -D "$DATA" -m fast -w stop >"$WORK/check/logs/stop.log" 2>&1 || s=$?
        if ((s)); then mark stop FAIL "$s"; rc=1; else mark stop PASS 0; fi
      elif [[ -s "$DATA/postmaster.pid" ]]; then mark stop FAIL 1; rc=1
      else mark stop PASS 0; fi
    fi
    exit "$rc"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM HUP
  mark network PASS 0
  run isolation "$V/bin/python" -c '
import errno,os,socket
from pathlib import Path
assert os.getuid() and os.geteuid()
assert all(int(x.split(":",1)[1].strip(),16)==0 for x in Path("/proc/self/status").read_text().splitlines() if x.startswith("Cap"))
assert {x.split(":",1)[0].strip() for x in Path("/proc/net/dev").read_text().splitlines()[2:] if ":" in x}=={"lo"}
with socket.socket() as s:
 s.bind(("127.0.0.1",0)); s.listen()
 with socket.create_connection(s.getsockname(),timeout=2) as c:
  with s.accept()[0] as p: c.sendall(b"x"); assert p.recv(1)==b"x"
for family,dst in ((socket.AF_INET,("192.0.2.1",53)),(socket.AF_INET6,("2001:db8::1",53))):
 try:
  with socket.socket(family,socket.SOCK_DGRAM) as s: s.connect(dst)
 except OSError as e: assert e.errno in (errno.ENETUNREACH,errno.EAFNOSUPPORT)
 else: raise AssertionError("external route")
'
  run initdb "$B/initdb" -D "$DATA" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync
  RUNNING=1
  run start "$B/pg_ctl" -D "$DATA" -l "$WORK/check/logs/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start
  PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$DATA" && -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') && $("${PSQL[@]}" -d postgres -Atc 'SHOW server_version_num') == 170011 ]] || { mark identity FAIL 1; exit 1; }
  mark identity PASS 0
  run roles "${PSQL[@]}" -d postgres <<'SQL'
CREATE ROLE afisha_owner LOGIN; CREATE ROLE afisha_app LOGIN; CREATE ROLE afisha_readonly LOGIN; CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
SQL
  run legacy_v018 "$V/bin/python" "$REPO/db/tests/v018_legacy_acceptance.py" --admin-user "$PGUSER"
  for marker in ORIGINAL_VERIFY_NOOP_HISTORY_UNCHANGED=PASS ORIGINAL_TAMPERED_HELPER_REJECTED=PASS ORIGINAL_DOWN_INCOMPATIBLE_ROLLBACK=PASS ORIGINAL_DOWN_FIXED_UP_DATA_METADATA_FTS=PASS DATABASE_CLEANUP=PASS; do
    if ! grep -Fxq "$marker" "$WORK/check/logs/legacy_v018.log"; then mark legacy_v018 FAIL 1; exit 1; fi
  done
  exit 0
fi

[[ $# == 2 ]] || { echo 'usage: legacy_v018_stand.sh HEAD WORK' >&2; exit 2; }
EXPECTED=$1 WORK=$(realpath -e "$2")
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
B=/usr/lib/postgresql/17/bin
V=/home/serv/afisha11-pr3-prepare/repo/.venv
[[ $(id -un) == serv && $HOME == /home/serv && $WORK == /home/serv/afisha11-legacy-* && -d $WORK && -O $WORK && ! -e $WORK/check ]] || { echo 'FAIL: нужен обычный serv и новый личный каталог /home/serv/afisha11-legacy-*' >&2; exit 1; }
[[ $EXPECTED =~ ^[0-9a-f]{40}$ && $REPO == "$WORK/repo" && $(git -C "$REPO" rev-parse HEAD) == "$EXPECTED" && -z $(git -C "$REPO" status --porcelain) ]] || { echo 'FAIL: неверный HEAD или нечистый клон' >&2; exit 1; }
for cmd in unshare setpriv ip git realpath; do command -v "$cmd" >/dev/null || { echo "FAIL: нет $cmd" >&2; exit 1; }; done
for cmd in postgres initdb pg_ctl psql; do [[ -x $B/$cmd ]] || { echo "FAIL: нет PG17 $cmd" >&2; exit 1; }; done
[[ -x $V/bin/python ]] || { echo 'FAIL: нет существующего venv' >&2; exit 1; }
mkdir -m 700 "$WORK/check" "$WORK/check/socket" "$WORK/check/tmp" "$WORK/check/logs" "$WORK/check/status"
mark() { printf '%s %s\n' "$2" "$3" >"$WORK/check/status/$1"; }
report() {
  local rc=$? n state code
  trap - EXIT INT TERM HUP
  {
    echo "HEAD=$EXPECTED"
    "$V/bin/python" --version
    "$B/postgres" --version
    for n in preconditions network isolation initdb start identity roles legacy_v018 stop; do
      state=NOT_RUN; code=-; if [[ -f "$WORK/check/status/$n" ]]; then read -r state code <"$WORK/check/status/$n"; fi
      [[ $state != NOT_RUN ]] || state='NOT RUN'; echo "$n=$state CODE=$code"
    done
    echo "EXIT=$rc"; echo "LOGS=$WORK/check/logs"
  } >"$WORK/check/REPORT.txt"
  cat "$WORK/check/REPORT.txt"
  exit "$rc"
}
trap report EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
. /etc/os-release
if [[ ${ID:-} != debian || ${VERSION_ID:-} != 13 ]] || ! pg_legacy_version_is "$("$B/postgres" --version)" 17.11 || ! "$V/bin/python" -c 'import sys,psycopg; assert sys.version_info[:3]==(3,13,5) and psycopg.__version__=="3.3.8"' >"$WORK/check/logs/preconditions.log" 2>&1 || ! git -C "$REPO" cat-file -e '0e6712b12bb6af2dd52015f4eb2bb63f758edfbe:db/out/afisha11_schema_full.sql'; then
  mark preconditions FAIL 1; exit 1
fi
mark preconditions PASS 0
rc=0
env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --net --keep-caps /bin/bash "$0" --network "$WORK" "$REPO" "$B" "$V" || rc=$?
if [[ ! -f "$WORK/check/status/network" ]]; then mark network FAIL "$rc"; fi
exit "$rc"
