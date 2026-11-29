"""Пользователи и роли (методы 99–110; экраны F34 «Пользователи» и F35 «Карточка пользователя»; требования АДМ-02, РОЛ-06).

Что здесь решено и почему.

* Журнал аудита. Изменения таблиц `user_account` и `user_role` пишет триггер БД (fn_audit_row): автор берётся из параметра сеанса
  `afisha.user_id`, который `run_tx(user_id=…)` выставляет перед запросом, секреты (хэш пароля) в журнал не попадают, а блокировка,
  смена роли и смена пароля получают важность «security». Поэтому служба только выполняет UPDATE, а отдельную запись пишет там,
  где триггера нет: завершение сеансов (`user_session`).
* Самозащита администратора (РОЛ-06). Себя нельзя заблокировать, удалить, лишить роли и сбросить себе пароль (пароль меняется
  в профиле). Это ответ 403 с кодом `self_protection`, а не 409: администратор вправе управлять пользователями, но не вправе
  выполнять эти действия над собой. Так в системе всегда остаётся хотя бы один действующий администратор — тот, кто выполняет операцию.
  Права роли «Администратор» не меняются вообще (403 `admin_role_protected`).
* Повторное действие ничего не ломает. Заблокировать уже заблокированного, удалить уже удалённого, восстановить не удалённого —
  успех без изменений (так ведут себя идемпотентные методы HTTP, и двойной щелчок в клиенте не покажет ошибку). Конфликт (409)
  возникает, когда действие невозможно из-за состояния: нельзя менять, блокировать или сбрасывать пароль у удалённой записи.
* Блокировка в БД: `is_active = FALSE` и завершение всех сеансов; сеансы закрываются сразу, потому что каждый запрос сверяет
  токен с таблицей `user_session`. Роль и права берутся из БД на каждом запросе, поэтому смена роли действует немедленно.
* Порядок проверок при записи: самозащита → блокировка строки → состояние записи → версия If-Match → связи → запись.
"""
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.engine import Connection

from ..core.errors import conflict, forbidden, invalid_fields, not_found, unprocessable
from ..core.etag import etag_of_json
from ..core.pagination import PageParams, order_by, page_of
from ..core.permissions import ROLE_ADMIN, effective_permissions, validate_permissions
from ..db import sql as q
from . import audit
from . import auth as auth_svc
from .organizer import Problems

STATUS_SQL = "CASE WHEN u.deleted_at IS NOT NULL THEN 'deleted' WHEN NOT u.is_active THEN 'blocked' ELSE 'active' END"

SORTS = {"id": "u.id", "login": "lower(u.login)", "email": "lower(u.email)", "full_name": "lower(u.full_name)", "role": "r.code",
         "status": STATUS_SQL, "created_at": "u.created_at", "last_login_at": "u.last_login_at"}

# Версия карточки (ETag) строится из полей, которые показывает и меняет администратор. Время последнего входа и счётчик неудачных
# попыток в неё не входят: иначе вход самого пользователя делал бы устаревшей открытую у администратора форму правки.
ETAG_FIELDS = ("id", "login", "email", "full_name", "phone", "city_id", "birth_date", "locale", "role_id", "is_active", "deleted_at",
               "must_change_password", "two_factor_enabled", "password_changed_at")

HISTORY_ACTIONS = ("insert", "update", "delete", "restore", "status_change")
RECENT_LIMIT = 20
SESSIONS_LIMIT = 50

MSG_DELETED = "Учётная запись удалена: сначала восстановите её"

_LIST_SELECT = """
    SELECT u.id, u.login, u.email, u.full_name, u.phone, r.code AS role_code, r.name AS role_name, u.city_id, c.name AS city_name,
           %s AS status, u.is_active, u.two_factor_enabled, u.must_change_password, u.last_login_at, u.created_at, u.deleted_at
      FROM user_account u JOIN user_role r ON r.id = u.role_id LEFT JOIN city c ON c.id = u.city_id
""" % STATUS_SQL

_CARD_SELECT = """
    SELECT u.id, u.login, u.email, u.full_name, u.phone, u.birth_date, u.locale, r.code AS role_code, r.name AS role_name, u.role_id,
           u.city_id, c.name AS city_name, %s AS status, u.is_active, u.two_factor_enabled, u.must_change_password, u.failed_login_count,
           u.locked_until, u.last_login_at, u.password_changed_at, u.created_at, u.updated_at, u.deleted_at
      FROM user_account u JOIN user_role r ON r.id = u.role_id LEFT JOIN city c ON c.id = u.city_id
""" % STATUS_SQL

_AUDIT_COLUMNS = ("a.id, a.action, a.entity_type, a.entity_id, a.severity, a.created_at, host(a.ip_address) AS ip_address, "
                  "a.user_id, au.login AS user_login")


# ---------------------------------------------------------------- представление

def _nest_role(row: Dict[str, Any]) -> Dict[str, Any]:
    item = dict(row)
    item["role"] = {"code": item.pop("role_code"), "name": item.pop("role_name")}
    return item


def etag_of(row: Dict[str, Any]) -> str:
    return etag_of_json({f: row.get(f) for f in ETAG_FIELDS})


def _history(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    for row in rows:
        row["old_values"] = audit.scrub(row["old_values"]) if row.get("old_values") is not None else None
        row["new_values"] = audit.scrub(row["new_values"]) if row.get("new_values") is not None else None
    return rows


def card(conn: Connection, user_id: int) -> Dict[str, Any]:
    """Карточка: сведения, действующие сеансы, последние действия пользователя и последние изменения его учётной записи."""
    row = q.one(conn, _CARD_SELECT + " WHERE u.id = :id", {"id": user_id})
    if row is None:
        raise not_found("Пользователь")
    item = _nest_role(row)
    item["etag"] = etag_of(row)
    item["sessions"] = q.rows(conn, """
        SELECT id, device_info, host(ip_address) AS ip_address, created_at, last_seen_at, expires_at
          FROM user_session
         WHERE user_id = :u AND revoked_at IS NULL AND expires_at > CURRENT_TIMESTAMP
         ORDER BY last_seen_at DESC LIMIT %d""" % SESSIONS_LIMIT, {"u": user_id})
    # что делал сам пользователь (вход, заказы, отзывы…); значения изменений здесь не нужны — это обзор, а не разбор
    item["recent_actions"] = [dict(r, old_values=None, new_values=None) for r in q.rows(conn, """
        SELECT %s FROM audit_log a LEFT JOIN user_account au ON au.id = a.user_id
         WHERE a.user_id = :u ORDER BY a.id DESC LIMIT %d""" % (_AUDIT_COLUMNS, RECENT_LIMIT), {"u": user_id})]
    # кто и что менял в самой учётной записи (вход и выход сюда не входят — они есть в «последних действиях»)
    item["account_history"] = _history(q.rows(conn, """
        SELECT %s, a.old_values, a.new_values FROM audit_log a LEFT JOIN user_account au ON au.id = a.user_id
         WHERE a.entity_type = 'user_account' AND a.entity_id = :u AND a.action = ANY(:acts)
         ORDER BY a.id DESC LIMIT %d""" % (_AUDIT_COLUMNS, RECENT_LIMIT), {"u": user_id, "acts": list(HISTORY_ACTIONS)}))
    return item


# ---------------------------------------------------------------- список (метод 99)

def list_users(conn: Connection, params: PageParams, q_text: Optional[str], roles: List[str], statuses: List[str]) -> Dict[str, Any]:
    w = q.Where()
    if q_text and q_text.strip():
        text = q_text.strip()
        like = w.param(q.ilike_pattern(text))
        cond = " OR ".join("%s ILIKE %s" % (col, like) for col in ("u.login", "u.email", "u.full_name", "u.phone"))
        if text.isdigit() and len(text) <= 15:
            cond += " OR u.id = %s" % w.param(int(text))
        w.add(cond)
    if roles:
        w.add("r.code = ANY(%s)" % w.param(roles))
    if statuses:
        w.add("%s = ANY(%s)" % (STATUS_SQL, w.param(statuses)))
    order = order_by(params, SORTS, "u.created_at DESC, u.id DESC", "u.id")
    total = q.scalar(conn, "SELECT count(*) FROM user_account u JOIN user_role r ON r.id = u.role_id" + w.sql(), w.params)
    rows = q.rows(conn, "%s%s ORDER BY %s LIMIT %d OFFSET %d" % (_LIST_SELECT, w.sql(), order, params.page_size, params.offset), w.params)
    return page_of([_nest_role(r) for r in rows], total, params)


# ---------------------------------------------------------------- общие проверки

def _not_self(actor: Any, user_id: int, message: str) -> None:
    """РОЛ-06: действия, которые администратор не вправе выполнять над собственной учётной записью."""
    if actor.id == user_id:
        raise forbidden(message, "self_protection")


def _lock(conn: Connection, user_id: int) -> Dict[str, Any]:
    row = q.one(conn, """
        SELECT u.id, u.is_active, u.deleted_at, u.role_id, r.code AS role
          FROM user_account u JOIN user_role r ON r.id = u.role_id WHERE u.id = :id FOR UPDATE OF u""", {"id": user_id})
    if row is None:
        raise not_found("Пользователь")
    return row


def _alive(row: Dict[str, Any]) -> None:
    if row["deleted_at"] is not None:
        raise conflict(MSG_DELETED, "account_deleted")


# ---------------------------------------------------------------- изменение данных (метод 101)

def patch(conn: Connection, actor: Any, user_id: int, data: Dict[str, Any], check_etag: Callable[[str], None]) -> Dict[str, Any]:
    row = _lock(conn, user_id)
    _alive(row)
    current = q.one(conn, _CARD_SELECT + " WHERE u.id = :id", {"id": user_id})
    check_etag(etag_of(current))
    errors = Problems()
    if data.get("city_id") is not None and q.scalar(conn, "SELECT 1 FROM city WHERE id = :c AND is_active", {"c": data["city_id"]}) is None:
        errors.add("city_id", "Город не найден")
    errors.raise_if_any()
    if data:
        q.update(conn, "user_account", "id", user_id, data, ("full_name", "email", "phone", "city_id"), returning="id")
    return card(conn, user_id)


# ---------------------------------------------------------------- блокировка (методы 102, 103)

def block(conn: Connection, actor: Any, user_id: int) -> Dict[str, Any]:
    """is_active = FALSE и завершение всех сеансов: вход и действующие токены перестают работать сразу."""
    _not_self(actor, user_id, "Нельзя заблокировать собственную учётную запись")
    row = _lock(conn, user_id)
    _alive(row)
    if row["is_active"]:
        q.execute(conn, "UPDATE user_account SET is_active = FALSE WHERE id = :id", {"id": user_id})
        auth_svc.revoke_user_sessions(conn, user_id, "blocked_by_admin")
    return card(conn, user_id)


def unblock(conn: Connection, actor: Any, user_id: int) -> Dict[str, Any]:
    """Снимает блокировку и заодно временную блокировку входа после неудачных попыток: иначе разблокированный не смог бы войти."""
    row = _lock(conn, user_id)
    _alive(row)
    if not row["is_active"]:
        q.execute(conn, "UPDATE user_account SET is_active = TRUE, failed_login_count = 0, locked_until = NULL WHERE id = :id", {"id": user_id})
    return card(conn, user_id)


# ---------------------------------------------------------------- роль (метод 104)

def set_role(conn: Connection, actor: Any, user_id: int, role_code: str) -> Dict[str, Any]:
    _not_self(actor, user_id, "Нельзя изменить собственную роль")
    row = _lock(conn, user_id)
    _alive(row)
    role = q.one(conn, "SELECT id, is_assignable FROM user_role WHERE code = :c", {"c": role_code})
    if role is None:
        raise unprocessable("Роль не найдена", "role")
    if not role["is_assignable"]:
        raise unprocessable("Эту роль назначить нельзя", "role")
    if role["id"] != row["role_id"]:
        q.execute(conn, "UPDATE user_account SET role_id = :r WHERE id = :id", {"r": role["id"], "id": user_id})
    return card(conn, user_id)


# ---------------------------------------------------------------- пароль (метод 105)

def reset_password(conn: Connection, actor: Any, user_id: int, password_hash: str) -> int:
    """Записывает хэш временного пароля, требует смену при входе и завершает сеансы. Сам пароль формирует вызывающий код
    (хэширование Argon2id занимает десятки миллисекунд — его не стоит выполнять, удерживая блокировку строки).
    Возвращает число завершённых сеансов."""
    _not_self(actor, user_id, "Свой пароль меняется в профиле")
    row = _lock(conn, user_id)
    _alive(row)
    q.execute(conn, """
        UPDATE user_account SET password_hash = :h, must_change_password = TRUE, password_changed_at = CURRENT_TIMESTAMP,
               failed_login_count = 0, locked_until = NULL WHERE id = :id""", {"h": password_hash, "id": user_id})
    return auth_svc.revoke_user_sessions(conn, user_id, "password_reset")


# ---------------------------------------------------------------- сеансы (метод 106)

def terminate_sessions(conn: Connection, actor: Any, user_id: int) -> Dict[str, Any]:
    """Завершает все действующие сеансы. Свои сеансы администратор завершает, кроме текущего, чтобы не выйти самому."""
    if q.scalar(conn, "SELECT 1 FROM user_account WHERE id = :id", {"id": user_id}) is None:
        raise not_found("Пользователь")
    keep = actor.session_id if actor.id == user_id else None
    revoked = auth_svc.revoke_user_sessions(conn, user_id, "terminated_by_admin", keep)
    if revoked:
        audit.write(conn, actor.id, "logout", "user_session", None, "security", None,
                    {"user_id": user_id, "revoked": revoked, "by": "admin"}, actor.ip)
    return {"revoked": revoked, "kept_current": keep is not None}


# ---------------------------------------------------------------- удаление и восстановление (методы 107, 108)

def delete(conn: Connection, actor: Any, user_id: int) -> None:
    """Мягкое удаление: deleted_at и завершение сеансов. Логин и e-mail остаются занятыми (уникальные индексы без условия),
    поэтому восстановление всегда возможно и не упирается в чужую регистрацию с тем же адресом."""
    _not_self(actor, user_id, "Нельзя удалить собственную учётную запись")
    row = _lock(conn, user_id)
    if row["deleted_at"] is None:
        q.execute(conn, "UPDATE user_account SET deleted_at = CURRENT_TIMESTAMP WHERE id = :id", {"id": user_id})
        auth_svc.revoke_user_sessions(conn, user_id, "account_deleted")


def restore(conn: Connection, actor: Any, user_id: int) -> Dict[str, Any]:
    """Возвращает удалённую запись в то состояние, в каком она была удалена: заблокированный остаётся заблокированным."""
    row = _lock(conn, user_id)
    if row["deleted_at"] is not None:
        q.execute(conn, "UPDATE user_account SET deleted_at = NULL WHERE id = :id", {"id": user_id})
    return card(conn, user_id)


# ---------------------------------------------------------------- роли (методы 109, 110)

_ROLE_SELECT = """
    SELECT r.id, r.code, r.name, r.description, r.permissions, r.is_assignable, r.created_at,
           (SELECT count(*) FROM user_account u WHERE u.role_id = r.id AND u.deleted_at IS NULL) AS users_count
      FROM user_role r
"""


def _role_item(row: Dict[str, Any]) -> Dict[str, Any]:
    item = dict(row)
    item["permissions"] = row["permissions"] or {}
    item["effective_permissions"] = effective_permissions(row["code"], row["permissions"])
    return item


def list_roles(conn: Connection) -> List[Dict[str, Any]]:
    return [_role_item(r) for r in q.rows(conn, _ROLE_SELECT + " ORDER BY r.id")]


def set_permissions(conn: Connection, actor: Any, code: str, permissions: Dict[str, Any]) -> Dict[str, Any]:
    """PUT заменяет права роли целиком. Права по умолчанию (приложение Д) остаются в силе всегда; записанное в БД расширяет их."""
    if code == ROLE_ADMIN:
        raise forbidden("Права роли «Администратор» изменить нельзя", "admin_role_protected")
    role = q.one(conn, "SELECT id FROM user_role WHERE code = :c FOR UPDATE", {"c": code})
    if role is None:
        raise not_found("Роль")
    problems = validate_permissions(permissions)
    if "all" in permissions:
        # ключ all означает «любое действие над любым ресурсом»: он принадлежит роли admin, а остальным права выдаются по ресурсам
        problems.append("ключ «all» зарезервирован для роли «Администратор»: перечислите ресурсы и действия")
    if problems:
        raise invalid_fields([{"field": "permissions", "message": text} for text in problems])
    q.execute(conn, "UPDATE user_role SET permissions = CAST(:p AS jsonb) WHERE id = :id", {"p": q.jb(permissions), "id": role["id"]})
    return _role_item(q.one(conn, _ROLE_SELECT + " WHERE r.id = :id", {"id": role["id"]}))

