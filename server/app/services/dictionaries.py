"""Справочники (приложение Г, методы 80–83; экран F30): категории, интересы, площадки и города.

Четыре справочника устроены одинаково: список с числом ссылок, добавление, изменение, удаление. Различаются поля, права
(категории и города правит только администратор — приложение Д), способ подсчёта ссылок и вид удаления. Эти различия описаны
в одном месте — таблице `SPECS` ниже, а общая логика (запросы, блокировки, проверки, ответы) написана один раз.

Ссылки и удаление. Запись, на которую что-то ссылается, не удаляется (в схеме БД стоит ON DELETE RESTRICT): ответ 409 со
словарём `references` — что именно и сколько раз на неё ссылается, чтобы пользователь знал, что нужно сначала убрать.
Служба считает ссылки заранее ради понятного сообщения; окончательным судьёй остаётся БД: если ссылка появилась между
подсчётом и удалением, внешний ключ откажет, и эта ошибка превращается в тот же ответ 409. Площадки удаляются «мягко»
(метка deleted_at): на них ссылаются мероприятия, в том числе завершённые, и история не должна теряться.

Блокировки. Изменение и удаление берут строку справочника FOR UPDATE; создание мероприятия и типа билета берёт строку
площадки FOR SHARE (organizer.venue_of(share=True)). Поэтому площадку нельзя удалить или уменьшить ей вместимость в тот
момент, когда на неё как раз оформляется мероприятие: операции выстраиваются в очередь, и каждая видит результат другой.

Журнал аудита ведут триггеры БД (fn_audit_row), служба лишь передаёт номер пользователя в run_tx.
"""
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple, Type

from pydantic import BaseModel, ValidationError
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from ..core.errors import ApiError, HTTP_TITLES, conflict, invalid_fields, not_found, sqlstate_of, validation_errors
from ..core.etag import etag_of_json
from ..core.pagination import PageParams, order_by, page_of
from ..core.permissions import ROLE_ADMIN, ROLE_ORGANIZER
from ..db import sql as q
from ..schemas.dictionaries import (CATALOG_NAMES, CategoryIn, CategoryPatch, CityIn, CityPatch, InterestIn, InterestPatch,
                                    SORT_ORDER_MAX, VenueIn, VenuePatch)
from .organizer import Problems

DUPLICATE_NAME = "Такое название уже есть"
DUPLICATE_VENUE = "Площадка с таким названием и адресом в этом городе уже есть"
PAIR_MESSAGE = "Укажите широту и долготу вместе"

KIND_LABELS = {"events": "мероприятий", "interests": "интересов", "subscriptions": "подписок", "users": "пользователей",
               "venues": "площадок", "deleted_venues": "удалённых площадок"}


@dataclass(frozen=True)
class Spec:
    """Описание справочника: где хранится, кто правит, что считать ссылками, как искать и сортировать."""
    name: str                      # имя в адресе: categories, interests, venues, cities
    table: str
    alias: str
    source: str                    # FROM … (с соединениями)
    select: str                    # столбцы записи
    resource: str                  # ключ права в JSON роли
    singular: str                  # для сообщений: «Категория не найдена»
    admin_only: bool               # изменять может только администратор
    refs: Dict[str, str]           # вид ссылок → подзапрос со счётчиком
    search: Tuple[str, ...]        # выражения для поиска по подстроке
    sorts: Dict[str, str]
    default_order: str
    writable: Tuple[str, ...]      # столбцы, которые разрешено писать
    etag_fields: Tuple[str, ...]   # из чего строится версия записи
    create_model: Type[BaseModel]
    patch_model: Type[BaseModel]
    base_where: Optional[str] = None
    soft_delete: bool = False


SPECS: Dict[str, Spec] = {
    "categories": Spec(
        name="categories", table="category", alias="c", source="category c",
        select="c.id, c.name, c.slug, c.external_slug, c.description, c.sort_order",
        resource="category", singular="Категория", admin_only=True,
        refs={"events": "(SELECT count(*) FROM event x WHERE x.category_id = c.id)",
              "interests": "(SELECT count(*) FROM interest x WHERE x.category_id = c.id)",
              "subscriptions": "(SELECT count(*) FROM subscription x WHERE x.category_id = c.id)"},
        search=("c.name", "c.slug"),
        sorts={"sort_order": "c.sort_order", "name": "lower(c.name)", "slug": "c.slug", "id": "c.id"},
        default_order="c.sort_order, lower(c.name), c.id",
        writable=("name", "slug", "external_slug", "description", "sort_order"),
        etag_fields=("id", "name", "slug", "external_slug", "description", "sort_order"),
        create_model=CategoryIn, patch_model=CategoryPatch),
    "interests": Spec(
        name="interests", table="interest", alias="i", source="interest i JOIN category g ON g.id = i.category_id",
        select="i.id, i.category_id, g.name AS category_name, i.name, i.slug",
        resource="interest", singular="Интерес", admin_only=False,
        refs={"events": "(SELECT count(*) FROM event_interest x WHERE x.interest_id = i.id)",
              "users": "(SELECT count(*) FROM user_interest x WHERE x.interest_id = i.id)",
              "subscriptions": "(SELECT count(*) FROM subscription x WHERE x.interest_id = i.id)"},
        search=("i.name", "i.slug", "g.name"),
        sorts={"name": "lower(i.name)", "category": "lower(g.name)", "slug": "i.slug", "id": "i.id"},
        default_order="lower(g.name), lower(i.name), i.id",
        writable=("category_id", "name", "slug"),
        etag_fields=("id", "category_id", "name", "slug"),
        create_model=InterestIn, patch_model=InterestPatch),
    "venues": Spec(
        name="venues", table="venue", alias="v", source="venue v JOIN city c ON c.id = v.city_id",
        select="""v.id, v.city_id, c.name AS city_name, v.name, v.address, v.latitude, v.longitude, v.capacity, v.phone,
                  v.website_url, v.description, v.is_ready, v.geocoded_at, (v.api_source_id IS NOT NULL) AS is_external,
                  v.created_at, v.updated_at""",
        resource="venue", singular="Площадка", admin_only=False,
        refs={"events": "(SELECT count(*) FROM event x WHERE x.venue_id = v.id AND x.deleted_at IS NULL)"},
        search=("v.name", "v.address"),
        sorts={"name": "lower(v.name)", "city": "lower(c.name)", "capacity": "v.capacity", "created_at": "v.created_at",
               "updated_at": "v.updated_at", "id": "v.id"},
        default_order="lower(v.name), v.id",
        writable=("city_id", "name", "address", "latitude", "longitude", "capacity", "phone", "website_url", "description",
                  "is_ready", "geocoded_at"),
        etag_fields=("id", "city_id", "name", "address", "latitude", "longitude", "capacity", "phone", "website_url",
                     "description", "is_ready"),
        create_model=VenueIn, patch_model=VenuePatch, base_where="v.deleted_at IS NULL", soft_delete=True),
    "cities": Spec(
        name="cities", table="city", alias="c", source="city c",
        select="c.id, c.name, c.slug, c.country_code, c.timezone, c.latitude, c.longitude, c.is_active",
        resource="city", singular="Город", admin_only=True,
        refs={"venues": "(SELECT count(*) FROM venue x WHERE x.city_id = c.id AND x.deleted_at IS NULL)",
              "deleted_venues": "(SELECT count(*) FROM venue x WHERE x.city_id = c.id AND x.deleted_at IS NOT NULL)",
              "users": "(SELECT count(*) FROM user_account x WHERE x.city_id = c.id)"},
        search=("c.name", "c.slug"),
        sorts={"name": "lower(c.name)", "slug": "c.slug", "id": "c.id"},
        default_order="lower(c.name), c.id",
        writable=("name", "slug", "country_code", "timezone", "latitude", "longitude", "is_active"),
        etag_fields=("id", "name", "slug", "country_code", "timezone", "latitude", "longitude", "is_active"),
        create_model=CityIn, patch_model=CityPatch),
}
assert tuple(SPECS) == CATALOG_NAMES

SLUG_TAKEN = {"category": "Код категории уже занят", "interest": "Код интереса уже занят", "city": "Код города уже занят"}

_TRANSLIT = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i", "й": "y",
             "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
             "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"}


def spec_of(name: str) -> Spec:
    spec = SPECS.get(name)
    if spec is None:
        raise not_found("Справочник")
    return spec


def allowed(spec: Spec, user: Any, action: str) -> bool:
    """Может ли пользователь выполнить действие над справочником: администратор — всегда, организатор — если справочник
    не только для администратора, остальным нужно право (resource → action) в JSON их роли. То же условие проверяет
    маршрут (deps.check_access), здесь оно нужно, чтобы клиент показывал только доступные кнопки."""
    if user.role == ROLE_ADMIN:
        return True
    if user.role == ROLE_ORGANIZER and not spec.admin_only:
        return True
    return user.can(spec.resource, action)


# ---------------------------------------------------------------- вспомогательное

def slugify(text: str, max_len: int, fallback: str = "item") -> str:
    """Код из названия: кириллица переводится в латиницу, всё лишнее становится дефисом, длина ограничивается."""
    out: List[str] = []
    for ch in (text or "").lower():
        if ch in _TRANSLIT:
            out.append(_TRANSLIT[ch])
        elif ch.isascii() and ch.isalnum():
            out.append(ch)
        else:
            out.append("-")
    slug = re.sub(r"-+", "-", "".join(out)).strip("-")[:max_len].strip("-")
    return slug or fallback


def _unique_slug(conn: Connection, table: str, base: str, max_len: int) -> str:
    candidate, n = base, 1
    while q.scalar(conn, "SELECT 1 FROM %s WHERE slug = :s" % table, {"s": candidate}):
        n += 1
        suffix = "-%d" % n
        candidate = base[:max_len - len(suffix)].rstrip("-") + suffix
    return candidate


def _taken(conn: Connection, table: str, condition: str, params: Dict[str, Any], self_id: Optional[int]) -> bool:
    sql = "SELECT 1 FROM %s WHERE %s" % (table, condition)
    values = dict(params)
    if self_id is not None:
        sql += " AND id <> :self_id"
        values["self_id"] = self_id
    return q.scalar(conn, sql + " LIMIT 1", values) is not None


def _parse(model: Type[BaseModel], raw: Dict[str, Any]) -> BaseModel:
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise invalid_fields(validation_errors(exc))


def _comparable(value: Any) -> Any:
    """Числа numeric из БД приходят как float, из запроса — как Decimal: для сравнения приводим к одному виду."""
    return float(value) if isinstance(value, Decimal) else value


def _etag(spec: Spec, row: Dict[str, Any]) -> str:
    return etag_of_json({f: row.get(f) for f in spec.etag_fields})


def _refs_sql(spec: Spec) -> str:
    return ", ".join("%s AS r_%s" % (expr, kind) for kind, expr in spec.refs.items())


def _shape(spec: Spec, row: Dict[str, Any], user: Any) -> Dict[str, Any]:
    """Запись для ответа: счётчики r_* собираются в `references` (только ненулевые), добавляются права и версия."""
    refs = {key[2:]: int(row.pop(key)) for key in [k for k in row if k.startswith("r_")]}
    refs = {kind: n for kind, n in refs.items() if n}
    row["etag"] = _etag(spec, row)
    row["references"] = refs
    row["references_total"] = sum(refs.values())
    row["can_edit"] = allowed(spec, user, "update")
    row["can_delete"] = allowed(spec, user, "delete") and not refs
    return row


def _where(spec: Spec) -> List[str]:
    return [spec.base_where] if spec.base_where else []


def _row_by_id(conn: Connection, spec: Spec, item_id: int, lock: bool = False) -> Optional[Dict[str, Any]]:
    where = "%s.id = :id" % spec.alias + (" AND %s" % spec.base_where if spec.base_where else "")
    sql = "SELECT %s FROM %s WHERE %s" % (spec.select, spec.source, where)
    if lock:
        sql += " FOR UPDATE OF %s" % spec.alias
    return q.one(conn, sql, {"id": item_id})


def current_row(conn: Connection, spec: Spec, item_id: int) -> Optional[Dict[str, Any]]:
    """Запись справочника без блокировки и без счётчиков ссылок: нужна синхронизации, чтобы узнать, существует ли объект."""
    return _row_by_id(conn, spec, item_id)


def item_of(conn: Connection, spec: Spec, user: Any, item_id: int) -> Dict[str, Any]:
    where = "%s.id = :id" % spec.alias + (" AND %s" % spec.base_where if spec.base_where else "")
    row = q.one(conn, "SELECT %s, %s FROM %s WHERE %s" % (spec.select, _refs_sql(spec), spec.source, where), {"id": item_id})
    if row is None:
        raise not_found(spec.singular)
    return _shape(spec, row, user)


def references_of(conn: Connection, spec: Spec, item_id: int) -> Dict[str, int]:
    row = q.one(conn, "SELECT %s FROM %s WHERE %s.id = :id" % (_refs_sql(spec), spec.source, spec.alias), {"id": item_id}) or {}
    return {key[2:]: int(n) for key, n in row.items() if n}


# ---------------------------------------------------------------- список (метод 80)

def list_items(conn: Connection, spec: Spec, user: Any, params: PageParams, q_text: Optional[str] = None,
               category_id: Optional[int] = None, city_id: Optional[int] = None, ready: Optional[bool] = None,
               active: Optional[bool] = None) -> Dict[str, Any]:
    """Записи справочника с числом ссылок. Фильтры, не относящиеся к справочнику, игнорируются."""
    w = q.Where(*_where(spec))
    if q_text and q_text.strip():
        pattern = w.param(q.ilike_pattern(q_text.strip()))
        w.add(" OR ".join("%s ILIKE %s" % (column, pattern) for column in spec.search))
    if spec.name == "interests" and category_id is not None:
        w.add("i.category_id = %s" % w.param(category_id))
    if spec.name == "venues":
        if city_id is not None:
            w.add("v.city_id = %s" % w.param(city_id))
        if ready is not None:
            w.add("v.is_ready = %s" % w.param(ready))
    if spec.name == "cities" and active is not None:
        w.add("c.is_active = %s" % w.param(active))
    order = order_by(params, spec.sorts, spec.default_order, "%s.id" % spec.alias)
    total = q.scalar(conn, "SELECT count(*) FROM %s%s" % (spec.source, w.sql()), w.params)
    rows = q.rows(conn, "SELECT %s, %s FROM %s%s ORDER BY %s LIMIT %d OFFSET %d" % (
        spec.select, _refs_sql(spec), spec.source, w.sql(), order, params.page_size, params.offset), w.params)
    return page_of([_shape(spec, row, user) for row in rows], total, params)


# ---------------------------------------------------------------- проверки по справочникам

def _prepare_slug(conn: Connection, spec: Spec, values: Dict[str, Any], current: Optional[Dict[str, Any]],
                  problems: Problems, max_len: int, base: Optional[str]) -> None:
    """Код задан — он должен быть свободен; не задан при создании — строится из названия и делается уникальным."""
    if values.get("slug") is not None:
        if _taken(conn, spec.table, "slug = :v", {"v": values["slug"]}, current["id"] if current else None):
            problems.add("slug", SLUG_TAKEN[spec.table])
    elif current is None:
        values["slug"] = _unique_slug(conn, spec.table, slugify(base or "", max_len), max_len)
    else:
        values.pop("slug", None)


def _prepare_category(conn: Connection, body: BaseModel, current: Optional[Dict[str, Any]], problems: Problems) -> Dict[str, Any]:
    spec = SPECS["categories"]
    values = {k: v for k, v in body.model_dump().items() if k in body.model_fields_set}
    if "name" in values and _taken(conn, "category", "lower(name) = lower(:v)", {"v": values["name"]}, current["id"] if current else None):
        problems.add("name", DUPLICATE_NAME)
    _prepare_slug(conn, spec, values, current, problems, 50, values.get("name"))
    if current is None and values.get("sort_order") is None:
        values["sort_order"] = min(SORT_ORDER_MAX, int(q.scalar(conn, "SELECT COALESCE(max(sort_order), 0) + 10 FROM category")))
    return values


def _prepare_interest(conn: Connection, body: BaseModel, current: Optional[Dict[str, Any]], problems: Problems) -> Dict[str, Any]:
    spec = SPECS["interests"]
    values = {k: v for k, v in body.model_dump().items() if k in body.model_fields_set}
    category_ok = True
    if "category_id" in values and q.scalar(conn, "SELECT 1 FROM category WHERE id = :i", {"i": values["category_id"]}) is None:
        problems.add("category_id", "Категория не найдена")
        category_ok = False
    category = values.get("category_id", current["category_id"] if current else None)
    name = values.get("name", current["name"] if current else None)
    if category_ok and ("name" in values or "category_id" in values) and _taken(
            conn, "interest", "category_id = :c AND lower(name) = lower(:n)", {"c": category, "n": name}, current["id"] if current else None):
        problems.add("name", DUPLICATE_NAME)
    _prepare_slug(conn, spec, values, current, problems, 60, values.get("name"))
    return values


def _coordinates(values: Dict[str, Any], current: Optional[Dict[str, Any]], problems: Problems) -> bool:
    """Широта и долгота задаются парой (после изменения обе заданы или обе пусты). Возвращает True, если координаты
    переданы и отличаются от прежних."""
    if not {"latitude", "longitude"} & set(values):
        return False
    latitude = values["latitude"] if "latitude" in values else (current or {}).get("latitude")
    longitude = values["longitude"] if "longitude" in values else (current or {}).get("longitude")
    if (latitude is None) != (longitude is None):
        problems.add("longitude" if longitude is None else "latitude", PAIR_MESSAGE)
        return False
    return current is None or _comparable(latitude) != current.get("latitude") or _comparable(longitude) != current.get("longitude")


def _upcoming_tickets_peak(conn: Connection, venue_id: int) -> int:
    """Наибольшее число билетов в продаже среди предстоящих мероприятий площадки (черновики и опубликованные)."""
    return int(q.scalar(conn, """
        SELECT COALESCE(max(t.total), 0) FROM (
            SELECT COALESCE(sum(tt.quantity_total) FILTER (WHERE tt.is_active), 0) AS total
              FROM event e LEFT JOIN ticket_type tt ON tt.event_id = e.id
             WHERE e.venue_id = :v AND e.deleted_at IS NULL AND e.status::text IN ('draft', 'published')
               AND e.end_at > CURRENT_TIMESTAMP
             GROUP BY e.id) t""", {"v": venue_id}) or 0)


def _prepare_venue(conn: Connection, body: BaseModel, current: Optional[Dict[str, Any]], problems: Problems) -> Dict[str, Any]:
    values = {k: v for k, v in body.model_dump().items() if k in body.model_fields_set}
    self_id = current["id"] if current else None
    city_ok = True
    if "city_id" in values and q.scalar(conn, "SELECT 1 FROM city WHERE id = :i", {"i": values["city_id"]}) is None:
        problems.add("city_id", "Город не найден")
        city_ok = False

    # координаты — парой: обе заданы или обе пусты
    if _coordinates(values, current, problems):
        # координаты определены или сброшены сейчас: фиксируем время (смысл столбца geocoded_at)
        both = values.get("latitude") is not None and values.get("longitude") is not None
        values["geocoded_at"] = q.scalar(conn, "SELECT CURRENT_TIMESTAMP") if both else None

    # повтор: один город, одно название, один адрес
    city = values.get("city_id", current["city_id"] if current else None)
    name = values.get("name", current["name"] if current else None)
    address = values.get("address", current["address"] if current else None)
    if city_ok and {"city_id", "name", "address"} & set(values) and _taken(
            conn, "venue", "deleted_at IS NULL AND city_id = :c AND lower(name) = lower(:n) AND lower(address) = lower(:a)",
            {"c": city, "n": name, "a": address}, self_id):
        problems.add("name", DUPLICATE_VENUE)

    # вместимость нельзя сделать меньше числа билетов, уже выставленных на предстоящие мероприятия площадки
    new_capacity = values.get("capacity")
    if current is not None and new_capacity is not None and "capacity" in values and (
            current["capacity"] is None or new_capacity < current["capacity"]):
        peak = _upcoming_tickets_peak(conn, current["id"])
        if peak > new_capacity:
            problems.add("capacity", "Вместимость меньше числа билетов в продаже у предстоящего мероприятия (%d)" % peak)
    return values


def _prepare_city(conn: Connection, body: BaseModel, current: Optional[Dict[str, Any]], problems: Problems) -> Dict[str, Any]:
    spec = SPECS["cities"]
    values = {k: v for k, v in body.model_dump().items() if k in body.model_fields_set}
    if "name" in values and _taken(conn, "city", "lower(name) = lower(:v)", {"v": values["name"]}, current["id"] if current else None):
        problems.add("name", DUPLICATE_NAME)
    _prepare_slug(conn, spec, values, current, problems, 30, values.get("name"))
    _coordinates(values, current, problems)
    return values


_PREPARE: Dict[str, Callable[..., Dict[str, Any]]] = {
    "categories": _prepare_category, "interests": _prepare_interest, "venues": _prepare_venue, "cities": _prepare_city}


# ---------------------------------------------------------------- добавление (метод 81)

def create_item(conn: Connection, spec: Spec, user: Any, raw: Dict[str, Any]) -> Dict[str, Any]:
    body = _parse(spec.create_model, raw)
    problems = Problems()
    values = _PREPARE[spec.name](conn, body, None, problems)
    problems.raise_if_any()
    new_id = q.insert(conn, spec.table, values, spec.writable)["id"]
    return item_of(conn, spec, user, new_id)


# ---------------------------------------------------------------- изменение (метод 82)

def update_item(conn: Connection, spec: Spec, user: Any, item_id: int, raw: Dict[str, Any],
                check_version: Callable[[str], None]) -> Dict[str, Any]:
    """Частичное изменение. Порядок: проверка тела → блокировка записи → сверка версии (If-Match) → проверки по БД →
    UPDATE только изменившихся полей (без изменений журнал аудита и версия не затрагиваются)."""
    body = _parse(spec.patch_model, raw)
    current = _row_by_id(conn, spec, item_id, lock=True)
    if current is None:
        raise not_found(spec.singular)
    check_version(_etag(spec, current))
    problems = Problems()
    values = _PREPARE[spec.name](conn, body, current, problems)
    problems.raise_if_any()
    changes = {k: v for k, v in values.items() if _comparable(v) != current.get(k)}
    if changes:
        q.update(conn, spec.table, "id", item_id, changes, spec.writable, returning="id")
    return item_of(conn, spec, user, item_id)


# ---------------------------------------------------------------- удаление (метод 83)

def _has_references(spec: Spec, refs: Dict[str, int]) -> ApiError:
    listing = ", ".join("%s — %d" % (KIND_LABELS.get(kind, kind), n) for kind, n in refs.items())
    return ApiError(409, "has_references", HTTP_TITLES[409],
                    "Запись используется (%s), поэтому её нельзя удалить: сначала уберите ссылки на неё" % listing,
                    extra={"references": refs, "references_total": sum(refs.values())})


def delete_item(conn: Connection, spec: Spec, user: Any, item_id: int, check_version: Callable[[str], None]) -> None:
    current = _row_by_id(conn, spec, item_id, lock=True)
    if current is None:
        raise not_found(spec.singular)
    check_version(_etag(spec, current))
    refs = references_of(conn, spec, item_id)
    if refs:
        raise _has_references(spec, refs)
    try:
        with conn.begin_nested():     # откат только этого оператора: транзакция остаётся пригодной для повторного подсчёта
            if spec.soft_delete:
                q.execute(conn, "UPDATE %s SET deleted_at = CURRENT_TIMESTAMP, deleted_by = :u WHERE id = :id" % spec.table,
                          {"u": user.id, "id": item_id})
            else:
                q.execute(conn, "DELETE FROM %s WHERE id = :id" % spec.table, {"id": item_id})
    except DBAPIError as exc:
        if sqlstate_of(exc) != "23503":
            raise
        refs = references_of(conn, spec, item_id)      # ссылка появилась между подсчётом и удалением
        if refs:
            raise _has_references(spec, refs)
        raise conflict("Запись используется в других данных и не может быть удалена", "has_references")
