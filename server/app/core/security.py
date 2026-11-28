"""Безопасность: пароли Argon2id, токены JWT, refresh-токены, TOTP (RFC 6238), маскирование данных."""
import base64
import hashlib
import hmac
import re
import secrets
import struct
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from jose import JWTError, jwt
from jose.exceptions import ExpiredSignatureError

JWT_ALG = "HS256"
ISSUER_NAME = "Афиша 11"

# ---------------------------------------------------------------- пароли

_hasher = PasswordHasher()  # Argon2id, параметры библиотеки по умолчанию
_DUMMY_HASH = _hasher.hash("dummy-password-for-timing")


def configure_hasher(time_cost: int, memory_cost: int, parallelism: int = 1) -> None:
    """Облегчённые параметры Argon2id — только для тестов (в работе используются значения по умолчанию)."""
    global _hasher, _DUMMY_HASH
    _hasher = PasswordHasher(time_cost=time_cost, memory_cost=memory_cost, parallelism=parallelism)
    _DUMMY_HASH = _hasher.hash("dummy-password-for-timing")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def dummy_verify() -> None:
    """Проверка «вхолостую»: время ответа не выдаёт, существует ли логин."""
    verify_password(_DUMMY_HASH, "wrong-password")


def needs_rehash(stored_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return False


def password_problems(password: str) -> List[str]:
    """Политика пароля (приложение И): от 8 символов, строчные и заглавные буквы, цифра."""
    problems = []
    if len(password) < 8:
        problems.append("Пароль короче 8 символов")
    if len(password) > 128:
        problems.append("Пароль длиннее 128 символов")
    if not (re.search(r"[a-zа-яё]", password) and re.search(r"[A-ZА-ЯЁ]", password) and re.search(r"[0-9]", password)):
        problems.append("Добавьте заглавные и строчные буквы и цифру")
    return problems


def temp_password(length: int = 12) -> str:
    """Временный пароль, удовлетворяющий политике (показывается один раз)."""
    lower, upper, digits = "abcdefghjkmnpqrstuvwxyz", "ABCDEFGHJKMNPQRSTUVWXYZ", "23456789"
    chars = [secrets.choice(lower), secrets.choice(upper), secrets.choice(digits)]
    pool = lower + upper + digits
    chars += [secrets.choice(pool) for _ in range(length - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


# ---------------------------------------------------------------- JWT

def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_token(secret: str, subject: int, typ: str, lifetime: timedelta, **claims: Any) -> str:
    now = _now()
    payload = {"sub": str(subject), "typ": typ, "iat": int(now.timestamp()), "exp": int((now + lifetime).timestamp()),
               "jti": secrets.token_hex(8)}
    payload.update(claims)
    return jwt.encode(payload, secret, algorithm=JWT_ALG)


class TokenError(Exception):
    def __init__(self, message: str, expired: bool = False):
        super().__init__(message)
        self.expired = expired


def decode_token(secret: str, token: str, typ: str) -> Dict[str, Any]:
    try:
        payload = jwt.decode(token, secret, algorithms=[JWT_ALG], options={"verify_aud": False})
    except ExpiredSignatureError:
        raise TokenError("Срок действия токена истёк", expired=True)
    except JWTError:
        raise TokenError("Недействительный токен")
    if payload.get("typ") != typ:
        raise TokenError("Токен не подходит для этого действия")
    try:
        payload["uid"] = int(payload["sub"])
    except (KeyError, ValueError, TypeError):
        raise TokenError("Недействительный токен")
    return payload


# ---------------------------------------------------------------- refresh-токен

def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _refresh_sig(secret: str, body: str) -> str:
    return _b64(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())[:22]


def new_refresh_token(secret: str, session_id: int) -> str:
    """Токен вида <сеанс>.<случайная часть>.<подпись>. Подпись исключает перебор номеров сеансов:
    поддельный токен отвергается без обращения к БД, а подлинный, но устаревший — признак повторного использования."""
    body = "%d.%s" % (session_id, secrets.token_urlsafe(24))
    return body + "." + _refresh_sig(secret, body)


def parse_refresh_token(secret: str, token: str) -> Optional[int]:
    """Возвращает номер сеанса, если токен подлинный (подпись верна), иначе None."""
    parts = (token or "").split(".")
    if len(parts) != 3 or not parts[0].isdigit() or len(token) > 200:
        return None
    body = parts[0] + "." + parts[1]
    if not hmac.compare_digest(_refresh_sig(secret, body), parts[2]):
        return None
    return int(parts[0])


def same_hash(a: str, b: str) -> bool:
    return hmac.compare_digest(a.strip(), b.strip())


# ---------------------------------------------------------------- TOTP (RFC 6238)

_totp_lock = threading.Lock()
_totp_last_counter: Dict[int, int] = {}


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _hotp(secret_b32: str, counter: int, digits: int = 6) -> str:
    padded = secret_b32.upper() + "=" * (-len(secret_b32) % 8)
    key = base64.b32decode(padded, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def totp_at(secret_b32: str, moment: Optional[float] = None, step: int = 30, digits: int = 6) -> str:
    return _hotp(secret_b32, int((time.time() if moment is None else moment) // step), digits)


def verify_totp(secret_b32: str, code: str, user_id: Optional[int] = None, window: int = 1, step: int = 30,
                moment: Optional[float] = None) -> bool:
    """Проверка кода с допуском ±window шагов. Повторное использование того же кода отклоняется."""
    code = (code or "").strip().replace(" ", "")
    if not re.fullmatch(r"[0-9]{6}", code):
        return False
    counter_now = int((time.time() if moment is None else moment) // step)
    matched = None
    for delta in range(-window, window + 1):
        counter = counter_now + delta
        if hmac.compare_digest(_hotp(secret_b32, counter), code):
            matched = counter
    if matched is None:
        return False
    if user_id is not None:
        with _totp_lock:
            if _totp_last_counter.get(user_id, -1) >= matched:
                return False
            _totp_last_counter[user_id] = matched
    return True


def forget_totp_counter(user_id: int) -> None:
    with _totp_lock:
        _totp_last_counter.pop(user_id, None)


def otpauth_uri(secret_b32: str, account: str, issuer: str = ISSUER_NAME) -> str:
    label = quote("%s:%s" % (issuer, account), safe="")
    return "otpauth://totp/%s?secret=%s&issuer=%s&algorithm=SHA1&digits=6&period=30" % (label, secret_b32, quote(issuer, safe=""))


# ---------------------------------------------------------------- маскирование

def mask_email(email: Optional[str]) -> Optional[str]:
    if not email or "@" not in email:
        return email
    name, domain = email.split("@", 1)
    return (name[:1] + "***@" + domain) if name else "***@" + domain


def mask_name(name: Optional[str]) -> Optional[str]:
    if not name:
        return name
    return " ".join((part[:1] + "***") if len(part) > 1 else part for part in name.split())


def mask_phone(phone: Optional[str]) -> Optional[str]:
    if not phone:
        return phone
    return phone[:2] + "*" * max(0, len(phone) - 4) + phone[-2:]


def luhn_ok(number: str) -> bool:
    digits = [int(c) for c in number if c.isdigit()]
    if len(digits) != len(number) or not digits:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0
