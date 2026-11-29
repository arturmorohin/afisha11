"""Права ролей: каталог «ресурс → действия» и проверка.

Права каждой роли хранятся в БД (user_role.permissions, JSON). Каталог ниже —
значения по умолчанию (приложение Д ТЗ): они записываются в БД при создании
справочника ролей и служат основой проверки прав на сервере.

Проверка права выполняется так: роль из токена входит в перечень ролей,
которым метод доступен по умолчанию, ИЛИ JSON-права роли в БД содержат
нужную пару «ресурс → действие» (администратор может расширить права роли
методом PUT /admin/roles/{code}/permissions).
"""
from typing import Dict, Iterable, List

ROLE_GUEST = "guest"
ROLE_USER = "user"
ROLE_ORGANIZER = "organizer"
ROLE_MODERATOR = "moderator"
ROLE_ADMIN = "admin"

ROLE_CODES = (ROLE_GUEST, ROLE_USER, ROLE_ORGANIZER, ROLE_MODERATOR, ROLE_ADMIN)

ROLE_TITLES = {
    ROLE_GUEST: "Гость",
    ROLE_USER: "Пользователь",
    ROLE_ORGANIZER: "Организатор",
    ROLE_MODERATOR: "Модератор",
    ROLE_ADMIN: "Администратор",
}

# Допустимые действия (для проверки JSON при изменении прав роли).
KNOWN_ACTIONS = {
    "read", "create", "update", "delete", "restore", "publish", "cancel", "purge",
    "pay", "scan", "moderate", "run", "push", "pull", "block", "reset_password",
    "invalidate", "clear", "refresh", "test", "resolve", "export", "level", "reset", "*",
}

_USER: Dict[str, List[str]] = {
    "event": ["read"],
    "venue": ["read"],
    "category": ["read"],
    "city": ["read"],
    "interest": ["read"],
    "review": ["read", "create", "update", "delete"],
    "profile": ["read", "update"],
    "session": ["read", "delete"],
    "favorite": ["read", "create", "delete"],
    "subscription": ["read", "create", "update", "delete"],
    "saved_filter": ["read", "create", "delete"],
    "notification": ["read", "update"],
    "recommendation": ["read", "update"],
    "order": ["create", "read", "pay", "cancel"],
    "ticket": ["read"],
    "sync": ["push", "pull"],
}

_ORGANIZER: Dict[str, List[str]] = dict(_USER)
_ORGANIZER.update({
    "event": ["read", "create", "update", "delete", "restore", "publish", "cancel"],
    "ticket_type": ["create", "update", "delete"],
    "ticket": ["read", "scan"],
    "sales": ["read"],
    "venue": ["read", "create", "update", "delete"],
    "interest": ["read", "create", "update", "delete"],
    "geocode": ["run"],
    "import": ["run"],
    "export": ["run"],
    "template": ["read", "create", "update", "delete"],
    "job": ["read", "cancel"],
})

_MODERATOR: Dict[str, List[str]] = dict(_USER)
_MODERATOR.update({"moderation": ["read", "moderate"]})

_ADMIN: Dict[str, List[str]] = {
    "all": ["*"],
    "event": ["read", "create", "update", "delete", "restore", "publish", "cancel", "purge"],
    "category": ["read", "create", "update", "delete"],
    "city": ["read", "create", "update", "delete"],
    "user": ["read", "update", "block", "delete", "restore", "reset_password"],
    "role": ["read", "update"],
    "api_source": ["read", "create", "update", "test"],
    "cache": ["read", "invalidate", "clear", "refresh"],
    "sync": ["read", "run", "resolve"],
    "audit": ["read", "export"],
    "log": ["read", "level"],
    "setting": ["read", "update", "reset"],
    "maintenance": ["run"],
    "dashboard": ["read"],
}

DEFAULT_PERMISSIONS: Dict[str, Dict[str, List[str]]] = {
    ROLE_GUEST: {
        "event": ["read"], "venue": ["read"], "category": ["read"],
        "city": ["read"], "interest": ["read"], "review": ["read"],
    },
    ROLE_USER: _USER,
    ROLE_ORGANIZER: _ORGANIZER,
    ROLE_MODERATOR: _MODERATOR,
    ROLE_ADMIN: _ADMIN,
}


def has_permission(perms: Dict, resource: str, action: str) -> bool:
    """Есть ли в JSON-правах пара «ресурс → действие» (или ключ all)."""
    if not isinstance(perms, dict):
        return False
    everything = perms.get("all")
    if isinstance(everything, list) and "*" in everything:
        return True
    actions = perms.get(resource)
    if isinstance(actions, list):
        return action in actions or "*" in actions
    return False


def is_allowed(role: str, perms: Dict, resource: str, action: str, roles: Iterable[str]) -> bool:
    """Роль входит в перечень по умолчанию либо право выдано в БД."""
    if role == ROLE_ADMIN:
        return True
    return role in set(roles) or has_permission(perms, resource, action)


def validate_permissions(perms) -> List[str]:
    """Проверка JSON прав роли при изменении; возвращает список ошибок."""
    errors: List[str] = []
    if not isinstance(perms, dict):
        return ["права должны быть объектом «ресурс → список действий»"]
    for resource, actions in perms.items():
        if not isinstance(resource, str) or not resource.replace("_", "").isalnum():
            errors.append("недопустимое имя ресурса: %r" % (resource,))
            continue
        if not isinstance(actions, list) or not all(isinstance(a, str) for a in actions):
            errors.append("для ресурса «%s» ожидается список действий" % resource)
            continue
        unknown = [a for a in actions if a not in KNOWN_ACTIONS]
        if unknown:
            errors.append("неизвестные действия для «%s»: %s" % (resource, ", ".join(unknown)))
    return errors


def effective_permissions(role: str, db_perms: Dict) -> Dict[str, List[str]]:
    """Права, действующие для роли: значения по умолчанию плюс выданные в БД (объединение)."""
    result: Dict[str, List[str]] = {k: list(v) for k, v in DEFAULT_PERMISSIONS.get(role, {}).items()}
    if isinstance(db_perms, dict):
        for resource, actions in db_perms.items():
            if isinstance(actions, list):
                merged = result.setdefault(resource, [])
                for action in actions:
                    if action not in merged:
                        merged.append(action)
    return result
