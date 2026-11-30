#!/usr/bin/env bash
# PR №5: расходный PG17, без изменений существующих кластеров и без sudo.
set -Eeuo pipefail
umask 077

if [[ ${1:-} == --network ]]; then
  shift
  # Только новый сетевой namespace; права нужны лишь для поднятия его loopback.
  ip link set dev lo up
  exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all \
    /bin/bash "$0" --isolated "$@"
fi

if [[ ${1:-} == --isolated ]]; then
  shift
  WORK=$1 REPO=$2 VENV=$3 EXPECTED=$4
  B=/usr/lib/postgresql/17/bin
  export TMPDIR="$WORK/tmp" PGHOST="$WORK/socket" PGPORT=55432 PGUSER=serv
  PSQL=("$B/psql" -X -q -v ON_ERROR_STOP=1)
  RUNNING=0 STAGE='проверка изоляции' STOP='не запускался'
  cleanup() {
    local code=$?
    trap - EXIT INT TERM HUP
    if (( RUNNING )); then
      if "$B/pg_ctl" -D "$WORK/pgdata" status >"$WORK/logs/status-before-stop.log" 2>&1; then
        if "$B/pg_ctl" -D "$WORK/pgdata" -m fast -w stop >"$WORK/logs/stop.log" 2>&1; then
          STOP='остановлен'
        else
          STOP='ОШИБКА ОСТАНОВКИ: проверить logs/stop.log'
          code=1
        fi
      else
        STOP='не запущен'
      fi
    fi
    {
      printf 'Ревизия: %s\n' "$EXPECTED"
      printf 'Последний этап: %s\n' "$STAGE"
      printf 'Код: %s\n' "$code"
      printf 'Кластер: %s\n' "$STOP"
      printf 'SQL clean: %s\n' "$(cat "$WORK/sql-clean.status" 2>/dev/null || printf 'не завершён')"
      printf 'SQL demo: %s\n' "$(cat "$WORK/sql-demo.status" 2>/dev/null || printf 'не завершён')"
      printf 'pytest: %s\n' "$(cat "$WORK/pytest.status" 2>/dev/null || printf 'не завершён')"
      printf 'Upgrade V017→V018: %s\n' "$(cat "$WORK/upgrade.status" 2>/dev/null || printf 'не завершён')"
      printf 'Журналы: %s/logs\n' "$WORK"
    } > "$WORK/ОТЧЁТ.txt"
    cat "$WORK/ОТЧЁТ.txt"
    if (( code != 0 )) && [[ -f "$WORK/logs/upgrade.log" ]]; then
      grep '^UPGRADE_STEP=' "$WORK/logs/upgrade.log" || :
    fi
    exit "$code"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM HUP
  "$VENV/bin/python" - <<'PY'
import errno, os, socket
from pathlib import Path
assert os.getuid() != 0 and os.geteuid() != 0
lines = Path('/proc/self/status').read_text().splitlines()
caps = [x.split(':', 1)[1].strip() for x in lines if x.startswith('Cap')]
assert caps and all(int(x, 16) == 0 for x in caps)
interfaces = {x.split(':', 1)[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in x}
assert interfaces == {'lo'}, interfaces
with socket.socket() as s:
    s.bind(('127.0.0.1', 0))
    s.listen()
    with socket.create_connection(s.getsockname(), timeout=2) as c:
        with s.accept()[0] as peer:
            c.sendall(b'x')
            assert peer.recv(1) == b'x'
for family, dest in ((socket.AF_INET, ('192.0.2.1', 53)), (socket.AF_INET6, ('2001:db8::1', 53))):
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as s:
            s.connect(dest)
    except OSError as e:
        assert e.errno in (errno.ENETUNREACH, errno.EAFNOSUPPORT), e
    else:
        raise AssertionError('обнаружен внешний маршрут')
print('Изоляция: non-root, capabilities=0, TCP loopback OK, внешних маршрутов нет')
PY
  STAGE='initdb'
  "$B/initdb" -D "$WORK/pgdata" -A trust --locale=C.UTF-8 --encoding=UTF8 --no-sync >"$WORK/logs/initdb.log" 2>&1
  STAGE='запуск расходного PG17'
  # Пытаемся остановить даже при ошибке запуска, если postmaster уже появился.
  RUNNING=1
  "$B/pg_ctl" -D "$WORK/pgdata" -l "$WORK/logs/postgres.log" -o "-k $PGHOST -h '' -p $PGPORT" -w start >"$WORK/logs/start.log" 2>&1
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW data_directory') == "$WORK/pgdata" ]]
  [[ -z $("${PSQL[@]}" -d postgres -Atc 'SHOW listen_addresses') ]]
  [[ $("${PSQL[@]}" -d postgres -Atc 'SHOW server_version') == 17.11* ]]
  STAGE='роли и расходные базы'
  "${PSQL[@]}" -d postgres >"$WORK/logs/roles.log" 2>&1 <<'SQL'
CREATE ROLE afisha_owner LOGIN;
CREATE ROLE afisha_app LOGIN;
CREATE ROLE afisha_readonly LOGIN;
CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
CREATE DATABASE afisha_clean OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
CREATE DATABASE afisha_demo OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
CREATE DATABASE afisha_old_probe OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
CREATE DATABASE afisha_diag OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
ALTER DATABASE afisha_clean SET search_path=afisha,public;
ALTER DATABASE afisha_demo SET search_path=afisha,public;
ALTER DATABASE afisha_old_probe SET search_path=afisha,public;
ALTER DATABASE afisha_diag SET search_path=afisha,public;
REVOKE ALL ON DATABASE afisha_clean FROM PUBLIC;
GRANT CONNECT ON DATABASE afisha_clean TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
SQL
  for database in afisha_clean afisha_demo afisha_old_probe afisha_diag; do
    "${PSQL[@]}" -d "$database" >"$WORK/logs/$database-extensions.log" 2>&1 <<'SQL'
CREATE EXTENSION pgcrypto;
CREATE EXTENSION pg_trgm;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
SQL
  done
  # Сначала на отдельной чистой синтетической базе воспроизводим старый HEAD.
  # Сравнение в его IF не меняется; логируются предикаты в исходных типах.
  STAGE='диагностика прежнего V018'
  git -C "$REPO" show 500591cfeb4d45aff103385d886a362ebbb1f733:db/out/afisha11_schema_full.sql >"$WORK/tmp/old-schema.sql"
  "$VENV/bin/python" "$REPO/server/tools/v018_pg17_diagnostic_instrument.py" "$WORK/tmp/old-schema.sql" "$WORK/tmp/old-diagnostic.sql"
  set +e
  { printf 'SET ROLE afisha_owner;\n'; cat "$WORK/tmp/old-diagnostic.sql"; } |
    "${PSQL[@]}" -d afisha_old_probe >"$WORK/logs/old-diagnostic.log" 2>&1
  old_rc=$?
  set -e
  echo "OLD_DIAG_SCHEMA_EXIT=$old_rc"
  if grep -Fq 'V018: свойства объектов не восстановлены точно; транзакция откатывается' "$WORK/logs/old-diagnostic.log"; then
    echo 'OLD_DIAG_ERROR=V018_metadata_mismatch'
  elif (( old_rc )); then
    echo 'OLD_DIAG_ERROR=other_see_old_diagnostic_log'
    grep -E '^ERROR:' "$WORK/logs/old-diagnostic.log" || :
  else echo 'OLD_DIAG_ERROR=none'; fi
  "$VENV/bin/python" "$REPO/server/tools/v018_pg17_diagnostic_instrument.py" --report "$WORK/logs/old-diagnostic.log"
  old_state=$("${PSQL[@]}" -d afisha_old_probe -At -F '|' -c "SELECT COALESCE((SELECT max(version) FROM afisha.schema_migration),'none'), (SELECT count(*) FROM afisha.schema_migration WHERE version='V018'), (SELECT format_type(atttypid,atttypmod) FROM pg_attribute WHERE attrelid='afisha.event'::regclass AND attname='title' AND NOT attisdropped), (to_regprocedure('afisha.fn_v018_change_title_type(text)') IS NOT NULL)" 2>/dev/null) || old_state=unavailable
  echo "OLD_DIAG_SCHEMA_STATE=$old_state"
  for database in afisha_clean afisha_demo; do
    STAGE="чистая схема $database"
    set +e
    { printf 'SET ROLE afisha_owner;\n'; cat "$REPO/db/out/afisha11_schema_full.sql"; } |
      "${PSQL[@]}" -d "$database" >"$WORK/logs/$database-schema.log" 2>&1
    schema_rc=$?
    set -e
    if (( schema_rc )); then
      echo "FIXED_SCHEMA_EXIT=$schema_rc DATABASE=$database"
      # При неудаче автоматически собираем различия на ещё одной свежей БД.
      "$VENV/bin/python" "$REPO/server/tools/v018_pg17_diagnostic_instrument.py" "$REPO/db/out/afisha11_schema_full.sql" "$WORK/tmp/fixed-diagnostic.sql"
      set +e
      { printf 'SET ROLE afisha_owner;\n'; cat "$WORK/tmp/fixed-diagnostic.sql"; } |
        "${PSQL[@]}" -d afisha_diag >"$WORK/logs/fixed-diagnostic.log" 2>&1
      diag_rc=$?
      set -e
      echo "FIXED_DIAG_SCHEMA_EXIT=$diag_rc"
      grep -E '^ERROR:' "$WORK/logs/$database-schema.log" "$WORK/logs/fixed-diagnostic.log" || :
      "$VENV/bin/python" "$REPO/server/tools/v018_pg17_diagnostic_instrument.py" --report "$WORK/logs/fixed-diagnostic.log"
      exit "$schema_rc"
    fi
  done
  STAGE='изменённый clean SQL'
  "${PSQL[@]}" -d afisha_clean -f "$REPO/db/tests/clean_install_test.sql" >"$WORK/logs/sql-clean.log" 2>&1
  printf 'код 0\n' >"$WORK/sql-clean.status"
  STAGE='загрузка demo и изменённый demo SQL'
  "${PSQL[@]}" -d afisha_demo -f "$REPO/db/out/seed_demo.sql" >"$WORK/logs/demo-seed.log" 2>&1
  "${PSQL[@]}" -d afisha_demo -f "$REPO/db/tests/smoke_test.sql" >"$WORK/logs/sql-demo.log" 2>&1
  printf 'код 0\n' >"$WORK/sql-demo.status"
  STAGE='V017→V018: upgrade и атомарный отказ'
  export PATH="$B:/usr/bin:/bin"
  "$VENV/bin/python" "$REPO/db/tests/v017_to_v018_acceptance.py" --admin-user "$PGUSER" >"$WORK/logs/upgrade.log" 2>&1
  printf 'код 0, совместимая и несовместимая база, инъекция rollback, down/up, FTS и метаданные\n' >"$WORK/upgrade.status"
  STAGE='адресный pytest и соседняя регрессия'
  export AFISHA_TEST_DSN="postgresql+psycopg://afisha_app@/afisha_clean?host=$PGHOST&port=$PGPORT"
  cd "$REPO/server"
  "$VENV/bin/python" -m pytest -q -ra \
    tests/test_pt16_remaining_observation.py \
    tests/test_admin_maintenance_api.py \
    tests/test_v018_pg17_diagnostic.py \
    tests/test_pt37_pt59_boundaries.py \
    tests/test_pt59_event_boundaries.py \
    tests/test_organizer_events.py::test_field_rules_report_all_errors_at_once \
    tests/test_organizer_tickets.py::test_add_ticket_type_rules \
    tests/test_reviews.py::test_review_validation \
    tests/test_auth_acceptance.py::test_registration_duplicate_password_hash_and_login \
    tests/test_import.py::test_batches_progress_and_visibility_before_commit \
    tests/test_organizer_events.py::test_title_and_description_are_trimmed_and_limits_are_exact \
    tests/test_admin_sync_actions.py::test_failed_retry_discard_and_reprocessing \
    tests/test_external_sync.py::test_external_source_can_publish_short_title_and_missing_description \
    tests/test_external_sync.py::test_external_title_raw_limit_is_checked_without_truncation >"$WORK/logs/pytest.log" 2>&1
  # Итог pytest содержит числа passed/skipped/warnings; полный вывод остаётся в журнале.
  "$VENV/bin/python" - "$WORK/logs/pytest.log" >"$WORK/pytest.status" <<'PY'
import pathlib, re, sys
text = pathlib.Path(sys.argv[1]).read_text(encoding='utf-8', errors='replace')
lines = [line.strip('= ') for line in text.splitlines() if re.search(r'\d+ passed', line)]
if not lines:
    raise SystemExit('не найден итог pytest; см. журнал')
print(lines[-1])
PY
  STAGE='проверки завершены'
  exit 0
fi

if [[ $# != 3 ]]; then
  echo 'Использование: bash pt16_pt37_pt59_debian13.sh ПОЛНЫЙ_HEAD ПУТЬ_VENV НОВЫЙ_WORK' >&2
  exit 2
fi
EXPECTED=$1 VENV=$(realpath -e "$2") WORK=$(realpath -e "$3")
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[[ $(id -un) == serv && $(id -u) != 0 && $HOME == /home/serv ]] || { echo 'Нужен обычный пользователь serv' >&2; exit 1; }
[[ $EXPECTED =~ ^[0-9a-f]{40}$ && $WORK == /home/serv/afisha11-pr5-* && $REPO == "$WORK/repo" ]] || { echo 'Неверная ревизия или каталог' >&2; exit 1; }
[[ $(git -C "$REPO" rev-parse HEAD) == "$EXPECTED" && -z $(git -C "$REPO" status --porcelain) ]] || { echo 'HEAD или чистота копии не совпали' >&2; exit 1; }
git -C "$REPO" cat-file -e '5d2b4f99ce5fef18ded05118781eb70719e7a789:db/out/afisha11_schema_full.sql' || { echo 'В Git нет V017 для теста upgrade' >&2; exit 1; }
git -C "$REPO" cat-file -e '500591cfeb4d45aff103385d886a362ebbb1f733:db/out/afisha11_schema_full.sql' || { echo 'В Git нет прежнего V018 для диагностики' >&2; exit 1; }
[[ -x "$VENV/bin/python" ]] || { echo 'Существующий venv не найден' >&2; exit 1; }
[[ ! -e "$WORK/pgdata" && ! -e "$WORK/socket" && ! -e "$WORK/tmp" && ! -e "$WORK/logs" && ! -e "$WORK/ОТЧЁТ.txt" ]] || { echo 'Каталог уже содержит артефакты' >&2; exit 1; }
mkdir -m 700 "$WORK/socket" "$WORK/tmp" "$WORK/logs"
printf 'Предпосылки или запуск namespace не завершены; кластер не создан.\n' >"$WORK/ОТЧЁТ.txt"
for cmd in unshare setpriv ip git realpath locale; do command -v "$cmd" >/dev/null; done
[[ -r /etc/os-release ]] || { echo 'Нет /etc/os-release' >&2; exit 1; }
# Не использовать grep -q в канале под pipefail: он может закрыть канал раньше.
. /etc/os-release
[[ ${ID:-} == debian && ${VERSION_ID:-} == 13 ]] || { echo 'Нужен Debian 13' >&2; exit 1; }
locale -a | grep -Ei '^C\.(utf8|utf-8)$' >/dev/null || { echo 'Нет локали C.UTF-8' >&2; exit 1; }
for cmd in initdb pg_ctl psql postgres; do [[ -x /usr/lib/postgresql/17/bin/$cmd ]]; done
[[ $(/usr/lib/postgresql/17/bin/postgres --version) == *' 17.11'* ]] || { echo 'Нужен PostgreSQL 17.11' >&2; exit 1; }
"$VENV/bin/python" - "$REPO/server/requirements.txt" "$REPO/server/requirements-dev.txt" <<'PY'
import importlib.metadata as m, pathlib, re, sys
assert sys.version_info[:3] == (3, 13, 5), sys.version
for file in sys.argv[1:]:
    for raw in pathlib.Path(file).read_text(encoding='utf-8').splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line or line.startswith('-r ') or 'sys_platform == "win32"' in line:
            continue
        match = re.fullmatch(r'([A-Za-z0-9_.-]+)(?:\[[^]]+\])?==([^; ]+)', line)
        if not match:
            raise SystemExit(f'неизвестное требование: {line}')
        name, want = match.groups()
        actual = m.version(name)
        if actual != want:
            raise SystemExit(f'{name}: требуется {want}, установлено {actual}')
for name in ('fastapi', 'pydantic', 'sqlalchemy', 'psycopg', 'pytest', 'httpx', 'pypdf', 'openpyxl'):
    __import__(name)
print('Python', sys.version.split()[0], 'и зафиксированные зависимости соответствуют requirements')
PY
"$VENV/bin/python" -m pip check
printf 'Предпосылки пройдены; отчёт и журналы: %s\n' "$WORK"
# Чистое окружение не наследует переменные PG/AFISHA или указатели на другие БД.
exec env -i HOME=/home/serv USER=serv LOGNAME=serv PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare --user --map-current-user --net --keep-caps /bin/bash "$0" --network "$WORK" "$REPO" "$VENV" "$EXPECTED"
