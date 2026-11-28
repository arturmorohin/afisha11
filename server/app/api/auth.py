"""Аутентификация (приложение Г.2, методы 7–12)."""
from typing import Union

from fastapi import APIRouter, Depends, Request, Response

from ..core import security
from ..core.context import get_settings
from ..core.deps import CurrentUser, client_ip, guard
from ..core.errors import ApiError, unauthorized, unprocessable
from ..db import sql as q
from ..db.session import run_tx
from ..schemas.auth import (ChallengeOut, LoginIn, PasswordChangeIn, RefreshIn, RegisterIn, TokenOut,
                            TwoFactorVerifyIn)
from ..schemas.common import errs
from ..services import audit
from ..services import auth as svc

router = APIRouter(prefix="/auth", tags=["Аутентификация"])


def _device(request: Request, explicit):
    return explicit or request.headers.get("user-agent")


@router.post("/register", status_code=201, response_model=TokenOut, summary="Регистрация",
             responses=errs(409, 422))
def register(body: RegisterIn, request: Request):
    """Создаёт пользователя с ролью `user` и сразу открывает сеанс. Логин и e-mail уникальны без учёта регистра."""
    data = body.model_dump()
    data["device_info"] = _device(request, body.device_info)
    return svc.register(data, client_ip(request), get_settings())


@router.post("/login", response_model=Union[TokenOut, ChallengeOut], summary="Вход по логину или e-mail",
             responses={**errs(401, 403), 423: {"description": "Вход заблокирован после неудачных попыток; в ответе retry_after_seconds"}})
def login(body: LoginIn, request: Request):
    """Если у пользователя включена 2FA, возвращает `challenge_token` — его нужно подтвердить кодом (`/auth/2fa/verify`)."""
    return svc.login(body.login, body.password, client_ip(request), _device(request, body.device_info), get_settings())


@router.post("/2fa/verify", response_model=TokenOut, summary="Подтверждение входа кодом TOTP",
             responses={**errs(401, 403), 423: {"description": "Вход заблокирован"}})
def verify_two_factor(body: TwoFactorVerifyIn, request: Request):
    return svc.verify_two_factor(body.challenge_token, body.code, client_ip(request), _device(request, body.device_info),
                                 get_settings())


@router.post("/refresh", response_model=TokenOut, summary="Обновление пары токенов",
             responses=errs(401, 403))
def refresh(body: RefreshIn, request: Request):
    """Токен доступа здесь не нужен (он мог истечь): сеанс определяется по refresh-токену. Каждый refresh-токен
    одноразовый; повторное предъявление уже использованного токена завершает сеанс."""
    return svc.refresh(body.refresh_token, client_ip(request), get_settings())


@router.post("/logout", status_code=204, summary="Завершение текущего сеанса", responses=errs(401))
def logout(request: Request, user: CurrentUser = Depends(guard("U"))):
    def tx(conn):
        svc.revoke_session(conn, user.session_id, "logout")
        audit.write(conn, user.id, "logout", "user_session", user.session_id, "info", None, None, user.ip)

    run_tx(tx, user_id=user.id, ip=user.ip)
    return Response(status_code=204)


@router.post("/password", status_code=204, summary="Смена пароля", responses=errs(401, 422))
def change_password(body: PasswordChangeIn, request: Request, user: CurrentUser = Depends(guard("U"))):
    """Проверяет текущий пароль, записывает новый (Argon2id) и завершает остальные сеансы."""
    def tx(conn):
        row = q.one(conn, "SELECT password_hash FROM user_account WHERE id = :id FOR UPDATE", {"id": user.id})
        if row is None or not security.verify_password(row["password_hash"], body.current_password):
            return "bad_current"
        if security.verify_password(row["password_hash"], body.new_password):
            return "same"
        q.execute(conn, """
            UPDATE user_account SET password_hash = :h, must_change_password = false, password_changed_at = CURRENT_TIMESTAMP
             WHERE id = :id
        """, {"h": security.hash_password(body.new_password), "id": user.id})
        svc.revoke_user_sessions(conn, user.id, "password_changed", except_session=user.session_id)
        return "ok"

    status = run_tx(tx, user_id=user.id, ip=user.ip)
    if status == "bad_current":
        raise ApiError(422, "wrong_password", "Ошибка в данных", "Текущий пароль указан неверно",
                       errors=[{"field": "current_password", "message": "Неверный пароль"}])
    if status == "same":
        raise unprocessable("Новый пароль должен отличаться от текущего", "new_password")
    return Response(status_code=204)


__all__ = ["router", "unauthorized"]
