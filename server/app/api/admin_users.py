"""Администрирование: пользователи и роли (приложение Г.10, методы 99–110; экраны F34, F35).

Доступ. Весь раздел `/admin` — только для роли «Администратор» (уровень «A», приложение Д). Перед проверкой токена на каждом запросе
проверяется адрес клиента: если задан список AFISHA_ADMIN_ALLOWED_IPS, запросы с других адресов получают 403 `ip_not_allowed`
(АДМ-01). Двухфакторную проверку администратора требует сама зависимость текущего пользователя: без подключённой 2FA доступны
только методы её настройки.

Опасные действия (блокировка, смена роли, сброс пароля, удаление, завершение сеансов) пишутся в журнал аудита; подтверждение
выполняет клиент диалогом, сервер защищает от ошибок правилами РОЛ-06 (себя нельзя) и идемпотентностью повторов.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from ..core import security
from ..core.deps import CurrentUser, check_admin_network, guard
from ..core.etag import check_if_match
from ..core.pagination import PageParams, page_params, parse_choices, respond
from ..core.permissions import ROLE_CODES
from ..db.session import run_tx
from ..schemas.admin_users import (STATUSES, AdminRoleOut, AdminUserCard, AdminUserRow, PermissionsIn, RoleChange, SessionsClosed,
                                   TempPasswordOut, UserPatch)
from ..schemas.common import Page, errs
from ..services import admin_users

router = APIRouter(prefix="/admin", tags=["Администрирование: пользователи и роли"], dependencies=[Depends(check_admin_network)])

_IF_MATCH_DOC = ("Версия карточки из заголовка ETag. Если передать и она устарела (запись успели изменить), ответ 412 "
                 "и изменение не применяется")


def _card(response: Response, item: dict) -> dict:
    """ETag карточки — версия данных для If-Match. Условный GET (If-None-Match) не поддерживается намеренно: в карточку входят
    сеансы и журнал, которые меняются независимо от этой версии, и ответ 304 показал бы устаревшие списки."""
    response.headers["ETag"] = item["etag"]
    return item


# ---------------------------------------------------------------- 99. Список пользователей

@router.get("/users", response_model=Page[AdminUserRow], summary="Пользователи: поиск, роль, статус, страницы",
            responses=errs(401, 403, 422))
def list_users(
    q: Optional[str] = Query(None, max_length=100, description="Поиск по логину, e-mail, имени, телефону или номеру учётной записи"),
    role: Optional[str] = Query(None, description="Роль или несколько через запятую: user, organizer, moderator, admin"),
    status: Optional[str] = Query(None, description="active, blocked или deleted (можно несколько через запятую); по умолчанию — все"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("A")),
):
    """Статус вычисляется: `deleted` (мягко удалён), иначе `blocked` (`is_active = false`), иначе `active`. Сортировка: `created_at`
    (по умолчанию, новые первыми), `login`, `email`, `full_name`, `role`, `status`, `last_login_at`, `id`."""
    roles = parse_choices(role, ROLE_CODES, "role")
    statuses = parse_choices(status, STATUSES, "status")
    return respond(run_tx(lambda c: admin_users.list_users(c, params, q, roles, statuses), readonly=True), params)


# ---------------------------------------------------------------- 100. Карточка

@router.get("/users/{user_id}", response_model=AdminUserCard, summary="Карточка: сведения, сеансы, последние действия",
            responses=errs(401, 403, 404))
def get_user(user_id: int, response: Response, user: CurrentUser = Depends(guard("A"))):
    return _card(response, run_tx(lambda c: admin_users.card(c, user_id), readonly=True))


# ---------------------------------------------------------------- 101. Изменение данных

@router.patch("/users/{user_id}", response_model=AdminUserCard, summary="Изменить данные пользователя: ФИО, e-mail, телефон, город",
              responses=errs(401, 403, 404, 409, 412, 422))
def patch_user(user_id: int, body: UserPatch, request: Request, response: Response,
               if_match: Optional[str] = Header(None, alias="If-Match", description=_IF_MATCH_DOC),
               user: CurrentUser = Depends(guard("A"))):
    """Меняются только переданные поля; `phone` и `city_id` со значением `null` очищаются. Роль, статус и пароль этим методом
    не меняются (лишнее поле отклоняется). Занятый e-mail — 409, удалённая запись — 409 `account_deleted`."""
    data = body.model_dump(exclude_unset=True)
    item = run_tx(lambda c: admin_users.patch(c, user, user_id, data, lambda etag: check_if_match(request, etag)),
                  user_id=user.id, ip=user.ip)
    return _card(response, item)


# ---------------------------------------------------------------- 102. Блокировка

@router.post("/users/{user_id}/block", response_model=AdminUserCard, summary="Заблокировать: is_active = false, сеансы завершаются",
             responses=errs(401, 403, 404, 409))
def block_user(user_id: int, response: Response, user: CurrentUser = Depends(guard("A"))):
    """Себя заблокировать нельзя (403 `self_protection`). Заблокированный не входит в систему, его действующие токены перестают
    работать сразу. Повторная блокировка не меняет ничего и отвечает 200."""
    return _card(response, run_tx(lambda c: admin_users.block(c, user, user_id), user_id=user.id, ip=user.ip))


# ---------------------------------------------------------------- 103. Разблокировка

@router.post("/users/{user_id}/unblock", response_model=AdminUserCard, summary="Разблокировать", responses=errs(401, 403, 404, 409))
def unblock_user(user_id: int, response: Response, user: CurrentUser = Depends(guard("A"))):
    """Снимает блокировку и временную блокировку входа после неудачных попыток."""
    return _card(response, run_tx(lambda c: admin_users.unblock(c, user, user_id), user_id=user.id, ip=user.ip))


# ---------------------------------------------------------------- 104. Роль

@router.put("/users/{user_id}/role", response_model=AdminUserCard, summary="Сменить роль (себе нельзя)",
            responses=errs(401, 403, 404, 409, 422))
def change_role(user_id: int, body: RoleChange, response: Response, user: CurrentUser = Depends(guard("A"))):
    """Роль действует со следующего запроса пользователя. Роль `guest` назначить нельзя (это режим без входа). Если пользователь
    становится администратором без двухфакторной проверки, ему доступна только её настройка."""
    return _card(response, run_tx(lambda c: admin_users.set_role(c, user, user_id, body.role), user_id=user.id, ip=user.ip))


# ---------------------------------------------------------------- 105. Сброс пароля

@router.post("/users/{user_id}/reset-password", response_model=TempPasswordOut,
             summary="Временный пароль (показывается один раз), при входе требуется смена", responses=errs(401, 403, 404, 409))
def reset_password(user_id: int, response: Response, user: CurrentUser = Depends(guard("A"))):
    """Сервер создаёт случайный временный пароль, сохраняет только его хэш (Argon2id), завершает сеансы пользователя и требует
    смену пароля при входе. Сам пароль есть только в этом ответе — повторно получить его нельзя, в журнал он не попадает.
    Свой пароль администратор меняет в профиле (403 `self_protection`)."""
    temporary = security.temp_password()
    hashed = security.hash_password(temporary)
    closed = run_tx(lambda c: admin_users.reset_password(c, user, user_id, hashed), user_id=user.id, ip=user.ip)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {"temporary_password": temporary, "must_change_password": True, "sessions_closed": closed}


# ---------------------------------------------------------------- 106. Завершение сеансов

@router.post("/users/{user_id}/terminate-sessions", response_model=SessionsClosed, summary="Завершить все сеансы пользователя",
             responses=errs(401, 403, 404))
def terminate_sessions(user_id: int, user: CurrentUser = Depends(guard("A"))):
    """Работает и для заблокированных и удалённых записей. Свои сеансы администратор завершает, кроме текущего."""
    return run_tx(lambda c: admin_users.terminate_sessions(c, user, user_id), user_id=user.id, ip=user.ip)


# ---------------------------------------------------------------- 107. Удаление

@router.delete("/users/{user_id}", status_code=204, summary="Удалить учётную запись (мягкое удаление; себя нельзя)",
               responses=errs(401, 403, 404))
def delete_user(user_id: int, user: CurrentUser = Depends(guard("A"))):
    """Запись остаётся в базе с отметкой `deleted_at`, сеансы завершаются, вход невозможен. Логин и e-mail остаются занятыми.
    Повторное удаление не меняет ничего и отвечает 204."""
    run_tx(lambda c: admin_users.delete(c, user, user_id), user_id=user.id, ip=user.ip)
    return Response(status_code=204)


# ---------------------------------------------------------------- 108. Восстановление

@router.post("/users/{user_id}/restore", response_model=AdminUserCard, summary="Восстановить удалённую учётную запись",
             responses=errs(401, 403, 404))
def restore_user(user_id: int, response: Response, user: CurrentUser = Depends(guard("A"))):
    """Возвращает запись в то состояние, в каком она была удалена (заблокированная остаётся заблокированной)."""
    return _card(response, run_tx(lambda c: admin_users.restore(c, user, user_id), user_id=user.id, ip=user.ip))


# ---------------------------------------------------------------- 109. Роли

@router.get("/roles", response_model=list[AdminRoleOut], summary="Роли и их права (JSON-разрешения)", responses=errs(401, 403))
def list_roles(user: CurrentUser = Depends(guard("A"))):
    """Для каждой роли — права, записанные в БД (`permissions`), и действующие (`effective_permissions`: значения по умолчанию
    из приложения Д плюс выданные в БД), число пользователей и признак, можно ли назначить роль."""
    return run_tx(lambda c: admin_users.list_roles(c), readonly=True)


# ---------------------------------------------------------------- 110. Права роли

@router.put("/roles/{code}/permissions", response_model=AdminRoleOut, summary="Изменить права роли (роль admin изменить нельзя)",
            responses=errs(401, 403, 404, 422))
def put_permissions(code: str, body: PermissionsIn, user: CurrentUser = Depends(guard("A"))):
    """Заменяет JSON-права роли целиком: `{"permissions": {"ресурс": ["действие", …]}}`. Права по умолчанию остаются в силе, записанное
    в БД расширяет их. Права роли «Администратор» не меняются (РОЛ-06), ключ `all` другим ролям не выдаётся."""
    return run_tx(lambda c: admin_users.set_permissions(c, user, code, body.permissions), user_id=user.id, ip=user.ip)
