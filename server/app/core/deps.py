"""Зависимости FastAPI: текущий пользователь, проверка ролей и прав, ограничение по адресу для /admin.

Запрос без токена к защищённому методу отклоняется до обращения к БД (4.8 ТЗ). Роль и права берутся из БД
при каждом запросе, поэтому смена роли, блокировка и завершение сеанса действуют сразу.
"""
import ipaddress
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import Depends, Request
from fastapi.security import HTTPBearer

from ..db import sql as q
from ..db.session import run_tx
from . import security
from .context import get_settings
from .errors import ApiError, HTTP_TITLES, forbidden, ua_error, unauthorized
from .netaddr import last_forwarded
from .permissions import ROLE_ADMIN, ROLE_MODERATOR, ROLE_ORGANIZER, ROLE_USER, is_allowed

sec_log = logging.getLogger("afisha.security")

# Методы, доступные при must_change_password (временный пароль после сброса)
PASSWORD_CHANGE_ALLOWED = {("POST", "/api/v1/auth/password"), ("GET", "/api/v1/me"), ("POST", "/api/v1/auth/logout")}
# Администратор без подключённой 2FA получает доступ только к её настройке
TWO_FACTOR_SETUP_ALLOWED = {("GET", "/api/v1/me"), ("POST", "/api/v1/me/2fa/setup"), ("POST", "/api/v1/me/2fa/enable"),
                            ("POST", "/api/v1/auth/logout"), ("POST", "/api/v1/auth/password")}

_SEEN_LOCK = threading.Lock()
_SEEN: Dict[int, float] = {}
SEEN_EVERY_SECONDS = 60.0


@dataclass
class CurrentUser:
    id: int
    login: str
    email: str
    full_name: str
    role: str
    role_id: int
    permissions: Dict[str, Any]
    city_id: Optional[int]
    must_change_password: bool
    two_factor_enabled: bool
    session_id: int
    ip: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    def can(self, resource: str, action: str, roles=()) -> bool:
        return is_allowed(self.role, self.permissions, resource, action, roles)


def valid_ip(value: Optional[str]) -> Optional[str]:
    """Адрес в виде, пригодном для столбца inet; иначе None."""
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def client_ip(request: Request) -> Optional[str]:
    settings = get_settings()
    if settings.trust_proxy:
        forwarded = last_forwarded(request.headers.get("x-forwarded-for"))
        if forwarded:
            return valid_ip(forwarded)
    return valid_ip(request.client.host if request.client else None)


def _bearer(request: Request) -> Optional[str]:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


_USER_SQL = """
    SELECT u.id, u.login, u.email, u.full_name, u.role_id, r.code AS role, r.permissions, u.city_id, u.is_active,
           u.deleted_at, u.must_change_password, u.two_factor_enabled,
           s.id AS session_id, s.revoked_at, s.expires_at
      FROM user_account u
      JOIN user_role r ON r.id = u.role_id
      JOIN user_session s ON s.id = :sid AND s.user_id = u.id
     WHERE u.id = :uid
"""


def load_user(token_payload: Dict[str, Any], request: Request) -> CurrentUser:
    sid = token_payload.get("sid")
    if not isinstance(sid, int):
        raise unauthorized("Недействительный токен")
    row = run_tx(lambda c: q.one(c, _USER_SQL, {"sid": sid, "uid": token_payload["uid"]}), readonly=True)
    if row is None or row["revoked_at"] is not None or row["expires_at"] <= datetime.now(timezone.utc):
        raise unauthorized("Сеанс завершён: войдите снова", code="session_ended")
    if not row["is_active"] or row["deleted_at"] is not None:
        raise ua_error("UA040", "Учётная запись заблокирована или удалена")
    user = CurrentUser(
        id=row["id"], login=row["login"], email=row["email"], full_name=row["full_name"], role=row["role"],
        role_id=row["role_id"], permissions=row["permissions"] or {}, city_id=row["city_id"],
        must_change_password=row["must_change_password"], two_factor_enabled=row["two_factor_enabled"],
        session_id=row["session_id"], ip=client_ip(request),
    )
    _touch_session(user.session_id)
    return user


def _touch_session(session_id: int) -> None:
    """Отметка «последняя активность» не чаще раза в минуту на сеанс, чтобы не писать в БД на каждый запрос."""
    now = time.monotonic()
    with _SEEN_LOCK:
        if now - _SEEN.get(session_id, -1e9) < SEEN_EVERY_SECONDS:
            return
        _SEEN[session_id] = now
        if len(_SEEN) > 20000:
            _SEEN.clear()
    try:
        run_tx(lambda c: q.execute(c, "UPDATE user_session SET last_seen_at = CURRENT_TIMESTAMP WHERE id = :s", {"s": session_id}))
    except Exception:  # noqa: BLE001 - отметка активности не должна ломать запрос
        pass


# Объявляет Bearer в OpenAPI/Swagger. Разбор и ошибки по-прежнему обрабатывает _bearer.
_swagger_bearer = HTTPBearer(auto_error=False)


def current_user(request: Request, _documented_bearer=Depends(_swagger_bearer)) -> CurrentUser:
    cached = getattr(request.state, "user", None)
    if cached is not None:
        return cached
    token = _bearer(request)
    if token is None:
        raise unauthorized()
    try:
        payload = security.decode_token(get_settings().jwt_secret, token, "access")
    except security.TokenError as exc:
        raise unauthorized(str(exc), code="token_expired" if exc.expired else "invalid_token")
    user = load_user(payload, request)
    if user.must_change_password and (request.method, request.url.path) not in PASSWORD_CHANGE_ALLOWED:
        raise ApiError(403, "password_change_required", HTTP_TITLES[403], "Необходимо сменить временный пароль")
    if user.role == ROLE_ADMIN and not user.two_factor_enabled and (request.method, request.url.path) not in TWO_FACTOR_SETUP_ALLOWED:
        raise ApiError(403, "two_factor_setup_required", HTTP_TITLES[403],
                       "Для администратора обязательна двухфакторная проверка: подключите её в профиле")
    request.state.user = user
    return user


def optional_user(request: Request) -> Optional[CurrentUser]:
    """Пользователь, если передан действительный токен; иначе None (публичные методы работают и для гостя)."""
    if _bearer(request) is None:
        return None
    try:
        return current_user(request)
    except ApiError:
        return None


def _deny(request: Request, user: CurrentUser, resource: Optional[str], action: Optional[str]) -> ApiError:
    from ..services import audit

    audit.write_separate(user.id, "access_denied", "api", None, "security", None,
                         {"method": request.method, "path": request.url.path, "resource": resource, "action": action},
                         user.ip)
    return forbidden("Недостаточно прав для этого действия")


_LEVEL_ROLES = {
    "U": (ROLE_USER, ROLE_ORGANIZER, ROLE_MODERATOR, ROLE_ADMIN),
    "O": (ROLE_ORGANIZER, ROLE_ADMIN),
    "M": (ROLE_MODERATOR, ROLE_ADMIN),
    "A": (ROLE_ADMIN,),
}


def has_access(user: CurrentUser, level: str, resource: Optional[str] = None, action: Optional[str] = None) -> bool:
    """Правило доступа без запроса и без записи об отказе: роль входит в перечень уровня либо JSON-права роли содержат пару
    «ресурс → действие». Его же применяет синхронизация, у которой нет HTTP-запроса (операция применяется от имени автора)."""
    if user.role in _LEVEL_ROLES[level]:
        return True
    return bool(level != "U" and resource and action and user.can(resource, action))


def check_access(request: Request, user: CurrentUser, level: str, resource: Optional[str] = None,
                 action: Optional[str] = None) -> CurrentUser:
    """Проверка доступа по коду приложения Г: U — вошедший, O — организатор, M — модератор, A — администратор.
    Право может быть выдано и в БД: JSON-права роли (user_role.permissions) содержат пару «ресурс → действие».
    Отдельная функция нужна методам, у которых уровень доступа зависит от параметра адреса (методы 80–83: категории и
    города правит только администратор, интересы и площадки — и организатор). Отказ записывается в журнал аудита."""
    if has_access(user, level, resource, action):
        return user
    raise _deny(request, user, resource, action)


def guard(level: str, resource: Optional[str] = None, action: Optional[str] = None):
    """Зависимость FastAPI для метода с постоянным уровнем доступа (см. check_access)."""
    def dependency(request: Request, user: CurrentUser = Depends(current_user)) -> CurrentUser:
        return check_access(request, user, level, resource, action)

    return dependency


def check_admin_network(request: Request) -> None:
    """Раздел /admin доступен только из разрешённых сетей AFISHA_ADMIN_ALLOWED_IPS (проверка на каждом запросе)."""
    settings = get_settings()
    if not settings.admin_allowed_ips:
        return
    ip = client_ip(request)
    try:
        address = ipaddress.ip_address(ip) if ip else None
    except ValueError:
        address = None
    if address is None or not any(address in net for net in settings.admin_networks):
        # в журнал приложения (не в аудит: пользователь на этом этапе ещё не определён) — чтобы администратор мог понять, почему 403
        sec_log.warning("Запрос %s %s с адреса %s отклонён: адрес вне списка AFISHA_ADMIN_ALLOWED_IPS",
                        request.method, request.url.path, ip or "неизвестен")
        raise ApiError(403, "ip_not_allowed", HTTP_TITLES[403], "Административный раздел недоступен с этого адреса")


def audit_context(user: Optional[CurrentUser]) -> Optional[int]:
    return user.id if user else None
