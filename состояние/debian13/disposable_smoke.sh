#!/usr/bin/env bash
# Расходный локальный стенд. Не использует и не меняет установленные кластеры PostgreSQL.
set +x
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
REPO=$PWD
[[ $(id -u) -ne 0 ]] || { echo 'СТОП: запускайте обычным пользователем, не root.'; exit 1; }
for tool in python3.13 git openssl locale mktemp; do
  command -v "$tool" >/dev/null || { echo "СТОП: отсутствует $tool"; exit 1; }
done
BINDIR=/usr/lib/postgresql/17/bin
for tool in initdb pg_ctl psql postgres; do
  [[ -x "$BINDIR/$tool" ]] || { echo "СТОП: нет $BINDIR/$tool"; exit 1; }
done
"$BINDIR/initdb" --version | grep -E '^initdb \(PostgreSQL\) 17\.' || { echo 'СТОП: требуется PostgreSQL 17'; exit 1; }
for ext in pgcrypto pg_trgm; do
  [[ -r /usr/share/postgresql/17/extension/$ext.control && -r /usr/lib/postgresql/17/lib/$ext.so ]] || { echo "СТОП: нет файлов расширения $ext для PG17"; exit 1; }
done
python3.13 -c 'import sys; assert sys.version_info[:2] == (3, 13)'
locale -a | grep -Eiq '^C\.(utf8|utf-8)$' || { echo 'СТОП: нет локали C.UTF-8'; exit 1; }
[[ -z $(git status --porcelain) ]] || { echo 'СТОП: рабочее дерево не чистое.'; exit 1; }
git merge-base --is-ancestor 6a3dd939002017491e8db64c2c8734b85355bc7e HEAD || { echo 'СТОП: отсутствует проверенный код PR №3'; exit 1; }
HEAD_SHA=$(git rev-parse HEAD)
echo "HEAD: $HEAD_SHA"
read -r -p 'Введите полный SHA актуального HEAD PR №3, сверенный отдельно: ' expected
[[ $expected =~ ^[0-9a-f]{40}$ && $expected == "$HEAD_SHA" ]] || { echo 'СТОП: HEAD не совпадает.'; exit 1; }
VENV="$REPO/.venv"
[[ -x $VENV/bin/python && -f $VENV/afisha-head && $(cat "$VENV/afisha-head") == "$HEAD_SHA" ]] || { echo 'СТОП: подготовьте отдельное venv для этого HEAD.'; exit 1; }
"$VENV/bin/python" -c 'import sys; assert sys.version_info[:2] == (3, 13) and sys.prefix != sys.base_prefix'
"$VENV/bin/python" -m pip --isolated check
[[ ${HOME:-} =~ ^/[a-zA-Z0-9_./-]+$ && -d $HOME && -w $HOME ]] || { echo 'СТОП: неподходящий HOME для расходного стенда.'; exit 1; }
python3.13 - <<'PYPORT'
import socket
with socket.socket() as s:
    try:
        s.bind(('127.0.0.1', 18443))
    except OSError:
        raise SystemExit('СТОП: HTTPS-порт 18443 недоступен для bind')
print('HTTPS-порт 18443 свободен на момент проверки; позднее он может быть занят.')
PYPORT
read -r -p 'Создать под HOME отдельный расходный кластер PG17 на порту 55432 и запустить локальный smoke? Введите ДА: ' answer
[[ $answer == ДА ]] || { echo 'Остановлено без изменений.'; exit 1; }
unset PYTHONHOME PYTHONPATH
export PYTHONNOUSERSITE=1
# Не наследовать пользовательские PG-настройки, включая PGOPTIONS, SSL и пароли.
while IFS='=' read -r var _; do
  if [[ $var == PG* || $var == AFISHA_* ]]; then unset "$var"; fi
done < <(env)
R=$(mktemp -d "${HOME%/}/afisha11-vm-XXXXXXXX")
# Путь Unix-сокета PostgreSQL ограничен размером sockaddr_un.
[[ ${#R} -le 80 ]] || { echo "СТОП: путь сокета слишком длинный; каталог оставлен: $R"; exit 1; }
mkdir "$R/socket"
chmod 700 "$R" "$R/socket"
export TMPDIR="$R"
export PGHOST="$R/socket" PGPORT=55432 PGUSER="$(id -un)" PGDATABASE=postgres
APP_PID=''
cleanup() {
  local rc=$?
  if [[ -n $APP_PID ]]; then kill "$APP_PID" 2>/dev/null || :; wait "$APP_PID" 2>/dev/null || :; fi
  if [[ -f $R/pg/PG_VERSION ]] && "$BINDIR/pg_ctl" -D "$R/pg" status >/dev/null 2>&1; then
    "$BINDIR/pg_ctl" -D "$R/pg" -m fast -w stop >/dev/null 2>&1 || { echo 'СТОП: проверьте остановку тестового PostgreSQL вручную.'; rc=1; }
  fi
  printf 'HEAD: %s\nКод завершения: %s\nПрофиль: расходный кластер, clean, локальный HTTPS, без живого импорта.\n' "$(git rev-parse HEAD)" "$rc" > "$R/report.txt"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
printf 'Рабочий каталог: %s\n' "$R"
echo 'Используется ранее подготовленное venv; установка пакетов не выполняется.'
echo 'Создание изолированного кластера: только закрытый Unix-сокет, без TCP.'
"$BINDIR/initdb" -D "$R/pg" --auth-local=trust --auth-host=reject --encoding=UTF8 --locale=C.UTF-8 > "$R/initdb.log"
"$BINDIR/pg_ctl" -D "$R/pg" -l "$R/postgres.log" -o "-k $R/socket -h '' -p 55432" -w start >/dev/null
PSQL=("$BINDIR/psql" -X -v ON_ERROR_STOP=1 -q)
"${PSQL[@]}" -d postgres <<'SQL'
CREATE ROLE afisha_owner LOGIN;
CREATE ROLE afisha_app LOGIN;
CREATE ROLE afisha_readonly LOGIN;
CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
CREATE DATABASE afisha11 OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
REVOKE ALL ON DATABASE afisha11 FROM PUBLIC;
GRANT CONNECT ON DATABASE afisha11 TO afisha_owner, afisha_app, afisha_readonly, afisha_backup;
ALTER DATABASE afisha11 SET search_path=afisha,public;
SQL
"${PSQL[@]}" -d afisha11 <<'SQL'
CREATE EXTENSION pgcrypto;
CREATE EXTENSION pg_trgm;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO afisha_owner, afisha_app, afisha_readonly, afisha_backup;
GRANT CREATE ON SCHEMA public TO afisha_owner;
SQL
{ echo 'SET ROLE afisha_owner;'; cat "$REPO/db/out/afisha11_schema_full.sql"; } | "${PSQL[@]}" -d afisha11 > "$R/schema.log"
echo 'Изолированная чистая схема установлена; demo-данные не загружались.'
AFISHA_DB_DSN="postgresql://afisha_owner@/afisha11?host=$R/socket&port=$PGPORT" \
  "$VENV/bin/python" "$REPO/db/tools/migrate.py" verify > "$R/migration-verify.log" 2>&1
echo 'Контрольные суммы миграций: OK.'
"${PSQL[@]}" -d afisha11 -f "$REPO/db/tests/clean_install_test.sql" > "$R/sql-clean.log" 2>&1
"${PSQL[@]}" -d afisha11 -f "$REPO/db/tests/privileges_test.sql" > "$R/sql-privileges.log" 2>&1
echo 'SQL clean и проверка прав: OK.'
# Ключи создаются в памяти процесса shell: не в аргументах и не в файлах.
export AFISHA_DB_DSN="postgresql+psycopg://afisha_app@/afisha11?host=$R/socket&port=$PGPORT"
export AFISHA_SECRET_KEY="$("$VENV/bin/python" -c 'import secrets;print(secrets.token_urlsafe(48))')"
export AFISHA_JWT_SECRET="$("$VENV/bin/python" -c 'import secrets;print(secrets.token_urlsafe(48))')"
export AFISHA_SCHEDULER=0 AFISHA_AUTO_MIGRATE=0 AFISHA_PAYMENT_MODE=stub
export AFISHA_LOG_DIR="$R/logs" AFISHA_DATA_DIR="$R/data"
mkdir "$R/logs" "$R/data"
# Только тестовый сертификат localhost, доверяем ему явно; верификацию TLS не отключаем.
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$R/tls.key" -out "$R/tls.crt" \
  -days 1 -subj '/CN=localhost' -addext 'subjectAltName=DNS:localhost' >/dev/null 2>&1
chmod 600 "$R/tls.key"
(cd "$REPO/server" && exec "$VENV/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port 18443 \
  --ssl-keyfile "$R/tls.key" --ssl-certfile "$R/tls.crt") > "$R/server.log" 2>&1 &
APP_PID=$!
export A11_TEST_CERT="$R/tls.crt" A11_TEST_PID="$APP_PID"
"$VENV/bin/python" - <<'PY'
import json, os, ssl, time, urllib.request
ctx = ssl.create_default_context(cafile=os.environ['A11_TEST_CERT'])
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
def read(path):
    with opener.open('https://localhost:18443/api/v1/' + path, timeout=3) as response:
        return json.load(response)
for _ in range(30):
    try:
        os.kill(int(os.environ['A11_TEST_PID']), 0)
        health = read('health')
        break
    except (OSError, ValueError):
        time.sleep(1)
else:
    raise SystemExit('СТОП: HTTPS health недоступен; проверьте локальный server.log без публикации секретов.')
assert health['status'] == 'ok'
ready = read('health/ready')
assert ready['status'] == 'ready' and ready['database'] == 'ok' and ready['locale'] == 'ok'
assert ready['schema_version'] == ready['expected_schema_version'] == 'V017'
assert ready['scheduler'] == 'disabled'
version = read('version')
assert version['schema_version'] == 'V017'
events = read('events?page=1&page_size=5')
assert isinstance(events['items'], list)
print('HTTPS: health OK; readiness OK; V017; scheduler выключен; GET events OK.')
PY
printf 'ИТОГ: изолированная чистая БД и локальный HTTPS smoke прошли. Живой импорт не выполнялся.\n'
printf 'Каталог %s не удаляется автоматически; журналы не отправляйте без проверки.\n' "$R"
