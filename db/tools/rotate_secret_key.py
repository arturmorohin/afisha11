#!/usr/bin/env python3
"""Офлайн-перешифрование секретов pgcrypto после подтверждённого backup.

Порядок и ограничения описаны в db/README.md. Пароли не принимаются как аргументы:
два ключа запрашиваются на терминале без эха. Все процессы сервера должны быть
остановлены до создания backup и до полной смены конфигурации. Перед запуском
нужно восстановить указанную проверенную копию в отдельную контрольную БД.
"""
import argparse
import getpass
import os
import sys

import psycopg
from psycopg import sql

import backup


class RotationError(Exception):
    pass


def require_safe_logging(conn):
    settings = dict(conn.execute("""
        SELECT name, setting FROM pg_settings
        WHERE name IN ('log_statement','log_min_duration_statement',
                       'log_min_duration_sample','log_transaction_sample_rate',
                       'log_parameter_max_length_on_error')
    """).fetchall())
    required = {'log_statement': 'none', 'log_min_duration_statement': '-1',
                'log_min_duration_sample': '-1', 'log_transaction_sample_rate': '0',
                'log_parameter_max_length_on_error': '0'}
    if any(settings.get(name) != value for name, value in required.items()):
        raise RotationError('Небезопасные настройки журналирования PostgreSQL: операция запрещена; см. README.')


def table_fingerprints(conn, tables):
    """Потоковый SHA-256 от отсортированных SHA-256 каждой строки; сами строки наружу не выводятся."""
    import hashlib
    result = {}
    for table in tables:
        h = hashlib.sha256()
        count = 0
        query = sql.SQL("SELECT encode(digest(to_jsonb(t)::text, 'sha256'), 'hex') AS h FROM afisha.{} t ORDER BY h").format(sql.Identifier(table))
        with conn.cursor(name='a11_rotate_fingerprint') as cur:
            cur.itersize = 1000
            cur.execute(query)
            for (row_hash,) in cur:
                h.update(row_hash.encode('ascii'))
                count += 1
        result[table] = (count, h.hexdigest())
    return result


def rotate(conn, reference_conn, old_key, new_key, backup_file):
    """Вся проверка и перешифрование — одна транзакция; любые исключения означают ROLLBACK."""
    if not old_key or len(new_key) < 16 or old_key == new_key or new_key == 'change_me_secret':
        raise RotationError('Нужен прежний ключ и другой новый ключ длиной не менее 16 символов.')
    with conn.transaction(), reference_conn.transaction():
        reference_conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        require_safe_logging(conn)
        require_safe_logging(reference_conn)
        dbname, role = conn.execute('SELECT current_database(), current_user').fetchone()
        refname = reference_conn.execute('SELECT current_database()').fetchone()[0]
        if role != 'afisha_owner' or dbname == refname:
            raise RotationError('Нужны роль afisha_owner и отдельная восстановленная база.')
        meta = backup.read_meta(backup_file, dbname)
        backup.check_hash(backup_file, meta)
        if meta.get('verified_sha256') != meta['sha256']:
            raise RotationError('Копия не проверена командой backup.py verify.')
        reference_provenance = reference_conn.execute("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname=current_database()").fetchone()[0]
        if reference_provenance != 'afisha11-backup-sha256:' + meta['sha256']:
            raise RotationError('Контрольная БД восстановлена не из указанной копии или не имеет отметки происхождения.')
        tables = [r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='afisha' ORDER BY tablename")]
        ref_tables = [r[0] for r in reference_conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='afisha' ORDER BY tablename")]
        if not tables or tables != ref_tables or set(tables) != set(meta['counts']):
            raise RotationError('Состав таблиц не совпадает с проверенной копией.')
        conn.execute(sql.SQL('LOCK TABLE {} IN ACCESS EXCLUSIVE MODE').format(
            sql.SQL(', ').join(sql.Identifier('afisha', name) for name in tables)))
        source_fp = table_fingerprints(conn, tables)
        ref_fp = table_fingerprints(reference_conn, tables)
        if source_fp != ref_fp or any(source_fp[t][0] != meta['counts'][t] for t in tables):
            raise RotationError('Данные текущей и восстановленной БД различаются; создайте новый backup при остановленной записи.')
        backup.check_hash(backup_file, meta)
        conn.execute('CREATE TEMP TABLE rotation_check (kind text, id bigint, plain_hash bytea, PRIMARY KEY(kind,id)) ON COMMIT DROP')
        conn.execute("""INSERT INTO rotation_check
            SELECT 'user', id, digest(pgp_sym_decrypt(two_factor_secret_enc, %s), 'sha256')
            FROM afisha.user_account WHERE two_factor_secret_enc IS NOT NULL""", (old_key,))
        conn.execute("""INSERT INTO rotation_check
            SELECT 'source', id, digest(pgp_sym_decrypt(api_key_encrypted, %s), 'sha256')
            FROM afisha.api_source WHERE api_key_encrypted IS NOT NULL""", (old_key,))
        expected = conn.execute('SELECT kind,count(*) FROM rotation_check GROUP BY kind').fetchall()
        conn.execute("""UPDATE afisha.user_account SET two_factor_secret_enc =
            pgp_sym_encrypt(pgp_sym_decrypt(two_factor_secret_enc, %s), %s) WHERE two_factor_secret_enc IS NOT NULL""", (old_key, new_key))
        conn.execute("""UPDATE afisha.api_source SET api_key_encrypted =
            pgp_sym_encrypt(pgp_sym_decrypt(api_key_encrypted, %s), %s) WHERE api_key_encrypted IS NOT NULL""", (old_key, new_key))
        mismatch = conn.execute("""SELECT count(*) FROM rotation_check r
            LEFT JOIN afisha.user_account u ON r.kind='user' AND u.id=r.id
            LEFT JOIN afisha.api_source s ON r.kind='source' AND s.id=r.id
            WHERE r.plain_hash IS DISTINCT FROM CASE r.kind
              WHEN 'user' THEN digest(pgp_sym_decrypt(u.two_factor_secret_enc, %s), 'sha256')
              WHEN 'source' THEN digest(pgp_sym_decrypt(s.api_key_encrypted, %s), 'sha256') END""", (new_key, new_key)).fetchone()[0]
        if mismatch:
            raise RotationError('Контроль перешифрования не прошёл; все изменения откатены.')
        backup.check_hash(backup_file, meta)
        return dict(expected)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--backup', required=True, help='проверенный dump с метаданными')
    ap.add_argument('--backup-db', required=True, help='отдельная БД, восстановленная из этого dump')
    args = ap.parse_args()
    try:
        backup.identifier(args.backup_db)
    except ValueError as exc:
        ap.error(str(exc))
    dsn = os.environ.get('AFISHA_OWNER_DSN')
    if not dsn:
        sys.exit('Задайте AFISHA_OWNER_DSN через защищённую конфигурацию.')
    if not sys.stdin.isatty():
        sys.exit('Ключи можно ввести только с терминала без эха.')
    if input('Все процессы сервера остановлены, backup восстановлен? Для продолжения введите ROTATE: ') != 'ROTATE':
        sys.exit('Операция отменена.')
    try:
        old = getpass.getpass('Старый ключ: ')
        new = getpass.getpass('Новый ключ: ')
        if new != getpass.getpass('Повторите новый ключ: '):
            raise RotationError('Новые ключи не совпадают.')
        owner_dsn = dsn.replace('postgresql+psycopg://', 'postgresql://', 1)
        params = psycopg.conninfo.conninfo_to_dict(owner_dsn)
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            params['dbname'] = args.backup_db
            with psycopg.connect(**params, autocommit=True) as reference:
                counts = rotate(conn, reference, old, new, args.backup)
        print('Перешифрование зафиксировано: секретов 2FA %d, API %d.' % (counts.get('user', 0), counts.get('source', 0)))
        print('Не запускайте старые процессы. Обновите защищённую конфигурацию, запустите новые и проверьте вход и API. Старый ключ нужен для старых копий.')
    except RotationError as exc:
        sys.exit('Операция не выполнена: ' + str(exc))
    except (psycopg.Error, OSError, ValueError):
        # Исключения драйвера могут содержать параметры запроса и DSN.
        sys.exit('Операция не выполнена: ошибка БД, ключа или файла; подробности скрыты. Транзакция откатена.')


if __name__ == '__main__':
    main()
