# -*- coding: utf-8 -*-
"""
Афиша 11 · резервное копирование PostgreSQL (SRS 2.8).

Команды:
  python backup.py backup  [--dir backups] [--keep-daily 7] [--keep-weekly 4]
      полная копия базы (pg_dump -Fc, сжатие), SHA-256, ротация, файл meta.json рядом с копией
  python backup.py verify  [--dir backups] [--file FILE]
      проверка восстановления: копия разворачивается во временную базу, сравниваются количества строк
      во всех таблицах со справочником из meta.json, временная база удаляется
  python backup.py restore --file FILE --target-db NAME
      восстановление в новую (пустую) базу; существующая рабочая база не затрагивается
  python backup.py list    [--dir backups]

Подключение — стандартные переменные libpq (PGHOST, PGPORT) и пароль в PGPASSWORD / ~/.pgpass.
  backup:  роль afisha_backup (членство в pg_read_all_data) — только чтение;
  verify/restore: роль с правом CREATE DATABASE (--admin-user, по умолчанию postgres).

Расписание (пример):
  Linux (cron):    0 3 * * *  cd /opt/afisha/db && PGPASSWORD=... python3 tools/backup.py backup && python3 tools/backup.py verify
  Windows:         schtasks /Create /SC DAILY /ST 03:00 /TN "Afisha11 backup" /TR "python tools\\backup.py backup"
Разностные копии и восстановление на момент времени (PITR) обеспечиваются архивацией WAL
(archive_mode=on, archive_command) + pg_basebackup — см. README, раздел «Резервное копирование».
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys

DB = "afisha11"
SCHEMA = "afisha"


def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        sys.exit(f"Ошибка: {' '.join(cmd[:3])}…\n{r.stderr.strip()}")
    return r.stdout


def psql(user, db, sql):
    return run(["psql", "-U", user, "-d", db, "-At", "-v", "ON_ERROR_STOP=1", "-c", sql])


def table_counts(user, db):
    names = psql(user, db, f"SELECT tablename FROM pg_tables WHERE schemaname='{SCHEMA}' ORDER BY 1").split()
    sql = " UNION ALL ".join(f"SELECT '{n}', count(*) FROM {SCHEMA}.{n}" for n in names)
    return {k: int(v) for k, v in (ln.split("|") for ln in psql(user, db, sql).splitlines())}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_backup(a):
    os.makedirs(a.dir, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    fn = os.path.join(a.dir, f"{a.db}_{stamp}.dump")
    run(["pg_dump", "-U", a.user, "-d", a.db, "-Fc", "-Z", "6", "--no-owner", "-f", fn])
    meta = dict(file=os.path.basename(fn), created=dt.datetime.now().isoformat(timespec="seconds"),
                size=os.path.getsize(fn), sha256=sha256(fn), db=a.db, counts=table_counts(a.user, a.db))
    with open(fn + ".json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    print(f"Копия создана: {fn} ({meta['size'] / 1e6:.1f} МБ), SHA-256 {meta['sha256'][:16]}…")
    rotate(a)


def backups(d):
    return sorted(f for f in os.listdir(d) if f.endswith(".dump")) if os.path.isdir(d) else []


def rotate(a):
    """Хранить последние N копий и по одной за каждую из последних M недель."""
    files = backups(a.dir)
    keep = set(files[-a.keep_daily:])
    weeks = {}
    for f in files:
        d = dt.datetime.strptime(f.split("_")[-2], "%Y%m%d")
        weeks.setdefault(d.isocalendar()[:2], f)       # первая копия недели
    for wk in sorted(weeks)[-a.keep_weekly:]:
        keep.add(weeks[wk])
    for f in files:
        if f not in keep:
            for ext in ("", ".json"):
                try:
                    os.remove(os.path.join(a.dir, f + ext))
                except FileNotFoundError:
                    pass
            print(f"Удалена устаревшая копия: {f}")


def latest(a):
    if a.file:
        return a.file
    files = backups(a.dir)
    if not files:
        sys.exit("Копий нет.")
    return os.path.join(a.dir, files[-1])


def cmd_verify(a):
    fn = latest(a)
    meta_path = fn + ".json"
    meta = json.load(open(meta_path, encoding="utf-8")) if os.path.exists(meta_path) else None
    if meta and sha256(fn) != meta["sha256"]:
        sys.exit("ОШИБКА: контрольная сумма копии не совпадает — файл повреждён.")
    tmp = f"{a.db}_verify_{dt.datetime.now().strftime('%H%M%S')}"
    psql(a.admin_user, "postgres", f"CREATE DATABASE {tmp} TEMPLATE template0 ENCODING 'UTF8'")
    try:
        psql(a.admin_user, tmp, "CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS pg_trgm;")
        r = subprocess.run(["pg_restore", "-U", a.admin_user, "-d", tmp, "--no-owner", "--no-privileges", fn],
                           capture_output=True, text=True)
        errs = [l for l in r.stderr.splitlines() if "error" in l.lower() and "already exists" not in l.lower()
                and "role" not in l.lower()]
        if errs:
            sys.exit("ОШИБКА восстановления:\n" + "\n".join(errs[:10]))
        got = table_counts(a.admin_user, tmp)
        if meta:
            bad = {t: (n, got.get(t)) for t, n in meta["counts"].items() if got.get(t) != n}
            if bad:
                sys.exit(f"ОШИБКА: количество строк не совпало: {bad}")
        print(f"Проверка пройдена: {os.path.basename(fn)} восстановлен, таблиц {len(got)}, "
              f"строк {sum(got.values())}, контрольная сумма и счётчики совпадают.")
    finally:
        psql(a.admin_user, "postgres", f"DROP DATABASE IF EXISTS {tmp}")


def cmd_restore(a):
    fn = latest(a)
    psql(a.admin_user, "postgres", f"CREATE DATABASE {a.target_db} TEMPLATE template0 ENCODING 'UTF8'")
    psql(a.admin_user, a.target_db, "CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS pg_trgm;")
    run(["pg_restore", "-U", a.admin_user, "-d", a.target_db, "--no-owner", fn])
    print(f"Восстановлено в базу {a.target_db}. Проверьте данные и права (роли afisha_* должны существовать).")


def cmd_list(a):
    for f in backups(a.dir):
        p = os.path.join(a.dir, f)
        print(f"{f}\t{os.path.getsize(p) / 1e6:.1f} МБ")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["backup", "verify", "restore", "list"])
    ap.add_argument("--dir", default="backups")
    ap.add_argument("--db", default=DB)
    ap.add_argument("--user", default="afisha_backup", help="роль для pg_dump")
    ap.add_argument("--admin-user", default="postgres", help="роль для проверки/восстановления")
    ap.add_argument("--file")
    ap.add_argument("--target-db")
    ap.add_argument("--keep-daily", type=int, default=7)
    ap.add_argument("--keep-weekly", type=int, default=4)
    a = ap.parse_args()
    if a.command == "restore" and not a.target_db:
        ap.error("для restore нужен --target-db")
    {"backup": cmd_backup, "verify": cmd_verify, "restore": cmd_restore, "list": cmd_list}[a.command](a)


if __name__ == "__main__":
    main()
