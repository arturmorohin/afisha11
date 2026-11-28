"""Профиль, сеансы, интересы и двухфакторная проверка (приложение Г.2, методы 13–22)."""
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Response

from ..core import security
from ..core.context import get_settings
from ..core.deps import CurrentUser, guard
from ..core.errors import ApiError, HTTP_TITLES, not_found, unprocessable
from ..core.permissions import effective_permissions
from ..db import sql as q
from ..db.session import run_tx
from ..schemas.auth import (CodeIn, DEFAULT_HOTKEYS, InterestOut, InterestsIn, ProfileOut, ProfilePatch, SessionOut,
                            TwoFactorDisableIn, TwoFactorSetupOut)
from ..schemas.common import Page, errs
from ..services import audit, profile, recommendations
from ..services import auth as auth_svc

router = APIRouter(prefix="/me", tags=["Профиль"])

_PROFILE_SQL = """
    SELECT u.id, u.login, u.email, u.full_name, u.phone, u.birth_date, u.city_id, c.name AS city_name, u.locale,
           r.code AS role_code, r.name AS role_name, r.permissions, u.two_factor_enabled, u.must_change_password,
           u.notification_prefs, u.created_at, u.last_login_at
      FROM user_account u
      JOIN user_role r ON r.id = u.role_id
      LEFT JOIN city c ON c.id = u.city_id
     WHERE u.id = :id
"""


def build_profile(conn, user_id: int) -> Dict[str, Any]:
    row = q.one(conn, _PROFILE_SQL, {"id": user_id})
    if row is None:
        raise not_found("Пользователь")
    prefs = dict(row.pop("notification_prefs") or {})
    ui = dict(prefs.pop("ui", None) or {})
    hotkeys = dict(DEFAULT_HOTKEYS)
    hotkeys.update(ui.get("hotkeys") or {})
    row["ui"] = {"theme": ui.get("theme", "system"), "hotkeys": hotkeys}
    row["notification_prefs"] = prefs
    row["role"] = {"code": row.pop("role_code"), "name": row.pop("role_name")}
    row["permissions"] = effective_permissions(row["role"]["code"], row.pop("permissions"))
    return row


@router.get("", response_model=ProfileOut, summary="Профиль, роль, права, настройки интерфейса", responses=errs(401))
def get_me(user: CurrentUser = Depends(guard("U"))):
    return run_tx(lambda c: build_profile(c, user.id), readonly=True)


@router.patch("", response_model=ProfileOut, summary="Изменение профиля", responses=errs(401, 409, 422))
def patch_me(body: ProfilePatch, user: CurrentUser = Depends(guard("U"))):
    """Меняются только переданные поля. Типы уведомлений (`notification_prefs`) и настройки интерфейса (`ui`:
    тема и сочетания клавиш) объединяются с сохранёнными."""
    data = body.model_dump(exclude_unset=True)

    def tx(conn):
        profile.patch(conn, user.id, data)
        return build_profile(conn, user.id)

    return run_tx(tx, user_id=user.id, ip=user.ip)


# ---------------------------------------------------------------- сеансы

@router.get("/sessions", response_model=List[SessionOut], summary="Активные сеансы", responses=errs(401))
def list_sessions(user: CurrentUser = Depends(guard("U"))):
    def tx(conn):
        items = q.rows(conn, """
            SELECT id, device_info, host(ip_address) AS ip_address, created_at, last_seen_at, expires_at
              FROM user_session
             WHERE user_id = :u AND revoked_at IS NULL AND expires_at > CURRENT_TIMESTAMP
             ORDER BY last_seen_at DESC
        """, {"u": user.id})
        for item in items:
            item["current"] = item["id"] == user.session_id
        return items

    return run_tx(tx, readonly=True)


@router.delete("/sessions/{session_id}", status_code=204, summary="Завершить выбранный сеанс", responses=errs(401, 404))
def revoke_session(session_id: int, user: CurrentUser = Depends(guard("U"))):
    def tx(conn):
        done = q.execute(conn, """
            UPDATE user_session SET revoked_at = CURRENT_TIMESTAMP, revoked_reason = 'revoked_by_user'
             WHERE id = :id AND user_id = :u AND revoked_at IS NULL AND expires_at > CURRENT_TIMESTAMP
        """, {"id": session_id, "u": user.id})
        if done:
            audit.write(conn, user.id, "logout", "user_session", session_id, "info", None, {"by": "user"}, user.ip)
        return done

    if not run_tx(tx, user_id=user.id, ip=user.ip):
        raise not_found("Сеанс")
    return Response(status_code=204)


@router.post("/sessions/revoke-others", summary="Завершить все сеансы, кроме текущего", responses=errs(401))
def revoke_other_sessions(user: CurrentUser = Depends(guard("U"))) -> Dict[str, int]:
    def tx(conn):
        n = auth_svc.revoke_user_sessions(conn, user.id, "revoked_by_user", except_session=user.session_id)
        if n:
            audit.write(conn, user.id, "logout", "user_session", None, "info", None, {"revoked": n}, user.ip)
        return n

    return {"revoked": run_tx(tx, user_id=user.id, ip=user.ip)}


# ---------------------------------------------------------------- интересы

@router.get("/interests", response_model=List[InterestOut], summary="Интересы пользователя с весами", responses=errs(401))
def get_interests(user: CurrentUser = Depends(guard("U"))):
    return run_tx(lambda c: q.rows(c, """
        SELECT ui.interest_id, i.name, i.slug, i.category_id, cat.name AS category_name, ui.weight
          FROM user_interest ui
          JOIN interest i ON i.id = ui.interest_id
          JOIN category cat ON cat.id = i.category_id
         WHERE ui.user_id = :u
         ORDER BY cat.sort_order, i.name
    """, {"u": user.id}), readonly=True)


@router.put("/interests", response_model=List[InterestOut], summary="Заменить набор интересов", responses=errs(401, 422))
def put_interests(body: InterestsIn, user: CurrentUser = Depends(guard("U"))):
    """Заменяет весь набор интересов и сбрасывает кеш рекомендаций (они пересчитаются при следующем запросе)."""
    ids = [i.interest_id for i in body.items]

    def tx(conn):
        if ids:
            found = {r["id"] for r in q.rows(conn, "SELECT id FROM interest WHERE id = ANY(:ids)", {"ids": ids})}
            missing = [i for i in ids if i not in found]
            if missing:
                raise unprocessable("Неизвестные интересы: %s" % ", ".join(map(str, missing)), "items")
        q.execute(conn, "DELETE FROM user_interest WHERE user_id = :u AND NOT (interest_id = ANY(:ids))", {"u": user.id, "ids": ids})
        for item in body.items:
            q.execute(conn, """
                INSERT INTO user_interest (user_id, interest_id, weight) VALUES (:u, :i, :w)
                ON CONFLICT (user_id, interest_id) DO UPDATE SET weight = EXCLUDED.weight
            """, {"u": user.id, "i": item.interest_id, "w": item.weight})
        recommendations.invalidate(conn, user.id)
        return q.rows(conn, """
            SELECT ui.interest_id, i.name, i.slug, i.category_id, cat.name AS category_name, ui.weight
              FROM user_interest ui JOIN interest i ON i.id = ui.interest_id JOIN category cat ON cat.id = i.category_id
             WHERE ui.user_id = :u ORDER BY cat.sort_order, i.name
        """, {"u": user.id})

    return run_tx(tx, user_id=user.id, ip=user.ip)


# ---------------------------------------------------------------- 2FA

@router.post("/2fa/setup", response_model=TwoFactorSetupOut, summary="Начать подключение 2FA", responses=errs(401, 409))
def two_factor_setup(user: CurrentUser = Depends(guard("U"))):
    """Создаёт новый секрет TOTP (хранится зашифрованным) и возвращает его вместе с адресом otpauth://.
    Двухфакторная проверка включается после подтверждения кодом (`/me/2fa/enable`)."""
    settings = get_settings()
    secret = security.new_totp_secret()

    def tx(conn):
        row = q.one(conn, "SELECT two_factor_enabled, email FROM user_account WHERE id = :id FOR UPDATE", {"id": user.id})
        if row["two_factor_enabled"]:
            raise ApiError(409, "two_factor_already_enabled", HTTP_TITLES[409], "Двухфакторная проверка уже подключена")
        q.execute(conn, "UPDATE user_account SET two_factor_secret_enc = pgp_sym_encrypt(:s, :k) WHERE id = :id",
                  {"s": secret, "k": settings.secret_key, "id": user.id})
        return row["email"]

    account = run_tx(tx, user_id=user.id, ip=user.ip)
    return {"secret": secret, "otpauth_uri": security.otpauth_uri(secret, account)}


@router.post("/2fa/enable", status_code=204, summary="Подтвердить подключение 2FA кодом", responses=errs(401, 409, 422))
def two_factor_enable(body: CodeIn, user: CurrentUser = Depends(guard("U"))):
    settings = get_settings()

    def tx(conn):
        row = q.one(conn, """
            SELECT two_factor_enabled, pgp_sym_decrypt(two_factor_secret_enc, :k) AS secret
              FROM user_account WHERE id = :id FOR UPDATE
        """, {"id": user.id, "k": settings.secret_key})
        if row["two_factor_enabled"]:
            return "already"
        if not row["secret"]:
            return "no_setup"
        if not security.verify_totp(row["secret"], body.code, user_id=user.id):
            return "bad_code"
        q.execute(conn, "UPDATE user_account SET two_factor_enabled = true WHERE id = :id", {"id": user.id})
        audit.write(conn, user.id, "update", "user_account", user.id, "security", None, {"two_factor": "enabled"}, user.ip)
        return "ok"

    status = run_tx(tx, user_id=user.id, ip=user.ip)
    if status == "already":
        raise ApiError(409, "two_factor_already_enabled", HTTP_TITLES[409], "Двухфакторная проверка уже подключена")
    if status == "no_setup":
        raise ApiError(409, "two_factor_not_started", HTTP_TITLES[409], "Сначала получите секрет: POST /me/2fa/setup")
    if status == "bad_code":
        raise unprocessable("Неверный код: проверьте время на устройстве", "code")
    return Response(status_code=204)


@router.post("/2fa/disable", status_code=204, summary="Отключить 2FA", responses=errs(401, 403, 409, 422))
def two_factor_disable(body: TwoFactorDisableIn, user: CurrentUser = Depends(guard("U"))):
    """Нужны пароль и действующий код. Для роли admin отключение запрещено."""
    if user.role == "admin":
        raise ApiError(403, "two_factor_required_for_admin", HTTP_TITLES[403], "Для администратора двухфакторная проверка обязательна")
    settings = get_settings()

    def tx(conn):
        row = q.one(conn, """
            SELECT password_hash, two_factor_enabled, pgp_sym_decrypt(two_factor_secret_enc, :k) AS secret
              FROM user_account WHERE id = :id FOR UPDATE
        """, {"id": user.id, "k": settings.secret_key})
        if not row["two_factor_enabled"]:
            return "not_enabled"
        if not security.verify_password(row["password_hash"], body.password):
            return "bad_password"
        if not security.verify_totp(row["secret"], body.code, user_id=user.id):
            return "bad_code"
        q.execute(conn, "UPDATE user_account SET two_factor_enabled = false, two_factor_secret_enc = NULL WHERE id = :id", {"id": user.id})
        audit.write(conn, user.id, "update", "user_account", user.id, "security", None, {"two_factor": "disabled"}, user.ip)
        return "ok"

    status = run_tx(tx, user_id=user.id, ip=user.ip)
    if status == "not_enabled":
        raise ApiError(409, "two_factor_not_enabled", HTTP_TITLES[409], "Двухфакторная проверка не подключена")
    if status == "bad_password":
        raise unprocessable("Неверный пароль", "password")
    if status == "bad_code":
        raise unprocessable("Неверный код", "code")
    security.forget_totp_counter(user.id)
    return Response(status_code=204)


__all__ = ["router", "Page"]
