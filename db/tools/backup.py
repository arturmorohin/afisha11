# -*- coding: utf-8 -*-
"""Полные резервные копии PostgreSQL: backup, verify, restore, list.

backup сохраняет dump и JSON с SHA-256 и счётчиками таблиц. verify восстанавливает
в отдельную БД и проверяет SHA-256 и счётчики; это не полное сравнение данных.
restore создаёт новую БД и сохраняет владельцев и права объектов из архива.
Роли afisha_* должны существовать; verify/restore требуют администратора БД.

Ноль отключает соответствующую категорию ротации, 0/0 оставляет все копии.
Ротация всегда сохраняет последнюю успешно восстановленную через verify копию;
без такой копии удаление пропускается. Процессы, использующие один каталог,
нужно запускать последовательно. Для согласованных счётчиков остановите запись
на время backup: счётчики снимаются после pg_dump, а не из его снимка.
Пароли задаются через стандартные средства libpq, например защищённый .pgpass.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid

DB = "afisha11"
SCHEMA = "afisha"
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def run(cmd, **kw):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    except OSError:
        sys.exit("Ошибка: не удалось запустить %s." % os.path.basename(cmd[0]))
    if r.returncode != 0:
        # PostgreSQL может включить в stderr строки данных, SQL и секреты.
        text = r.stderr.lower()
        if 'role' in text and 'does not exist' in text:
            hint = 'Не найдена роль; проверьте наличие ролей afisha_*.'
        elif 'permission denied' in text or 'must be owner' in text:
            hint = 'Недостаточно прав; проверьте роль администратора и владельцев.'
        elif 'connection' in text or 'could not connect' in text:
            hint = 'Проверьте подключение к PostgreSQL.'
        elif 'not a valid archive' in text or 'unsupported version' in text or 'could not read' in text:
            hint = 'Проверьте архив и совместимость версии PostgreSQL.'
        else:
            hint = 'Проверьте архив, роли, права и подключение; подробности могут содержать данные и не выводятся.'
        sys.exit("Ошибка %s (код %d). %s" % (os.path.basename(cmd[0]), r.returncode, hint))
    return r.stdout


def identifier(value):
    if not _IDENTIFIER.fullmatch(value or ''):
        raise ValueError('Имя базы: только строчные латинские буквы, цифры и подчёркивание, не более 63 символов')
    return value


def psql(user, db, sql):
    return run(["psql", "-U", user, "-d", db, "-At", "-v", "ON_ERROR_STOP=1", "-c", sql])


def table_counts(user, db):
    names = psql(user, db, f"SELECT tablename FROM pg_tables WHERE schemaname='{SCHEMA}' ORDER BY 1").split()
    if not names or any(not _IDENTIFIER.fullmatch(n) for n in names):
        sys.exit('Ошибка: отсутствуют таблицы схемы или имена таблиц не поддерживаются.')
    sql = " UNION ALL ".join(f"SELECT '{n}', count(*) FROM {SCHEMA}.{n}" for n in names)
    return {k: int(v) for k, v in (ln.split("|") for ln in psql(user, db, sql).splitlines())}


def database_locale(user, db):
    raw = psql(user, db, "SELECT datlocprovider, datcollate, datctype FROM pg_database WHERE datname = current_database()").strip().split('|')
    if len(raw) != 3 or raw[0] != 'c':
        sys.exit('Ошибка: поддерживаются только базы с libc-локалью; ICU требует отдельной процедуры.')
    return {'provider': raw[0], 'collate': raw[1], 'ctype': raw[2]}


def restore_locale(meta, a):
    stored = meta.get('locale')
    override = None
    if a.lc_collate and a.lc_ctype:
        override = {'provider': 'c', 'collate': a.lc_collate, 'ctype': a.lc_ctype}
    if stored is None:
        if override is None:
            sys.exit('Ошибка: в старых метаданных нет локали; укажите обе исходные --lc-collate и --lc-ctype.')
        stored = override
    elif override and override != stored:
        sys.exit('Ошибка: указанные локали не совпадают с метаданными копии.')
    if not isinstance(stored, dict) or stored.get('provider') != 'c':
        sys.exit('Ошибка: поддерживаются только базы с libc-локалью.')
    for key in ('collate', 'ctype'):
        if not isinstance(stored.get(key), str) or not re.fullmatch(r'[A-Za-z0-9_.@-]{1,100}', stored[key]):
            sys.exit('Ошибка: неверная локаль в метаданных копии.')
    return stored


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def save_meta(path, meta):
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix='.backup-meta-', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def read_meta(fn, db):
    try:
        with open(fn + '.json', encoding='utf-8') as f:
            meta = json.load(f)
        if meta['file'] != os.path.basename(fn) or meta['db'] != db or not isinstance(meta['counts'], dict):
            raise ValueError('metadata')
        if not re.fullmatch(r'[0-9a-f]{64}', meta['sha256']):
            raise ValueError('hash')
        return meta
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit('Ошибка: метаданные копии отсутствуют или повреждены.')


def cmd_backup(a):
    os.makedirs(a.dir, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    fn = os.path.join(a.dir, f"{a.db}_{stamp}.dump")
    try:
        fd = os.open(fn, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        sys.exit('Ошибка: копия с таким временем уже существует; повторите позже.')
    os.close(fd)
    try:
        run(["pg_dump", "-U", a.user, "-d", a.db, "-Fc", "-Z", "6", "-f", fn])
        meta = dict(file=os.path.basename(fn), created=dt.datetime.now().isoformat(timespec="seconds"),
                    size=os.path.getsize(fn), sha256=sha256(fn), db=a.db, counts=table_counts(a.user, a.db),
                    locale=database_locale(a.user, a.db))
        save_meta(fn + '.json', meta)
    except BaseException:
        if os.path.exists(fn):
            os.remove(fn)
        raise
    print(f"Копия создана: {fn} ({meta['size'] / 1e6:.1f} МБ), SHA-256 {meta['sha256'][:16]}…")
    rotate(a)


def backups(d, db=None):
    files = sorted(f for f in os.listdir(d) if f.endswith('.dump')) if os.path.isdir(d) else []
    if db is None:
        return files
    pattern = re.compile(r'^' + re.escape(db) + r'_\d{8}_\d{6}\.dump$')
    return [f for f in files if pattern.fullmatch(f)]


def rotate(a):
    """Хранить N последних, первую за M недель и последнюю проверенную копию."""
    if a.keep_daily < 0 or a.keep_weekly < 0:
        sys.exit('Ошибка: параметры ротации не могут быть отрицательными.')
    if a.keep_daily == 0 and a.keep_weekly == 0:
        print('Ротация отключена: все копии сохранены.')
        return
    files = backups(a.dir, a.db)
    valid_dates = {}
    for f in files:
        try:
            valid_dates[f] = dt.datetime.strptime(f[-20:-5], '%Y%m%d_%H%M%S')
        except ValueError:
            print('Ротация пропущена: некорректное имя копии.')
            return
    verified = []
    for f in files:
        fn = os.path.join(a.dir, f)
        try:
            meta = read_meta(fn, a.db)
            if meta.get('verified_sha256') == meta['sha256'] and sha256(fn) == meta['sha256']:
                verified.append(f)
        except (SystemExit, OSError):
            continue
    if not verified:
        print('Ротация пропущена: нет копии с подтверждённым восстановлением и контрольной суммой.')
        return
    keep = set(files[-a.keep_daily:]) if a.keep_daily else set()
    weeks = {}
    for f in files:
        weeks.setdefault(valid_dates[f].isocalendar()[:2], f)
    if a.keep_weekly:
        keep.update(weeks[wk] for wk in sorted(weeks)[-a.keep_weekly:])
    keep.add(verified[-1])
    for f in files:
        if f not in keep:
            for ext in ('', '.json'):
                try:
                    os.remove(os.path.join(a.dir, f + ext))
                except FileNotFoundError:
                    pass
            print(f'Удалена устаревшая копия: {f}')


def latest(a):
    if a.file:
        return a.file
    files = backups(a.dir, a.db)
    if not files:
        sys.exit('Копий нет.')
    return os.path.join(a.dir, files[-1])


def create_database(user, db, locale):
    identifier(db)
    psql(user, 'postgres', f"CREATE DATABASE {db} OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE '{locale['collate']}' LC_CTYPE '{locale['ctype']}'")


def create_restore_db(user, db, locale):
    create_database(user, db, locale)
    psql(user, 'postgres', f'REVOKE ALL ON DATABASE {db} FROM PUBLIC; GRANT CONNECT ON DATABASE {db} TO afisha_owner, afisha_app, afisha_readonly, afisha_backup; ALTER DATABASE {db} SET search_path = afisha, public')
    psql(user, db, 'CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public; CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public; REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT USAGE ON SCHEMA public TO afisha_owner, afisha_app, afisha_readonly, afisha_backup; GRANT CREATE ON SCHEMA public TO afisha_owner')


def restore_archive(user, db, fn):
    run(['pg_restore', '-U', user, '-d', db, '--exit-on-error', fn])


def check_hash(fn, meta):
    if sha256(fn) != meta['sha256']:
        sys.exit('Ошибка: контрольная сумма копии не совпадает — файл повреждён.')


def cmd_verify(a):
    fn = latest(a)
    meta = read_meta(fn, a.db)
    check_hash(fn, meta)
    locale = restore_locale(meta, a)
    tmp = ('afisha_verify_' + uuid.uuid4().hex[:16])
    created = False
    try:
        # Если создание прошло, но настройка завершилась ошибкой, БД всё равно нужно удалить.
        create_database(a.admin_user, tmp, locale)
        created = True
        psql(a.admin_user, tmp, 'CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public; CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public')
        restore_archive(a.admin_user, tmp, fn)
        got = table_counts(a.admin_user, tmp)
        if got != meta['counts']:
            sys.exit('Ошибка: набор таблиц или количество строк не совпало с метаданными.')
        check_hash(fn, meta)
    finally:
        if created:
            psql(a.admin_user, 'postgres', f'DROP DATABASE IF EXISTS {tmp}')
    meta['verified_sha256'] = meta['sha256']
    meta['verified_at'] = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    save_meta(fn + '.json', meta)
    print(f"Проверка пройдена: {os.path.basename(fn)} восстановлен, таблиц {len(got)}, строк {sum(got.values())}; SHA-256 и счётчики совпадают. Это не полное сравнение данных.")


def cmd_restore(a):
    fn = latest(a)
    meta = read_meta(fn, a.db)
    check_hash(fn, meta)
    locale = restore_locale(meta, a)
    create_restore_db(a.admin_user, a.target_db, locale)
    restore_archive(a.admin_user, a.target_db, fn)
    if table_counts(a.admin_user, a.target_db) != meta['counts']:
        sys.exit('Ошибка: набор таблиц или количество строк не совпало с метаданными; БД оставлена для разбора.')
    check_hash(fn, meta)
    psql(a.admin_user, 'postgres', f"COMMENT ON DATABASE {a.target_db} IS 'afisha11-backup-sha256:{meta['sha256']}'")
    print(f'Восстановлено в базу {a.target_db}. Проверьте данные, права и работу приложения.')


def cmd_list(a):
    for f in backups(a.dir, a.db):
        p = os.path.join(a.dir, f)
        print(f'{f}\t{os.path.getsize(p) / 1e6:.1f} МБ')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=['backup', 'verify', 'restore', 'list'])
    ap.add_argument('--dir', default='backups')
    ap.add_argument('--db', default=DB)
    ap.add_argument('--user', default='afisha_backup', help='роль для pg_dump')
    ap.add_argument('--admin-user', default='postgres', help='роль для проверки/восстановления')
    ap.add_argument('--file')
    ap.add_argument('--target-db')
    ap.add_argument('--lc-collate', help='исходная libc LC_COLLATE для старого архива без метаданных локали')
    ap.add_argument('--lc-ctype', help='исходная libc LC_CTYPE для старого архива без метаданных локали')
    ap.add_argument('--keep-daily', type=int, default=7)
    ap.add_argument('--keep-weekly', type=int, default=4)
    a = ap.parse_args()
    try:
        identifier(a.db)
        if a.target_db:
            identifier(a.target_db)
    except ValueError as exc:
        ap.error(str(exc))
    if bool(a.lc_collate) != bool(a.lc_ctype):
        ap.error('локали --lc-collate и --lc-ctype задаются вместе')
    if a.keep_daily < 0 or a.keep_weekly < 0:
        ap.error('параметры ротации не могут быть отрицательными')
    if a.command == 'restore' and not a.target_db:
        ap.error('для restore нужен --target-db')
    {'backup': cmd_backup, 'verify': cmd_verify, 'restore': cmd_restore, 'list': cmd_list}[a.command](a)


if __name__ == '__main__':
    main()
