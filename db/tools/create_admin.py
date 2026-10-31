# -*- coding: utf-8 -*-
"""
Создание учётной записи администратора «Афиша 11» (первый запуск боевой базы, установленной с -v no_seed=1).

Что делает
  * хэширует пароль Argon2id (argon2-cffi, параметры по умолчанию библиотеки: m=64 МиБ, t=3, p=4);
  * генерирует секрет TOTP (RFC 6238: SHA-1, 6 цифр, шаг 30 с) и сохраняет его зашифрованным
    (pgp_sym_encrypt, ключ — переменная окружения AFISHA_SECRET_KEY); двухфакторная проверка администратора обязательна;
  * печатает адрес otpauth:// и секрет для приложения-аутентификатора — они показываются один раз.

Зависимости: psycopg 3 и argon2-cffi (pip install "psycopg[binary]" argon2-cffi). TOTP реализован стандартной библиотекой;
серверная часть может проверять коды через pyotp — алгоритм тот же.

Примеры
  export AFISHA_SECRET_KEY='<длинная случайная строка, хранится только у сервера>'
  python tools/create_admin.py create --dsn "postgresql://afisha_owner@localhost:5432/afisha11" \\
         --login root --email root@example.com --name "Иванов Иван"          # пароль запросит дважды
  python tools/create_admin.py create ... --update                           # сменить пароль и 2FA существующего администратора
  python tools/create_admin.py verify --login root --code 123456             # сверить код из приложения с сохранённым секретом
  python tools/create_admin.py selftest                                      # проверка TOTP по контрольным векторам RFC 6238

Пароль можно передать не вопросом, а переменной окружения: --password-env ADMIN_PASSWORD.
Подключение: --dsn или переменные libpq (PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE). Роль подключения — владелец схемы
(afisha_owner) или afisha_app: нужны права на запись в user_account.
"""
import argparse
import base64
import getpass
import hashlib
import hmac
import os
import re
import secrets
import struct
import sys
import time
from urllib.parse import quote

DEMO_KEY = "change_me_secret"          # ключ демо-данных; для боевой базы запрещён
LOGIN_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ISSUER = "Afisha11"


# ---------------------------------------------------------------------------------------------- TOTP (RFC 6238)
def new_secret():
    """Случайный секрет 160 бит в base32 (32 символа без дополнения)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def totp(secret_b32, at=None, digits=6, period=30):
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8), casefold=True)
    counter = int((time.time() if at is None else at) // period)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    value = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(value).zfill(digits)


def totp_ok(secret_b32, code, window=1, period=30):
    """Код верен, если совпал с текущим или с соседними шагами (допуск на расхождение часов)."""
    now = time.time()
    return any(hmac.compare_digest(totp(secret_b32, now + k * period), code.strip()) for k in range(-window, window + 1))


def otpauth_uri(secret_b32, login):
    label = quote(f"{ISSUER}:{login}")
    return f"otpauth://totp/{label}?secret={secret_b32}&issuer={ISSUER}&algorithm=SHA1&digits=6&period=30"


def selftest():
    """Контрольные векторы RFC 6238 (приложение B, SHA-1, секрет «12345678901234567890»): 8 цифр, затем те же 6."""
    secret = base64.b32encode(b"12345678901234567890").decode("ascii").rstrip("=")
    vectors = {59: "94287082", 1111111109: "07081804", 1111111111: "14050471", 1234567890: "89005924", 2000000000: "69279037"}
    for t, expected in vectors.items():
        got = totp(secret, t, digits=8)
        assert got == expected, f"T={t}: ожидали {expected}, получили {got}"
        assert totp(secret, t) == expected[-6:], f"T={t}: шестизначный код"
    assert len(new_secret()) == 32 and new_secret() != new_secret()
    assert totp_ok(secret, totp(secret)) and not totp_ok(secret, "000000" if totp(secret) != "000000" else "111111")
    print("TOTP: контрольные векторы RFC 6238 пройдены")


# ---------------------------------------------------------------------------------------------- проверки ввода
def password_problem(pw):
    """Те же правила, что в интерфейсе: не короче 8 символов, строчная и заглавная буквы, цифра."""
    if len(pw) < 8:
        return "пароль короче 8 символов"
    if not (re.search(r"[a-zа-яё]", pw) and re.search(r"[A-ZА-ЯЁ]", pw) and re.search(r"\d", pw)):
        return "нужны строчная и заглавная буквы и цифра"
    return ""


def read_password(args):
    if args.password_env:
        pw = os.environ.get(args.password_env, "")
        if not pw:
            sys.exit(f"Переменная окружения {args.password_env} пуста.")
    else:
        pw = getpass.getpass("Пароль администратора: ")
        if pw != getpass.getpass("Повторите пароль: "):
            sys.exit("Пароли не совпали.")
    problem = password_problem(pw)
    if problem:
        sys.exit(f"Пароль не подходит: {problem}.")
    return pw


def secret_key():
    key = os.environ.get("AFISHA_SECRET_KEY", "")
    if len(key) < 16:
        sys.exit("Задайте переменную окружения AFISHA_SECRET_KEY (не короче 16 символов): ключ шифрования секретов, "
                 "он хранится только у сервера.")
    if key == DEMO_KEY:
        sys.exit("Ключ демо-данных нельзя использовать для боевой базы.")
    return key


def connect(dsn):
    try:
        import psycopg
    except ImportError:
        sys.exit('Нужен psycopg 3: pip install "psycopg[binary]"')
    conn = psycopg.connect(dsn or "", autocommit=False)
    conn.execute("SET search_path = afisha, public")
    return conn


# ---------------------------------------------------------------------------------------------- команды
def cmd_create(args):
    if not LOGIN_RE.match(args.login):
        sys.exit("Логин: 3–20 символов, латиница, цифры и _.")
    if not EMAIL_RE.match(args.email):
        sys.exit("Адрес e-mail указан неверно.")
    if not args.name.strip():
        sys.exit("Укажите ФИО.")
    key = secret_key()
    password = read_password(args)
    try:
        from argon2 import PasswordHasher
    except ImportError:
        sys.exit("Нужен argon2-cffi: pip install argon2-cffi")
    pw_hash = PasswordHasher().hash(password)
    secret = new_secret()

    conn = connect(args.dsn)
    with conn:
        cur = conn.cursor()
        cur.execute("SELECT id FROM user_role WHERE code = 'admin'")
        row = cur.fetchone()
        if not row:
            sys.exit("В базе нет роли admin: сначала выполните миграции (V010 — справочные данные).")
        role_id = row[0]
        cur.execute("SELECT id, login FROM user_account WHERE lower(login) = lower(%s) OR lower(email) = lower(%s)",
                    (args.login, args.email))
        exist = cur.fetchone()
        if exist and not args.update:
            sys.exit(f"Учётная запись уже есть (id {exist[0]}, логин {exist[1]}). Чтобы сменить пароль и 2FA, добавьте --update.")
        if exist:
            cur.execute("""UPDATE user_account
                              SET role_id = %s, password_hash = %s, two_factor_enabled = TRUE,
                                  two_factor_secret_enc = pgp_sym_encrypt(%s, %s), is_active = TRUE,
                                  must_change_password = FALSE, failed_login_count = 0, locked_until = NULL,
                                  password_changed_at = now()
                            WHERE id = %s AND deleted_at IS NULL RETURNING id""",
                        (role_id, pw_hash, secret, key, exist[0]))
            if cur.fetchone() is None:
                sys.exit("Учётная запись удалена (корзина) — восстановите её или выберите другой логин.")
            uid, action = exist[0], "обновлена"
        else:
            cur.execute("""INSERT INTO user_account (role_id, login, email, password_hash, full_name,
                                                     two_factor_enabled, two_factor_secret_enc)
                           VALUES (%s, %s, %s, %s, %s, TRUE, pgp_sym_encrypt(%s, %s)) RETURNING id""",
                        (role_id, args.login, args.email, pw_hash, args.name.strip(), secret, key))
            uid, action = cur.fetchone()[0], "создана"
    conn.close()

    print(f"Учётная запись администратора {action}: id {uid}, логин {args.login}.")
    print()
    print("Добавьте её в приложение-аутентификатор (показывается один раз):")
    print(f"  секрет для ручного ввода: {secret}")
    print(f"  адрес otpauth://:         {otpauth_uri(secret, args.login)}")
    print(f"Проверка: python tools/create_admin.py verify --login {args.login} --code <код из приложения>")


def cmd_verify(args):
    key = secret_key()
    conn = connect(args.dsn)
    with conn:
        cur = conn.cursor()
        cur.execute("""SELECT pgp_sym_decrypt(two_factor_secret_enc, %s), two_factor_enabled
                         FROM user_account WHERE lower(login) = lower(%s) AND deleted_at IS NULL""", (key, args.login))
        row = cur.fetchone()
    conn.close()
    if not row or not row[0] or not row[1]:
        sys.exit("У пользователя нет включённой двухфакторной проверки (или он не найден).")
    if totp_ok(row[0], args.code):
        print("Код верен.")
    else:
        sys.exit("Код неверен (проверьте время на устройстве и на сервере).")


def main():
    ap = argparse.ArgumentParser(description="Создание администратора «Афиша 11» с обязательной 2FA")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("create", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--dsn", default=os.environ.get("AFISHA_DSN", ""),
                       help="строка подключения libpq; по умолчанию AFISHA_DSN или переменные PGHOST, PGUSER, PGPASSWORD…")
        p.add_argument("--login", required=True)
        if name == "create":
            p.add_argument("--email", required=True)
            p.add_argument("--name", required=True, help="ФИО")
            p.add_argument("--password-env", default="", help="имя переменной окружения с паролем (иначе пароль запрашивается)")
            p.add_argument("--update", action="store_true", help="если запись уже есть — сменить пароль и секрет 2FA")
        else:
            p.add_argument("--code", required=True, help="шестизначный код из приложения-аутентификатора")
    sub.add_parser("selftest", help="проверка TOTP по контрольным векторам RFC 6238")
    args = ap.parse_args()
    {"create": cmd_create, "verify": cmd_verify, "selftest": lambda a: selftest()}[args.cmd](args)


if __name__ == "__main__":
    main()
