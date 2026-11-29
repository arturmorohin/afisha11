"""Шаблоны импорта и экспорта (приложение Г.9, методы 84–88; экран F41).

Шаблон — сохранённые настройки мастера: формат файла, кодировка, разделитель, сопоставление «колонка файла → поле» и, для
экспорта, расписание (cron). Благодаря шаблону повторный импорт или выгрузка запускаются без заполнения мастера, а выгрузка
по расписанию (ЭКС-06) вообще не требует человека.

Кто что видит. Организатор видит свои шаблоны и общие (без владельца: их создаёт администратор), администратор — все.
Чужой личный шаблон для организатора не существует (404, как чужое мероприятие), а общий шаблон он видит, но не меняет (403).

Порядок проверок при записи: тело запроса (схема, до вызова службы) → блокировка строки → права → версия If-Match → связи
между полями → повтор названия → запись. Журнал аудита ведёт триггер БД (trg_audit_data_template), служба лишь передаёт пользователя.
"""
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.engine import Connection

from ..core import cron
from ..core.errors import forbidden, not_found
from ..core.etag import etag_of_json
from ..core.pagination import PageParams, order_by, page_of
from ..db import sql as q
from ..schemas import datafields as df
from ..schemas.dataio import TemplateIn, TemplatePut
from .organizer import Problems

SORTS = {"name": "lower(t.name)", "template_type": "t.template_type", "entity_type": "t.entity_type", "created_at": "t.created_at",
         "updated_at": "t.updated_at", "id": "t.id"}
WRITABLE = ("owner_id", "name", "template_type", "entity_type", "file_format", "column_mapping", "delimiter", "encoding",
            "schedule_cron", "is_active")
ETAG_FIELDS = ("owner_id", "name", "template_type", "entity_type", "file_format", "column_mapping", "delimiter", "encoding",
               "schedule_cron", "is_active", "updated_at")

DUPLICATE = "Шаблон с таким названием уже есть"
ADMIN_ONLY_SOURCE = "Выгрузка источника «%s» доступна только администратору"
SHARED_READ_ONLY = "Общий шаблон может изменять и удалять только администратор"

_SELECT = """
    SELECT t.id, t.owner_id, u.login AS owner_login, t.name, t.template_type, t.entity_type, t.file_format, t.column_mapping,
           t.delimiter, t.encoding, t.schedule_cron, t.is_active, t.created_at, t.updated_at
      FROM data_template t LEFT JOIN user_account u ON u.id = t.owner_id
"""


# ---------------------------------------------------------------- представление

def _etag(row: Dict[str, Any]) -> str:
    return etag_of_json({f: row.get(f) for f in ETAG_FIELDS})


def can_edit(row: Dict[str, Any], user: Any) -> bool:
    """Администратор правит любые шаблоны, остальные — только свои (общие и чужие — нет)."""
    return bool(user.is_admin or (row["owner_id"] is not None and row["owner_id"] == user.id))


def _shape(row: Dict[str, Any], user: Any) -> Dict[str, Any]:
    item = dict(row)
    item["entity_title"] = df.ENTITY_TITLES.get(row["entity_type"], row["entity_type"])
    item["is_shared"] = row["owner_id"] is None
    item["can_edit"] = can_edit(row, user)
    item["next_run_at"] = cron.next_run(row["schedule_cron"]) if row["schedule_cron"] and row["is_active"] else None
    item["etag"] = _etag(row)
    return item


def _visible(user: Any, w: q.Where, alias: str = "t") -> None:
    """Организатору — свои и общие шаблоны, администратору — все."""
    if not user.is_admin:
        w.add("(%s.owner_id = %s OR %s.owner_id IS NULL)" % (alias, w.param(user.id), alias))


def row_of(conn: Connection, user: Any, template_id: int, lock: bool = False) -> Dict[str, Any]:
    """Шаблон, видимый пользователю; чужой личный шаблон неотличим от несуществующего (404)."""
    w = q.Where("t.id = :id")
    w.params["id"] = template_id
    _visible(user, w)
    row = q.one(conn, _SELECT + w.sql() + (" FOR UPDATE OF t" if lock else ""), w.params)
    if row is None:
        raise not_found("Шаблон")
    return row


# ---------------------------------------------------------------- список (метод 84)

def list_templates(conn: Connection, user: Any, params: PageParams, template_type: Optional[str], entity_type: Optional[str],
                   q_text: Optional[str], active: Optional[bool], owner_id: Optional[int]) -> Dict[str, Any]:
    w = q.Where()
    if owner_id is not None:
        if not user.is_admin and owner_id != user.id:
            raise forbidden("Фильтр по владельцу доступен администратору")
        w.add("t.owner_id = %s" % w.param(owner_id))
    _visible(user, w)
    if template_type:
        w.add("t.template_type = %s" % w.param(template_type))
    if entity_type:
        w.add("t.entity_type = %s" % w.param(entity_type))
    if active is not None:
        w.add("t.is_active = %s" % w.param(active))
    if q_text and q_text.strip():
        w.add("t.name ILIKE %s" % w.param(q.ilike_pattern(q_text.strip())))
    order = order_by(params, SORTS, "lower(t.name), t.id", "t.id")
    total = q.scalar(conn, "SELECT count(*) FROM data_template t" + w.sql(), w.params)
    rows = q.rows(conn, "%s%s ORDER BY %s LIMIT %d OFFSET %d" % (_SELECT, w.sql(), order, params.page_size, params.offset), w.params)
    return page_of([_shape(r, user) for r in rows], total, params)


def get_template(conn: Connection, user: Any, template_id: int) -> Dict[str, Any]:
    return _shape(row_of(conn, user, template_id), user)


def usable_template(conn: Connection, user: Any, template_id: int, template_type: str) -> Dict[str, Any]:
    """Шаблон для запуска импорта или выгрузки: виден пользователю, нужного типа, активен. Иначе — 404 или 422."""
    row = row_of(conn, user, template_id)
    if row["template_type"] != template_type:
        errors = Problems()
        errors.add("template_id", "Это шаблон %s: здесь нужен шаблон %s" % (
            "импорта" if row["template_type"] == "import" else "экспорта", "импорта" if template_type == "import" else "экспорта"))
        errors.raise_if_any()
    if not row["is_active"]:
        errors = Problems()
        errors.add("template_id", "Шаблон отключён: включите его в списке шаблонов")
        errors.raise_if_any()
    return row


# ---------------------------------------------------------------- проверки

def _check_relations(user: Any, values: Dict[str, Any]) -> None:
    """Связи между полями: источник и формат допустимы для типа шаблона, источник доступен роли, расписание — только у экспорта,
    сопоставление состоит из известных полей."""
    errors = Problems()
    kind, entity = values["template_type"], values["entity_type"]
    if entity not in df.entities_for(kind):
        errors.add("entity_type", "Импортировать можно только мероприятия (event)" if kind == "import"
                   else "Источник «%s» недоступен для экспорта" % entity)
    elif entity in df.ADMIN_ENTITIES and not user.is_admin:
        raise forbidden(ADMIN_ONLY_SOURCE % df.ENTITY_TITLES[entity])
    if values["file_format"] not in df.formats_for(kind):
        errors.add("file_format", "Импортировать можно из csv, xlsx и json" if kind == "import"
                   else "Формат «%s» недоступен для экспорта" % values["file_format"])
    if values["schedule_cron"] is not None:
        if kind != "export":
            errors.add("schedule_cron", "Расписание есть только у шаблонов экспорта")
        elif entity == "ticket_type":
            errors.add("schedule_cron", "Продажи выгружаются по выбранному мероприятию, поэтому расписание для них недоступно")
    if entity in df.entities_for(kind):
        for problem in df.check_mapping(kind, entity, values["column_mapping"], user.is_admin):
            errors.add(problem["field"], problem["message"])
    errors.raise_if_any()


def _duplicate(conn: Connection, owner_id: Optional[int], values: Dict[str, Any], self_id: Optional[int]) -> None:
    taken = q.scalar(conn, """
        SELECT 1 FROM data_template
         WHERE COALESCE(owner_id, 0) = COALESCE(:o, 0) AND template_type = :t AND lower(name) = lower(:n)
           AND id IS DISTINCT FROM :self LIMIT 1""", {"o": owner_id, "t": values["template_type"], "n": values["name"], "self": self_id})
    if taken is not None:
        errors = Problems()
        errors.add("name", DUPLICATE)
        errors.raise_if_any()


SHARED_NO_SCHEDULE = "У общего шаблона не может быть расписания: выгрузка по расписанию выполняется от имени владельца шаблона"


def _check_owner_for_schedule(owner_id: Optional[int], values: Dict[str, Any]) -> None:
    """Выгрузка по расписанию создаётся от имени владельца (по его правам и в его списке задач), поэтому у общего шаблона,
    у которого владельца нет, расписания быть не может."""
    if owner_id is None and values["schedule_cron"] is not None:
        errors = Problems()
        errors.add("schedule_cron", SHARED_NO_SCHEDULE)
        errors.raise_if_any()


def _values(body: TemplateIn, template_type: str, entity_type: str) -> Dict[str, Any]:
    return {"name": body.name, "template_type": template_type, "entity_type": entity_type, "file_format": body.file_format,
            "column_mapping": body.column_mapping, "delimiter": body.delimiter, "encoding": body.encoding,
            "schedule_cron": body.schedule_cron, "is_active": body.is_active}


# ---------------------------------------------------------------- создание (метод 85)

def create_template(conn: Connection, user: Any, body: TemplateIn) -> Dict[str, Any]:
    if body.shared and not user.is_admin:
        raise forbidden("Общие шаблоны создаёт только администратор")
    values = _values(body, body.template_type, body.entity_type)
    _check_relations(user, values)
    owner_id = None if body.shared else user.id
    _check_owner_for_schedule(owner_id, values)
    _duplicate(conn, owner_id, values, None)
    values["owner_id"] = owner_id
    new_id = q.insert(conn, "data_template", values, WRITABLE, json_cols=("column_mapping",))["id"]
    return get_template(conn, user, new_id)


# ---------------------------------------------------------------- изменение (метод 87)

def update_template(conn: Connection, user: Any, template_id: int, body: TemplatePut,
                    check_version: Callable[[str], None]) -> Dict[str, Any]:
    """PUT — полная замена настроек. Порядок: тело → блокировка → права → версия → проверки → запись (только при отличиях:
    без изменений не трогаются ни момент изменения, ни журнал аудита)."""
    current = row_of(conn, user, template_id, lock=True)
    if not can_edit(current, user):
        raise forbidden(SHARED_READ_ONLY, "shared_template")
    check_version(_etag(current))
    errors = Problems()
    if body.template_type is not None and body.template_type != current["template_type"]:
        errors.add("template_type", "Тип шаблона изменить нельзя: создайте новый шаблон")
    if body.entity_type is not None and body.entity_type != current["entity_type"]:
        errors.add("entity_type", "Источник шаблона изменить нельзя: создайте новый шаблон")
    if body.shared is not None and body.shared != (current["owner_id"] is None):
        errors.add("shared", "Нельзя сделать общий шаблон личным и наоборот: создайте новый шаблон")
    errors.raise_if_any()
    values = _values(body, current["template_type"], current["entity_type"])
    _check_relations(user, values)
    _check_owner_for_schedule(current["owner_id"], values)
    _duplicate(conn, current["owner_id"], values, template_id)
    changes = {k: v for k, v in values.items() if v != current[k]}
    if changes:
        q.update(conn, "data_template", "id", template_id, changes, WRITABLE, json_cols=("column_mapping",), returning="id")
    return get_template(conn, user, template_id)


# ---------------------------------------------------------------- удаление (метод 88)

def delete_template(conn: Connection, user: Any, template_id: int, check_version: Callable[[str], None]) -> None:
    """Удаляет шаблон. Задачи, запущенные по нему, остаются (ссылка на шаблон обнуляется: ON DELETE SET NULL)."""
    current = row_of(conn, user, template_id, lock=True)
    if not can_edit(current, user):
        raise forbidden(SHARED_READ_ONLY, "shared_template")
    check_version(_etag(current))
    q.execute(conn, "DELETE FROM data_template WHERE id = :id", {"id": template_id})


_SCHEDULED = " WHERE t.template_type = 'export' AND t.is_active AND t.schedule_cron IS NOT NULL AND t.owner_id IS NOT NULL"


def due_exports(conn: Connection, limit: int = 500) -> List[Dict[str, Any]]:
    """Активные личные шаблоны экспорта с расписанием — для планировщика (он проверяет, чьё время подошло)."""
    return q.rows(conn, _SELECT + _SCHEDULED + " ORDER BY t.id LIMIT %d" % limit)


def lock_scheduled(conn: Connection, template_id: int) -> Optional[Dict[str, Any]]:
    """Шаблон для запуска по расписанию с блокировкой строки. SKIP LOCKED: если шаблон сейчас занят другим проходом планировщика
    (или его правит пользователь), он пропускается до следующей минуты, а не ждёт и не запускается дважды. None — шаблон
    удалён, отключён, лишился расписания или занят."""
    return q.one(conn, _SELECT + _SCHEDULED + " AND t.id = :id FOR UPDATE OF t SKIP LOCKED", {"id": template_id})
