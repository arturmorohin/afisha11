"""Применение операций офлайн-очереди (ОФЛ-03…ОФЛ-06, БП-32): общий движок для приёма пачки, повтора и решения конфликта.

Операция очереди — это обычное действие пользователя (добавить в избранное, изменить мероприятие…), совершённое без связи
и отправленное позже. Поэтому у движка нет собственных правил предметной области: каждая операция вызывает ту же службу, что и
REST-метод, от имени автора и с теми же проверками прав и полей — офлайн-правка не может ничего, чего не может обычный запрос.
Своё у движка только решение «кто победил» (ОФЛ-06):

* личные данные (избранное, подписки, интересы, профиль, скрытие рекомендаций) — побеждает последнее изменение по времени
  клиента. Операция, которую опередила более новая уже применённая операция того же пользователя над теми же данными, ничего
  не меняет и считается применённой с пометкой; конфликтов у личных данных нет;
* общие данные (мероприятия, справочники, отзывы) — если после `client_updated_at` объект изменил кто-то другой, операция не
  применяется и получает статус conflict. Изменения самого автора (с другого устройства, предыдущие операции той же очереди)
  конфликтом не считаются: иначе вторая правка одного мероприятия всегда конфликтовала бы с первой, ведь первая применяется
  позже, чем была сделана. Кто и когда менял объект, берётся из журнала аудита: его пишут триггеры БД, поэтому он полон для
  любого пути изменения (REST, импорт, планировщик), а поле updated_at не говорит, кто менял.

Что происходит с ошибками. Операция выполняется во вложенной транзакции (savepoint): если она не удалась, откатывается только
она, а транзакция остаётся пригодной, чтобы записать в очередь причину. Ошибки данных и прав (4xx) превращаются в статус failed
с понятным текстом. Сбои инфраструктуры (503, взаимная блокировка, недоступная БД) наружу не прячутся: они пробрасываются, и клиент
повторяет отправку — это безопасно, ведь операция опознаётся по client_uuid.
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional, Set, Tuple, Type

from pydantic import BaseModel, ValidationError
from pydantic_core import to_jsonable_python
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from ..core.deps import CurrentUser, has_access
from ..core.errors import ApiError, forbidden, invalid_fields, not_found, sqlstate_of, translate_db_error, unprocessable, validation_errors
from ..db import sql as q
from ..db.session import RETRY_STATES
from ..schemas.auth import InterestItem, ProfilePatch
from ..schemas.organizer import EventIn, EventPatch
from ..schemas.reviews import ReviewIn
from ..schemas.sync import MAX_CLOCK_SKEW_SEC
from . import dictionaries, organizer, personal, profile, recommendations, reviews

log = logging.getLogger("afisha.sync")

ENTITY_RU = {"event": "мероприятие", "venue": "площадка", "interest": "интерес", "category": "категория", "city": "город",
             "favorite": "избранное", "subscription": "подписка", "recommendation": "рекомендация", "review": "отзыв",
             "profile": "профиль", "user_interest": "интересы пользователя"}
OPERATION_RU = {"insert": "создание", "update": "изменение", "delete": "удаление"}

SERVER_KEY = "_server"           # служебный ключ payload: состояние объекта на сервере в момент конфликта (риск Р-04 ТЗ)
SUPERSEDED = "Пропущено: на сервере уже применено более новое изменение этих данных"
SUBSCRIPTION_TARGETS = ("category_id", "interest_id", "venue_id", "organizer_id")
CHANGE_ACTIONS = ("insert", "update", "delete", "restore", "status_change")


class Conflict(Exception):
    """Объект на сервере изменён другим пользователем позже client_updated_at: операция не применяется."""

    def __init__(self, message: str, snapshot: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.snapshot = snapshot


@dataclass(frozen=True)
class Op:
    """Операция очереди в виде, нужном движку."""
    entity_type: str
    operation: str
    entity_id: Optional[int]
    payload: Dict[str, Any]
    client_updated_at: datetime
    user_id: int                         # автор операции
    operation_id: Optional[int] = None   # запись очереди (чтобы операция не сравнивалась сама с собой)


@dataclass
class Outcome:
    status: str                                     # applied | conflict | failed
    entity_id: Optional[int] = None
    message: Optional[str] = None                   # причина отказа или конфликта; для applied — пометка «ничего не изменилось»
    snapshot: Optional[Dict[str, Any]] = None       # состояние объекта на сервере (только у конфликта)


# ---------------------------------------------------------------- вспомогательное

def describe_error(exc: ApiError) -> str:
    """Текст ошибки для автора и администратора: «поле: сообщение; …» либо подробность, без внутренних деталей."""
    if exc.errors:
        parts = []
        for item in exc.errors[:5]:
            field, message = item.get("field"), item.get("message")
            parts.append("%s: %s" % (field, message) if field else str(message))
        return "; ".join(parts)[:1000]
    return (exc.detail or exc.title or exc.code)[:1000]


def clean(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Содержимое операции без служебного ключа сервера."""
    return {key: value for key, value in payload.items() if key != SERVER_KEY}


def _model(model: Type[BaseModel], payload: Dict[str, Any]) -> Any:
    """Те же правила полей, что у REST-метода: тело проверяется его моделью, ошибки — списком «поле: сообщение»."""
    try:
        return model.model_validate(clean(payload))
    except ValidationError as exc:
        raise invalid_fields(validation_errors(exc)) from None


def _number(payload: Dict[str, Any], field: str, label: str) -> int:
    value = payload.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise unprocessable("Укажите %s (целое число больше нуля)" % label, field)
    return value


def _target(op: Op) -> int:
    if op.entity_id is None:
        raise unprocessable("Для этой операции нужен entity_id — номер объекта на сервере", "entity_id")
    return op.entity_id


def _lock(conn: Connection, key: str) -> None:
    """Операции одного пользователя над одними данными выстраиваются в очередь: два устройства не обгоняют друг друга между
    проверкой «есть ли более новое изменение» и записью."""
    q.scalar(conn, "SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))", {"k": key})


def _stamp(moment: Optional[datetime]) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if moment is not None else "—"


def _no_version(_etag: str) -> None:
    """Версию (If-Match) офлайн-операция не передаёт: вместо неё работает сравнение по времени."""


# ---------------------------------------------------------------- состояние объекта на сервере

# сущность → (таблица, столбцы для показа, столбец с названием)
_SHAPES: Dict[str, Tuple[str, str, Optional[str]]] = {
    "event": ("event", "title, description, status::text AS status, category_id, venue_id, start_at, end_at, age_limit, deleted_at", "title"),
    "venue": ("venue", "name, address, city_id, capacity, phone, website_url, is_ready, deleted_at", "name"),
    "category": ("category", "name, slug, sort_order, description", "name"),
    "city": ("city", "name, slug, timezone, is_active", "name"),
    "interest": ("interest", "name, slug, category_id", "name"),
    "review": ("review", "event_id, rating, content, status::text AS status, deleted_at", None),
}

_LAST_CHANGE = """
    SELECT a.created_at, u.login
      FROM audit_log a LEFT JOIN user_account u ON u.id = a.user_id
     WHERE a.entity_type = :t AND a.entity_id = :id AND a.action = ANY(CAST(:actions AS text[]))
     ORDER BY a.created_at DESC, a.id DESC LIMIT 1
"""


def describe(conn: Connection, entity_type: str, entity_id: Optional[int], with_author: bool = False) -> Optional[Dict[str, Any]]:
    """Текущее состояние общего объекта на сервере: есть ли он, когда менялся, как называется, основные поля.
    with_author добавляет логин того, кто менял последним, — это для администратора; автору операции он не показывается."""
    shape = _SHAPES.get(entity_type)
    if shape is None or entity_id is None:
        return None
    table, columns, name_column = shape
    row = q.one(conn, "SELECT %s FROM %s WHERE id = :id" % (columns, table), {"id": entity_id})
    last = q.one(conn, _LAST_CHANGE, {"t": table, "id": entity_id, "actions": list(CHANGE_ACTIONS)})
    values = dict(row) if row is not None else {}
    deleted = values.get("deleted_at") is not None
    if values.get("deleted_at") is None:
        values.pop("deleted_at", None)
    if row is None:
        summary = None
    elif name_column:
        summary = values.get(name_column)
    else:
        summary = "Отзыв: оценка %s из 5" % values.get("rating")
    result: Dict[str, Any] = {"exists": row is not None and not deleted, "changed_at": last["created_at"] if last else None,
                              "summary": summary, "values": to_jsonable_python(values)}
    if with_author:
        result["changed_by"] = last["login"] if last else None
    return result


def foreign_change(conn: Connection, author_id: int, entity_type: str, entity_id: int, since: datetime) -> Optional[datetime]:
    """Время последнего изменения объекта кем-то другим после момента `since`; None, если такого изменения не было."""
    row = q.one(conn, """
        SELECT max(a.created_at) AS changed_at FROM audit_log a
         WHERE a.entity_type = :t AND a.entity_id = :id AND a.created_at > :since
           AND a.user_id IS DISTINCT FROM :u AND a.action = ANY(CAST(:actions AS text[]))
    """, {"t": _SHAPES[entity_type][0], "id": entity_id, "since": since, "u": author_id, "actions": list(CHANGE_ACTIONS)})
    return row["changed_at"] if row else None


def _check_conflict(conn: Connection, actor: CurrentUser, op: Op, entity_type: str, entity_id: int, force: bool) -> None:
    """Общие данные: объект изменён другим пользователем позже правки клиента — конфликт (ОФЛ-06). При принудительном
    применении (администратор выбрал «применить мою версию») проверка не нужна: решение уже принято."""
    if force:
        return
    changed = foreign_change(conn, actor.id, entity_type, entity_id, op.client_updated_at)
    if changed is not None:
        raise Conflict("Объект на сервере изменён позже (%s), чем правка на компьютере (%s): решение принимает администратор"
                       % (_stamp(changed), _stamp(op.client_updated_at)), describe(conn, entity_type, entity_id))


# ---------------------------------------------------------------- личные данные: побеждает последнее изменение

_LWW_KEYS = {"favorite": "payload->>'event_id'", "recommendation": "payload->>'event_id'", "user_interest": "payload->>'interest_id'",
             "subscription": "entity_id::text"}


def _superseded(conn: Connection, op: Op, key: str) -> bool:
    """Есть ли уже применённая операция того же пользователя над теми же данными с более поздним временем клиента.
    При равном времени побеждает пришедшая позже. Сравниваются только операции очереди: изменения, сделанные обычными
    запросами, времени клиента не несут (ограничение, оно описано в README)."""
    _lock(conn, "sync:%d:%s:%s" % (op.user_id, op.entity_type, key))
    found = q.scalar(conn, "SELECT 1 FROM sync_operation WHERE user_id = :u AND entity_type = :t AND status = 'applied' AND id <> :id "
                           "AND client_updated_at > :ts AND %s = :k LIMIT 1" % _LWW_KEYS[op.entity_type],
                     {"u": op.user_id, "t": op.entity_type, "id": op.operation_id or 0, "ts": op.client_updated_at, "k": key})
    return found is not None


def _superseded_fields(conn: Connection, op: Op, fields: Set[str]) -> Set[str]:
    """Профиль: сравнение идёт по каждому полю отдельно, чтобы более старая правка телефона не пропадала из-за более новой
    правки имени, сделанной на другом устройстве."""
    _lock(conn, "sync:%d:profile" % op.user_id)
    rows = q.rows(conn, """
        SELECT f.field FROM unnest(CAST(:fields AS text[])) AS f(field)
         WHERE EXISTS (SELECT 1 FROM sync_operation s
                        WHERE s.user_id = :u AND s.entity_type = 'profile' AND s.status = 'applied' AND s.id <> :id
                          AND s.client_updated_at > :ts AND jsonb_exists(s.payload, f.field))
    """, {"fields": sorted(fields), "u": op.user_id, "id": op.operation_id or 0, "ts": op.client_updated_at})
    return {r["field"] for r in rows}


def _skipped(entity_id: Optional[int] = None) -> Outcome:
    return Outcome("applied", entity_id, SUPERSEDED)


# ---------------------------------------------------------------- избранное, рекомендации

def _favorite_insert(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    event_id = _number(op.payload, "event_id", "номер мероприятия")
    if _superseded(conn, op, str(event_id)):
        return _skipped()
    existed = q.scalar(conn, "SELECT id FROM favorite WHERE user_id = :u AND event_id = :e", {"u": actor.id, "e": event_id})
    personal.add_favorite(conn, actor.id, event_id)
    favorite_id = q.scalar(conn, "SELECT id FROM favorite WHERE user_id = :u AND event_id = :e", {"u": actor.id, "e": event_id})
    return Outcome("applied", favorite_id, "Мероприятие уже было в избранном" if existed else None)


def _favorite_delete(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    event_id = _number(op.payload, "event_id", "номер мероприятия")
    if _superseded(conn, op, str(event_id)):
        return _skipped()
    favorite_id = q.scalar(conn, "SELECT id FROM favorite WHERE user_id = :u AND event_id = :e", {"u": actor.id, "e": event_id})
    personal.remove_favorite(conn, actor.id, event_id)
    return Outcome("applied", favorite_id, None if favorite_id else "Мероприятия не было в избранном")


def _recommendation_hide(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    event_id = _number(op.payload, "event_id", "номер мероприятия")
    if _superseded(conn, op, str(event_id)):
        return _skipped()
    personal.dismiss_recommendation(conn, actor.id, event_id)
    return Outcome("applied")


# ---------------------------------------------------------------- подписки

def _subscription_insert(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    payload = clean(op.payload)
    given = [k for k in SUBSCRIPTION_TARGETS if payload.get(k) is not None]
    if len(given) != 1:
        raise unprocessable("Укажите ровно одну цель подписки: category_id, interest_id, venue_id или organizer_id", "payload")
    field = given[0]
    value = _number(payload, field, "номер цели подписки")
    notify = payload.get("notify_in_app", True)
    if not isinstance(notify, bool):
        raise unprocessable("Значение notify_in_app: true или false", "notify_in_app")
    _lock(conn, "sync:sub:%d:%s:%d" % (actor.id, field, value))
    existing = q.scalar(conn, "SELECT id FROM subscription WHERE user_id = :u AND %s = :v" % field, {"u": actor.id, "v": value})
    if existing is not None:
        return Outcome("applied", existing, "Подписка уже существует")
    created = personal.create_subscription(conn, actor.id, {field: value, "notify_in_app": notify})
    return Outcome("applied", created["id"])


def _subscription_update(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    subscription_id = _target(op)
    payload = clean(op.payload)
    data = {}
    for field in ("is_active", "notify_in_app"):
        if field in payload:
            if not isinstance(payload[field], bool):
                raise unprocessable("Значение %s: true или false" % field, field)
            data[field] = payload[field]
    if not data:
        raise unprocessable("Передайте is_active или notify_in_app", "payload")
    if _superseded(conn, op, str(subscription_id)):
        return _skipped(subscription_id)
    personal.update_subscription(conn, actor.id, subscription_id, data)
    return Outcome("applied", subscription_id)


def _subscription_delete(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    subscription_id = _target(op)
    if _superseded(conn, op, str(subscription_id)):
        return _skipped(subscription_id)
    removed = personal.delete_subscription(conn, actor.id, subscription_id)
    return Outcome("applied", subscription_id, None if removed else "Подписки уже нет")


# ---------------------------------------------------------------- интересы и профиль

def _interest_set(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    item = _model(InterestItem, op.payload)
    if _superseded(conn, op, str(item.interest_id)):
        return _skipped()
    if q.scalar(conn, "SELECT 1 FROM interest WHERE id = :i", {"i": item.interest_id}) is None:
        raise unprocessable("Интерес не найден", "interest_id")
    q.execute(conn, """
        INSERT INTO user_interest (user_id, interest_id, weight) VALUES (:u, :i, :w)
        ON CONFLICT (user_id, interest_id) DO UPDATE SET weight = EXCLUDED.weight
    """, {"u": actor.id, "i": item.interest_id, "w": item.weight})
    recommendations.invalidate(conn, actor.id)
    row_id = q.scalar(conn, "SELECT id FROM user_interest WHERE user_id = :u AND interest_id = :i", {"u": actor.id, "i": item.interest_id})
    return Outcome("applied", row_id)


def _interest_unset(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    interest_id = _number(op.payload, "interest_id", "номер интереса")
    if _superseded(conn, op, str(interest_id)):
        return _skipped()
    row_id = q.scalar(conn, "SELECT id FROM user_interest WHERE user_id = :u AND interest_id = :i", {"u": actor.id, "i": interest_id})
    if row_id is None:
        return Outcome("applied", None, "Этого интереса у пользователя уже нет")
    q.execute(conn, "DELETE FROM user_interest WHERE id = :id", {"id": row_id})
    recommendations.invalidate(conn, actor.id)
    return Outcome("applied", row_id)


def _profile_update(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    body = _model(ProfilePatch, op.payload)
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise unprocessable("Передайте хотя бы одно поле профиля", "payload")
    older = _superseded_fields(conn, op, set(data))
    data = {key: value for key, value in data.items() if key not in older}
    if not data:
        return _skipped(actor.id)
    profile.patch(conn, actor.id, data)
    note = "Часть полей пропущена, на сервере есть более новое изменение: %s" % ", ".join(sorted(older)) if older else None
    return Outcome("applied", actor.id, note)


# ---------------------------------------------------------------- отзывы

def _own_review(conn: Connection, actor: CurrentUser, review_id: int) -> Dict[str, Any]:
    row = q.one(conn, "SELECT id, event_id, rating, content FROM review WHERE id = :id AND user_id = :u AND deleted_at IS NULL FOR UPDATE",
                {"id": review_id, "u": actor.id})
    if row is None:
        raise not_found("Отзыв")
    return row


def _review_insert(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    event_id = _number(op.payload, "event_id", "номер мероприятия")
    body = _model(ReviewIn, {k: v for k, v in op.payload.items() if k in ("rating", "content")})
    existing = q.scalar(conn, "SELECT id FROM review WHERE user_id = :u AND event_id = :e AND deleted_at IS NULL", {"u": actor.id, "e": event_id})
    if existing is not None:
        _check_conflict(conn, actor, op, "review", existing, force)
    review, created = reviews.upsert_my_review(conn, actor.id, event_id, body.rating, body.content)
    return Outcome("applied", review["id"], None if created else "Отзыв на это мероприятие уже был: он обновлён")


def _review_update(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    review_id = _target(op)
    payload = clean(op.payload)
    if not ({"rating", "content"} & set(payload)):
        raise unprocessable("Передайте rating или content", "payload")
    current = _own_review(conn, actor, review_id)
    _check_conflict(conn, actor, op, "review", review_id, force)
    merged = {"rating": payload.get("rating", current["rating"]), "content": payload.get("content", current["content"])}
    body = _model(ReviewIn, merged)
    reviews.upsert_my_review(conn, actor.id, current["event_id"], body.rating, body.content)
    return Outcome("applied", review_id)


def _review_delete(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    review_id = _target(op)
    current = _own_review(conn, actor, review_id)
    _check_conflict(conn, actor, op, "review", review_id, force)
    reviews.delete_my_review(conn, actor.id, current["event_id"])
    return Outcome("applied", review_id)


# ---------------------------------------------------------------- мероприятия

def _need(actor: CurrentUser, level: str, resource: str, action: str) -> None:
    if not has_access(actor, level, resource, action):
        raise forbidden("Недостаточно прав для этого действия")


def _event_insert(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    _need(actor, "O", "event", "create")
    body = _model(EventIn, op.payload)
    return Outcome("applied", organizer.create_event(conn, actor, body))


def _event_update(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    _need(actor, "O", "event", "update")
    event_id = _target(op)
    body = _model(EventPatch, op.payload)
    organizer.load_event(conn, actor, event_id, lock=True)      # чужое мероприятие неотличимо от несуществующего (404)
    _check_conflict(conn, actor, op, "event", event_id, force)  # конфликт проверяется только после проверки владельца
    organizer.update_event(conn, actor, event_id, body, _no_version)
    return Outcome("applied", event_id)


def _event_delete(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    _need(actor, "O", "event", "delete")
    event_id = _target(op)
    organizer.load_event(conn, actor, event_id, lock=True)
    _check_conflict(conn, actor, op, "event", event_id, force)
    organizer.delete_event(conn, actor, event_id)
    return Outcome("applied", event_id)


# ---------------------------------------------------------------- справочники

_SPEC_NAMES = {"category": "categories", "interest": "interests", "venue": "venues", "city": "cities"}


def _dictionary_access(actor: CurrentUser, op: Op, action: str) -> dictionaries.Spec:
    spec = dictionaries.spec_of(_SPEC_NAMES[op.entity_type])
    if not dictionaries.allowed(spec, actor, action):
        raise forbidden("Недостаточно прав для этого действия")
    return spec


def _dictionary_insert(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    spec = _dictionary_access(actor, op, "create")
    created = dictionaries.create_item(conn, spec, actor, clean(op.payload))
    return Outcome("applied", created["id"])


def _dictionary_update(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    spec = _dictionary_access(actor, op, "update")
    item_id = _target(op)
    if dictionaries.current_row(conn, spec, item_id) is None:
        raise not_found(spec.singular)
    _check_conflict(conn, actor, op, op.entity_type, item_id, force)
    dictionaries.update_item(conn, spec, actor, item_id, clean(op.payload), _no_version)
    return Outcome("applied", item_id)


def _dictionary_delete(conn: Connection, actor: CurrentUser, op: Op, force: bool) -> Outcome:
    spec = _dictionary_access(actor, op, "delete")
    item_id = _target(op)
    if dictionaries.current_row(conn, spec, item_id) is None:
        raise not_found(spec.singular)
    _check_conflict(conn, actor, op, op.entity_type, item_id, force)
    dictionaries.delete_item(conn, spec, actor, item_id, _no_version)
    return Outcome("applied", item_id)


Handler = Callable[[Connection, CurrentUser, Op, bool], Outcome]

HANDLERS: Dict[Tuple[str, str], Handler] = {
    ("favorite", "insert"): _favorite_insert, ("favorite", "delete"): _favorite_delete,
    ("recommendation", "delete"): _recommendation_hide,
    ("subscription", "insert"): _subscription_insert, ("subscription", "update"): _subscription_update,
    ("subscription", "delete"): _subscription_delete,
    ("user_interest", "insert"): _interest_set, ("user_interest", "update"): _interest_set, ("user_interest", "delete"): _interest_unset,
    ("profile", "update"): _profile_update,
    ("review", "insert"): _review_insert, ("review", "update"): _review_update, ("review", "delete"): _review_delete,
    ("event", "insert"): _event_insert, ("event", "update"): _event_update, ("event", "delete"): _event_delete,
}
for _entity in _SPEC_NAMES:
    HANDLERS[(_entity, "insert")] = _dictionary_insert
    HANDLERS[(_entity, "update")] = _dictionary_update
    HANDLERS[(_entity, "delete")] = _dictionary_delete


def supported(entity_type: str, operation: str) -> bool:
    return (entity_type, operation) in HANDLERS


# ---------------------------------------------------------------- точка входа

def _clock_problem(conn: Connection, op: Op) -> Optional[str]:
    """Часы клиента не должны опережать сервер больше чем на MAX_CLOCK_SKEW_SEC: иначе «последнее изменение» из будущего
    выигрывало бы у всех остальных и блокировало бы правки с исправных часов."""
    now = q.scalar(conn, "SELECT CURRENT_TIMESTAMP")
    if op.client_updated_at > now + timedelta(seconds=MAX_CLOCK_SKEW_SEC):
        return ("Время операции (%s) опережает время сервера (%s) больше чем на %d минут: проверьте дату и время на компьютере"
                % (_stamp(op.client_updated_at), _stamp(now), MAX_CLOCK_SKEW_SEC // 60))
    return None


def apply(conn: Connection, actor: CurrentUser, op: Op, *, force: bool = False) -> Outcome:
    """Применяет одну операцию от имени автора. force=True — администратор выбрал «применить мою версию»: проверка конфликта и
    часов пропускается, а права и поля проверяются как обычно (если у автора больше нет права, операция не применится)."""
    handler = HANDLERS.get((op.entity_type, op.operation))
    if handler is None:
        return Outcome("failed", op.entity_id, "Операция «%s» для «%s» не поддерживается" % (OPERATION_RU.get(op.operation, op.operation),
                                                                                              ENTITY_RU.get(op.entity_type, op.entity_type)))
    if not force:
        problem = _clock_problem(conn, op)
        if problem:
            return Outcome("failed", op.entity_id, problem)
    try:
        with conn.begin_nested():
            return handler(conn, actor, op, force)
    except Conflict as exc:
        return Outcome("conflict", op.entity_id, str(exc), exc.snapshot)
    except ApiError as exc:
        if exc.status == 503:
            raise
        return Outcome("failed", op.entity_id, describe_error(exc))
    except DBAPIError as exc:
        state = sqlstate_of(exc)
        if state in RETRY_STATES:
            raise
        error = translate_db_error(exc)
        if error.status == 503:
            raise
        if error.status == 500:
            log.exception("Операция %s %s не применена: неожиданная ошибка БД (%s)", op.entity_type, op.operation, state)
            return Outcome("failed", op.entity_id, "Операция не применена: ошибка данных (код %s)" % (state or "—"))
        return Outcome("failed", op.entity_id, describe_error(error))
    except Exception:  # noqa: BLE001 - ошибка в одной операции не должна ронять остальные (ТЗ, транзакции приёма очереди)
        log.exception("Операция %s %s не применена: непредвиденная ошибка", op.entity_type, op.operation)
        return Outcome("failed", op.entity_id, "Операция не применена из-за внутренней ошибки сервера; подробности в журнале")
