"""Аутентификация: регистрация, вход с блокировкой, 2FA, сеансы и refresh-токены (БП-23, АУТ-01…АУТ-10).

Попытки входа считаются в user_account (failed_login_count, locked_until): после max_login_attempts неудач вход
блокируется на login_lock_minutes, успешный вход сбрасывает счётчик. Секрет TOTP хранится зашифрованным
(pgp_sym_encrypt, ключ — AFISHA_SECRET_KEY). Для неудачных исходов транзакция фиксируется (счётчик должен
сохраниться), а ошибка выбрасывается уже после неё.
"""
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.engine import Connection

from ..core import security
from ..core.config import Settings
from ..core.errors import ApiError, HTTP_TITLES, ua_error, unauthorized, unprocessable
from ..db import sql as q
from ..db.session import run_tx
from . import audit
from . import settings as sysset

def consume_totp(conn: Connection, user_id: int, secret: str, code: str) -> bool:
    """Вызывающий обязан держать FOR UPDATE user_account до завершения транзакции."""
    counter = security.totp_counter(secret, code)
    if counter is None:
        return False
    accepted = q.scalar(conn, """
        INSERT INTO two_factor_state (user_id, last_counter) VALUES (:uid, :counter)
        ON CONFLICT (user_id) DO UPDATE SET last_counter = EXCLUDED.last_counter
        WHERE two_factor_state.last_counter < EXCLUDED.last_counter
        RETURNING last_counter
    """, {"uid": user_id, "counter": counter})
    return accepted is not None


def locked_error(seconds: int) -> ApiError:
    minutes = max(1, -(-seconds // 60))
    return ApiError(423, "login_locked", HTTP_TITLES[423],
                    "Вход временно заблокирован из-за неудачных попыток. Повторите через %d мин." % minutes,
                    headers={"Retry-After": str(seconds)}, extra={"retry_after_seconds": seconds})


def invalid_credentials() -> ApiError:
    return unauthorized("Неверный логин или пароль", code="invalid_credentials")


def _remaining(until: datetime, now: datetime) -> int:
    return max(1, int((until - now).total_seconds()) + 1)


# ---------------------------------------------------------------- сеансы и токены

def create_session(conn: Connection, user_id: int, ip: Optional[str], device: Optional[str], s: Settings) -> Tuple[int, str]:
    """Создаёт сеанс и возвращает (номер, refresh-токен). Номер нужен для токена, поэтому хэш записывается вторым шагом."""
    expires = datetime.now(timezone.utc) + timedelta(days=s.refresh_token_days)
    sid = q.scalar(conn, """
        INSERT INTO user_session (user_id, refresh_token_hash, device_info, ip_address, expires_at)
        VALUES (:u, :h, :d, CAST(:ip AS inet), :e) RETURNING id
    """, {"u": user_id, "h": secrets.token_hex(32), "d": (device or None) and device[:200], "ip": ip, "e": expires})
    refresh = security.new_refresh_token(s.jwt_secret, sid)
    q.execute(conn, "UPDATE user_session SET refresh_token_hash = :h WHERE id = :id", {"h": security.sha256_hex(refresh), "id": sid})
    return sid, refresh


def access_token(s: Settings, user_id: int, sid: int, role: str) -> str:
    return security.create_token(s.jwt_secret, user_id, "access", timedelta(minutes=s.access_token_minutes), sid=sid, role=role)


def token_response(s: Settings, u: Dict[str, Any], sid: int, refresh: str) -> Dict[str, Any]:
    return {
        "access_token": access_token(s, u["id"], sid, u["role"]),
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": s.access_token_minutes * 60,
        "user": {"id": u["id"], "login": u["login"], "role": u["role"], "full_name": u.get("full_name")},
        "must_change_password": bool(u.get("must_change_password")),
        "two_factor_setup_required": u["role"] == "admin" and not u.get("two_factor_enabled"),
    }


def _success(conn: Connection, u: Dict[str, Any], ip: Optional[str], device: Optional[str], s: Settings) -> Dict[str, Any]:
    q.execute(conn, "UPDATE user_account SET failed_login_count = 0, locked_until = NULL, last_login_at = CURRENT_TIMESTAMP WHERE id = :id",
              {"id": u["id"]})
    sid, refresh = create_session(conn, u["id"], ip, device, s)
    audit.write(conn, u["id"], "login", "user_account", u["id"], "info", None, {"session_id": sid, "device": device}, ip)
    return token_response(s, u, sid, refresh)


_LOGIN_SQL = """
    SELECT u.id, u.login, u.email, u.full_name, u.password_hash, u.is_active, u.deleted_at, u.must_change_password,
           u.two_factor_enabled, u.failed_login_count, u.locked_until, r.code AS role
      FROM user_account u JOIN user_role r ON r.id = u.role_id
     WHERE lower(u.login) = lower(:i) OR lower(u.email) = lower(:i)
     ORDER BY (lower(u.login) = lower(:i)) DESC
     LIMIT 1
       FOR UPDATE OF u
"""


def _register_failure(conn: Connection, u: Dict[str, Any], now: datetime, ip: Optional[str], reason: str) -> Optional[int]:
    """Увеличивает счётчик неудач; возвращает секунды блокировки, если вход заблокирован этой попыткой."""
    max_attempts = int(sysset.get("max_login_attempts", conn))
    lock_minutes = int(sysset.get("login_lock_minutes", conn))
    count = int(u["failed_login_count"]) + 1
    locked: Optional[datetime] = None
    if count >= max_attempts:
        locked = now + timedelta(minutes=lock_minutes)
        count = 0
    q.execute(conn, "UPDATE user_account SET failed_login_count = :c, locked_until = :l WHERE id = :id",
              {"c": count, "l": locked, "id": u["id"]})
    audit.write(conn, u["id"], "login_failed", "user_account", u["id"], "warning" if locked is None else "security",
                None, {"reason": reason, "locked": locked is not None}, ip)
    return _remaining(locked, now) if locked else None


def login(login_value: str, password: str, ip: Optional[str], device: Optional[str], s: Settings) -> Dict[str, Any]:
    def tx(conn: Connection):
        now = datetime.now(timezone.utc)
        u = q.one(conn, _LOGIN_SQL, {"i": login_value.strip()})
        if u is None or u["deleted_at"] is not None:
            security.dummy_verify()
            audit.write(conn, None, "login_failed", "user_account", None, "warning", None,
                        {"login": login_value.strip()[:60], "reason": "unknown_user"}, ip)
            return "bad", None
        if u["locked_until"] is not None and u["locked_until"] > now:
            return "locked", _remaining(u["locked_until"], now)
        if not security.verify_password(u["password_hash"], password):
            secs = _register_failure(conn, u, now, ip, "bad_password")
            return ("locked", secs) if secs else ("bad", None)
        if not u["is_active"]:
            audit.write(conn, u["id"], "login_failed", "user_account", u["id"], "warning", None, {"reason": "blocked"}, ip)
            return "blocked", None
        if security.needs_rehash(u["password_hash"]):
            q.execute(conn, "UPDATE user_account SET password_hash = :h WHERE id = :id",
                      {"h": security.hash_password(password), "id": u["id"]})
        if u["two_factor_enabled"]:
            return "challenge", u["id"]
        return "ok", _success(conn, u, ip, device, s)

    status, data = run_tx(tx, ip=ip)
    if status == "ok":
        return data
    if status == "challenge":
        token = security.create_token(s.jwt_secret, data, "challenge", timedelta(seconds=s.challenge_token_seconds))
        return {"two_factor_required": True, "challenge_token": token, "expires_in": s.challenge_token_seconds}
    if status == "locked":
        raise locked_error(data)
    if status == "blocked":
        raise ua_error("UA040", "Учётная запись заблокирована")
    raise invalid_credentials()


def verify_two_factor(challenge: str, code: str, ip: Optional[str], device: Optional[str], s: Settings) -> Dict[str, Any]:
    try:
        payload = security.decode_token(s.jwt_secret, challenge, "challenge")
    except security.TokenError as exc:
        raise unauthorized(str(exc) if exc.expired else "Недействительный токен подтверждения", code="invalid_challenge")
    uid = payload["uid"]
    jti = payload.get("jti")
    exp = payload.get("exp")
    if not isinstance(jti, str) or not 1 <= len(jti) <= 128 or not isinstance(exp, int) or isinstance(exp, bool):
        raise unauthorized("Недействительный токен подтверждения", code="invalid_challenge")

    jti = security.sha256_hex(jti)

    def tx(conn: Connection):
        now = datetime.now(timezone.utc)
        u = q.one(conn, """
            SELECT u.id, u.login, u.email, u.full_name, u.is_active, u.deleted_at, u.must_change_password,
                   u.two_factor_enabled, u.failed_login_count, u.locked_until, r.code AS role,
                   pgp_sym_decrypt(u.two_factor_secret_enc, :key) AS totp_secret
              FROM user_account u JOIN user_role r ON r.id = u.role_id
             WHERE u.id = :id FOR UPDATE OF u
        """, {"id": uid, "key": s.secret_key})
        if u is None or u["deleted_at"] is not None or not u["two_factor_enabled"] or not u["totp_secret"]:
            return "invalid", None
        # Токен может истечь, пока запрос ожидает блокировку строки.
        now = datetime.now(timezone.utc)
        if now.timestamp() >= exp:
            return "invalid", None
        if u["locked_until"] is not None and u["locked_until"] > now:
            return "locked", _remaining(u["locked_until"], now)
        if not u["is_active"]:
            return "blocked", None
        q.execute(conn, "DELETE FROM two_factor_challenge_used WHERE user_id = :uid AND expires_at <= clock_timestamp()", {"uid": uid})
        if q.scalar(conn, "SELECT 1 FROM two_factor_challenge_used WHERE user_id = :uid AND jti = :jti", {"uid": uid, "jti": jti}):
            return "invalid", None
        if not consume_totp(conn, uid, u["totp_secret"], code):
            secs = _register_failure(conn, u, now, ip, "bad_totp")
            return ("locked", secs) if secs else ("bad_code", None)
        q.execute(conn, "INSERT INTO two_factor_challenge_used (user_id, jti, expires_at) VALUES (:uid, :jti, to_timestamp(:exp))",
                  {"uid": uid, "jti": jti, "exp": exp})
        return "ok", _success(conn, u, ip, device, s)

    status, data = run_tx(tx, ip=ip)
    if status == "ok":
        return data
    if status == "locked":
        raise locked_error(data)
    if status == "blocked":
        raise ua_error("UA040", "Учётная запись заблокирована")
    if status == "bad_code":
        raise unauthorized("Неверный код. Проверьте время на устройстве и попробуйте снова", code="invalid_totp")
    raise unauthorized("Недействительный токен подтверждения", code="invalid_challenge")


def refresh(refresh_token: str, ip: Optional[str], s: Settings) -> Dict[str, Any]:
    sid = security.parse_refresh_token(s.jwt_secret, refresh_token)
    if sid is None:
        raise unauthorized("Недействительный refresh-токен", code="invalid_refresh_token")

    def tx(conn: Connection):
        now = datetime.now(timezone.utc)
        row = q.one(conn, """
            SELECT s.id, s.user_id, s.refresh_token_hash, s.expires_at, s.revoked_at,
                   u.id AS id_, u.login, u.full_name, u.is_active, u.deleted_at, u.must_change_password,
                   u.two_factor_enabled, r.code AS role
              FROM user_session s
              JOIN user_account u ON u.id = s.user_id
              JOIN user_role r ON r.id = u.role_id
             WHERE s.id = :sid FOR UPDATE OF s
        """, {"sid": sid})
        if row is None or row["revoked_at"] is not None or row["expires_at"] <= now:
            return "ended", None
        if not security.same_hash(security.sha256_hex(refresh_token), row["refresh_token_hash"]):
            q.execute(conn, "UPDATE user_session SET revoked_at = CURRENT_TIMESTAMP, revoked_reason = 'refresh_reuse' WHERE id = :id", {"id": sid})
            audit.write(conn, row["user_id"], "logout", "user_session", sid, "security", None, {"reason": "refresh_reuse"}, ip)
            return "reuse", None
        if not row["is_active"] or row["deleted_at"] is not None:
            return "blocked", None
        new_refresh = security.new_refresh_token(s.jwt_secret, sid)
        q.execute(conn, """
            UPDATE user_session SET refresh_token_hash = :h, last_seen_at = CURRENT_TIMESTAMP, expires_at = :e
             WHERE id = :id
        """, {"h": security.sha256_hex(new_refresh), "e": now + timedelta(days=s.refresh_token_days), "id": sid})
        user = {"id": row["user_id"], "login": row["login"], "full_name": row["full_name"], "role": row["role"],
                "must_change_password": row["must_change_password"], "two_factor_enabled": row["two_factor_enabled"]}
        return "ok", token_response(s, user, sid, new_refresh)

    status, data = run_tx(tx, ip=ip)
    if status == "ok":
        return data
    if status == "blocked":
        raise ua_error("UA040", "Учётная запись заблокирована")
    if status == "reuse":
        raise unauthorized("Refresh-токен уже использован: сеанс завершён из соображений безопасности, войдите снова",
                           code="refresh_reused")
    raise unauthorized("Сеанс завершён: войдите снова", code="session_ended")


def revoke_session(conn: Connection, session_id: int, reason: str) -> int:
    return q.execute(conn, "UPDATE user_session SET revoked_at = CURRENT_TIMESTAMP, revoked_reason = :r WHERE id = :id AND revoked_at IS NULL",
                     {"id": session_id, "r": reason})


def revoke_user_sessions(conn: Connection, user_id: int, reason: str, except_session: Optional[int] = None) -> int:
    return q.execute(conn, """
        UPDATE user_session SET revoked_at = CURRENT_TIMESTAMP, revoked_reason = :r
         WHERE user_id = :u AND revoked_at IS NULL AND (CAST(:x AS bigint) IS NULL OR id <> :x)
    """, {"u": user_id, "r": reason, "x": except_session})


def register(data: Dict[str, Any], ip: Optional[str], s: Settings) -> Dict[str, Any]:
    def tx(conn: Connection):
        role = q.one(conn, "SELECT id, code FROM user_role WHERE code = 'user'")
        if role is None:
            raise ApiError(500, "role_missing", HTTP_TITLES[500], "В справочнике ролей нет роли user")
        if data.get("city_id") is not None and q.scalar(conn, "SELECT 1 FROM city WHERE id = :c AND is_active", {"c": data["city_id"]}) is None:
            raise unprocessable("Город не найден", "city_id")
        prefs = sysset.get("notification_defaults", conn)
        row = q.one(conn, """
            INSERT INTO user_account (role_id, city_id, login, email, password_hash, full_name, phone, birth_date, locale, notification_prefs)
            VALUES (:r, :city, :login, :email, :hash, :name, :phone, :birth, :loc, CAST(:prefs AS jsonb))
            RETURNING id, login, email, full_name, must_change_password, two_factor_enabled
        """, {"r": role["id"], "city": data.get("city_id"), "login": data["login"], "email": data["email"],
              "hash": security.hash_password(data["password"]), "name": data["full_name"], "phone": data.get("phone"),
              "birth": data.get("birth_date"), "loc": sysset.get("ui.default_locale", conn), "prefs": q.jb(prefs)})
        row["role"] = "user"
        return _success(conn, row, ip, data.get("device_info"), s)

    return run_tx(tx, ip=ip)
