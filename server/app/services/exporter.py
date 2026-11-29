"""Выгрузка данных в файл (ЭКС-01…ЭКС-06; приложение Г.9, методы 91, 92 и 97).

Путь выгрузки по шагам.

1. Мастер спрашивает у сервера, что можно выгрузить (метод 91): столбцы по связанным сущностям, фильтры, форматы. Каталог один
   (schemas/datafields.py), клиент не держит собственной копии, поэтому добавить столбец можно только на сервере.
2. Запуск (метод 92). Запрос проверяется целиком и сразу: права на источник, фильтры, столбцы, формат, пределы PDF. Ошибка
   возвращается как 422 со списком полей, а не как «ошибочная» задача. Затем создаётся запись import_job (job_type = export) со
   статусом «в очереди», и работа уходит в фоновый поток. Клиент получает номер задачи и опрашивает метод 94.
3. Фоновая работа. Одна транзакция «только чтение» с уровнем REPEATABLE READ: все строки и итоговое число для прогресса берутся
   из одного снимка данных, поэтому файл внутренне согласован, даже если во время выгрузки кто-то оплатил заказ. Строки читаются
   потоком через серверный курсор пакетами по 1 000 и сразу пишутся в файл: память не зависит от числа строк (кроме PDF, где
   она ограничена пределом в 5 000 строк). После каждого пакета обновляется прогресс (отдельной короткой транзакцией) и
   читается отметка отмены.
4. Скачивание (метод 97) отдаёт готовый файл владельцу задачи (администратору — любой).

Права. Организатор выгружает только свои мероприятия, продажи по ним и заказы на его мероприятия; данные покупателей в заказах
показываются в маске, как и в методах продаж (МЕР-09): организатор может узнать покупателя при обращении, но не получить
контакты для рассылки. Журнал аудита и пользователей выгружает только администратор (ЭКС-04). Права проверяются дважды: при
запуске (чтобы ошибка вернулась сразу) и при выполнении задачи (роль или состояние учётной записи могли измениться, пока задача
стояла в очереди).

Отмена и сбой. Любой сбой и отмена оставляют задачу «ошибочной» (failed) и удаляют недописанный файл: частичного файла у
пользователя быть не должно (ПТ-23).
"""
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..core import fslocks
from ..core.errors import ApiError, HTTP_TITLES, conflict, forbidden, not_found
from ..core.pagination import parse_choices
from ..core.permissions import ROLE_ADMIN
from ..db import sql as q
from ..db.session import run_tx
from ..jobs import runner
from ..schemas import datafields as df
from ..schemas.dataio import ExportRequest
from . import audit, jobs, templates
from .catalog import author_label, parse_moment, zone
from .organizer import Problems
from .sales import mask_email, mask_phone
from .tabular import PDF_MAX_COLUMNS, PDF_MAX_ROWS, FileProblem, OutColumn, open_writer, to_text

log = logging.getLogger("afisha.export")

BATCH_SIZE = 1000                      # строк в одном пакете чтения; после пакета обновляется прогресс и читается отметка отмены
PREVIEW_ROWS = 3                       # ЭКС-03: предпросмотр показывает первые три строки
EXPORT_MAX_ROWS = 1_000_000            # больше строк в один файл не пишется (предел листа XLSX — 1 048 576)
EXPORT_TIMEOUT_MS = 30 * 60 * 1000     # предел времени одного оператора выгрузки
EXPORT_KEEP_DAYS = 7                   # сколько суток файл выгрузки лежит на сервере (очистка — jobs/maintenance.py)
DEFAULT_FORMAT = "csv"
DEFAULT_ENCODING = "utf-8-sig"         # UTF-8 с BOM: файл сразу правильно открывается в Excel
DEFAULT_DELIMITER = ";"
DELIMITER_CHOICES = [";", ",", "|", "tab"]
MAX_ID = 10 ** 15

CANCELLED_MESSAGE = "Отменено пользователем: файл не создан"
UNEXPECTED_MESSAGE = ("Непредвиденная ошибка при выгрузке: файл не создан. Повторите выгрузку; если ошибка повторяется, "
                      "сообщите администратору")
ACCOUNT_MESSAGE = "Учётная запись пользователя отключена или удалена: выгрузка не выполнена"
ADMIN_ONLY_SOURCE = templates.ADMIN_ONLY_SOURCE

_FILTER_LABELS = {("event", "status"): df.EVENT_STATUS_LABELS, ("order", "status"): df.ORDER_STATUS_LABELS,
                  ("audit_log", "severity"): df.SEVERITY_LABELS, ("user", "role"): df.ROLE_LABELS}


class Cancelled(Exception):
    """Пользователь отменил задачу: недописанный файл удаляется, задача получает статус failed."""


@dataclass(frozen=True)
class Actor:
    """Кто выгружает. Нужны только номер и признак администратора: CurrentUser подходит как есть, а планировщик, у которого
    запроса нет, передаёт Actor."""
    id: int
    is_admin: bool
    ip: Optional[str] = None


# ---------------------------------------------------------------- SQL источников

@dataclass(frozen=True)
class Source:
    """Как выбрать строки источника. `base` — всё, что нужно условиям, сортировке и часовому поясу; `joins` — необязательные
    соединения (подзапросы с итогами), которые подключаются, только если выбран столбец, который их использует: выгрузка пяти
    простых столбцов не считает выручку по каждому мероприятию."""
    base: str
    columns: Dict[str, Tuple[str, str]]      # ключ столбца → (выражение SQL, имя необязательного соединения или "")
    joins: Dict[str, str]
    order: str
    tz: Optional[str] = None                 # выражение с названием часового пояса строки (местное время города мероприятия)


_PAID = "o.status IN ('paid', 'completed')"

_EVENT = Source(
    base="""event e
            JOIN venue v ON v.id = e.venue_id
            JOIN city ci ON ci.id = v.city_id
            JOIN category cat ON cat.id = e.category_id""",
    joins={
        "organizer": "LEFT JOIN user_account org ON org.id = e.organizer_id",
        "types": """LEFT JOIN LATERAL (
                SELECT count(*)::int AS cnt,
                       COALESCE(sum(tt.quantity_total) FILTER (WHERE tt.is_active), 0)::int AS total,
                       COALESCE(sum(tt.quantity_available) FILTER (WHERE tt.is_active), 0)::int AS available,
                       min(tt.price) FILTER (WHERE tt.is_active) AS price_min,
                       max(tt.price) FILTER (WHERE tt.is_active) AS price_max
                  FROM ticket_type tt WHERE tt.event_id = e.id) tk ON TRUE""",
        "sales": """LEFT JOIN LATERAL (
                SELECT COALESCE(sum(oi.quantity) FILTER (WHERE %(paid)s), 0)::int AS sold,
                       COALESCE(sum(oi.quantity) FILTER (WHERE o.status = 'new'), 0)::int AS reserved,
                       COALESCE(sum(oi.quantity * oi.unit_price) FILTER (WHERE %(paid)s), 0) AS revenue
                  FROM ticket_type tt
                  JOIN order_item oi ON oi.ticket_type_id = tt.id
                  JOIN order_header o ON o.id = oi.order_id
                 WHERE tt.event_id = e.id) sl ON TRUE""" % {"paid": _PAID},
    },
    columns={
        "id": ("e.id", ""), "title": ("e.title", ""), "status": ("e.status::text", ""),
        "start_at": ("e.start_at", ""), "end_at": ("e.end_at", ""), "age_limit": ("e.age_limit", ""),
        "description": ("e.description", ""), "image_url": ("e.image_url", ""),
        "published_at": ("e.published_at", ""), "created_at": ("e.created_at", ""), "updated_at": ("e.updated_at", ""),
        "is_external": ("(e.api_source_id IS NOT NULL)", ""),
        "category_name": ("cat.name", ""),
        "venue_name": ("v.name", ""), "venue_address": ("v.address", ""), "venue_capacity": ("v.capacity", ""),
        "city_name": ("ci.name", ""),
        "interests": ("ARRAY(SELECT i.name FROM event_interest ei JOIN interest i ON i.id = ei.interest_id "
                      "WHERE ei.event_id = e.id ORDER BY i.name, i.id)", ""),
        "ticket_types_count": ("tk.cnt", "types"), "tickets_total": ("tk.total", "types"),
        "tickets_available": ("tk.available", "types"), "price_min": ("tk.price_min", "types"), "price_max": ("tk.price_max", "types"),
        "tickets_sold": ("sl.sold", "sales"), "tickets_reserved": ("sl.reserved", "sales"), "revenue": ("sl.revenue", "sales"),
        "rating_avg": ("e.rating_avg", ""), "rating_count": ("e.rating_count", ""), "views_count": ("e.views_count", ""),
        "organizer_id": ("e.organizer_id", ""), "organizer_name": ("org.full_name", "organizer"),
    },
    order="e.start_at, e.id",
    tz="ci.timezone",
)

_TICKET_TYPE = Source(
    base="""ticket_type tt
            JOIN event e ON e.id = tt.event_id
            JOIN venue v ON v.id = e.venue_id
            JOIN city ci ON ci.id = v.city_id""",
    joins={
        "sales": """LEFT JOIN LATERAL (
                SELECT COALESCE(sum(oi.quantity) FILTER (WHERE %(paid)s), 0)::int AS sold,
                       COALESCE(sum(oi.quantity) FILTER (WHERE o.status = 'new'), 0)::int AS reserved,
                       COALESCE(sum(oi.quantity * oi.unit_price) FILTER (WHERE %(paid)s), 0) AS revenue
                  FROM order_item oi JOIN order_header o ON o.id = oi.order_id
                 WHERE oi.ticket_type_id = tt.id) s ON TRUE""" % {"paid": _PAID},
    },
    columns={
        "id": ("tt.id", ""), "name": ("tt.name", ""), "price": ("tt.price", ""),
        "quantity_total": ("tt.quantity_total", ""), "quantity_available": ("tt.quantity_available", ""),
        "is_active": ("tt.is_active", ""), "max_per_order": ("tt.max_per_order", ""),
        "sales_start_at": ("tt.sales_start_at", ""), "sales_end_at": ("tt.sales_end_at", ""), "description": ("tt.description", ""),
        "sold": ("s.sold", "sales"), "reserved": ("s.reserved", "sales"), "revenue": ("s.revenue", "sales"),
        "sold_percent": ("round(s.sold * 100.0 / tt.quantity_total, 1)", "sales"),
        "event_id": ("e.id", ""), "event_title": ("e.title", ""), "event_start_at": ("e.start_at", ""),
    },
    order="tt.id",
    tz="ci.timezone",
)

# Все билеты заказа относятся к одному мероприятию (БП-02), поэтому мероприятие заказа определяется по первой позиции.
_ORDER = Source(
    base="""order_header o
            JOIN user_account b ON b.id = o.user_id
            LEFT JOIN LATERAL (SELECT tt.event_id FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id
                                WHERE oi.order_id = o.id ORDER BY oi.id LIMIT 1) oe ON TRUE
            LEFT JOIN event e ON e.id = oe.event_id
            LEFT JOIN venue v ON v.id = e.venue_id
            LEFT JOIN city ci ON ci.id = v.city_id""",
    joins={
        "items": """LEFT JOIN LATERAL (
                SELECT COALESCE(sum(oi.quantity), 0)::int AS cnt,
                       string_agg(tt.name || ' × ' || oi.quantity, '; ' ORDER BY oi.id) AS items
                  FROM order_item oi JOIN ticket_type tt ON tt.id = oi.ticket_type_id
                 WHERE oi.order_id = o.id) it ON TRUE""",
    },
    columns={
        "order_number": ("o.order_number", ""), "status": ("o.status::text", ""),
        "created_at": ("o.created_at", ""), "paid_at": ("o.paid_at", ""), "cancelled_at": ("o.cancelled_at", ""),
        "cancel_reason": ("o.cancel_reason", ""), "payment_method": ("o.payment_method", ""), "total_amount": ("o.total_amount", ""),
        "tickets_count": ("it.cnt", "items"), "items": ("it.items", "items"),
        "ticket_codes": ("ARRAY(SELECT t.ticket_code FROM ticket t JOIN order_item oi ON oi.id = t.order_item_id "
                         "WHERE oi.order_id = o.id ORDER BY t.id)", ""),
        "event_id": ("e.id", ""), "event_title": ("e.title", ""), "event_start_at": ("e.start_at", ""), "venue_name": ("v.name", ""),
        "buyer_name": ("b.full_name", ""), "buyer_email": ("b.email", ""), "buyer_phone": ("b.phone", ""),
    },
    order="o.created_at DESC, o.id DESC",
    tz="ci.timezone",
)

_AUDIT = Source(
    base="audit_log a LEFT JOIN user_account au ON au.id = a.user_id",
    joins={},
    columns={
        "id": ("a.id", ""), "created_at": ("a.created_at", ""), "action": ("a.action", ""), "entity_type": ("a.entity_type", ""),
        "entity_id": ("a.entity_id", ""), "severity": ("a.severity", ""), "ip_address": ("host(a.ip_address)", ""),
        "user_id": ("a.user_id", ""), "user_login": ("au.login", ""), "old_values": ("a.old_values", ""), "new_values": ("a.new_values", ""),
    },
    order="a.id DESC",
)

_USER = Source(
    base="user_account u JOIN user_role r ON r.id = u.role_id LEFT JOIN city c ON c.id = u.city_id",
    joins={},
    columns={
        "id": ("u.id", ""), "login": ("u.login", ""), "full_name": ("u.full_name", ""), "email": ("u.email", ""), "phone": ("u.phone", ""),
        "role": ("r.code", ""), "city_name": ("c.name", ""), "is_active": ("u.is_active", ""),
        "two_factor_enabled": ("u.two_factor_enabled", ""), "created_at": ("u.created_at", ""),
        "last_login_at": ("u.last_login_at", ""), "deleted_at": ("u.deleted_at", ""),
    },
    order="u.id",
)

SOURCES: Dict[str, Source] = {"event": _EVENT, "ticket_type": _TICKET_TYPE, "order": _ORDER, "audit_log": _AUDIT, "user": _USER}


# ---------------------------------------------------------------- фильтры

def _norm_filter(spec: df.FilterSpec, value: Any) -> Any:
    """Значение одного фильтра в виде, пригодном для хранения в задаче и для запроса. Ошибка — ValueError с сообщением для поля."""
    kind = spec.kind
    if kind == "integer":
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value.strip())
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_ID:
            raise ValueError("Ожидается положительное число")
        return value
    if kind == "date":
        if not isinstance(value, str):
            raise ValueError("Ожидается дата ГГГГ-ММ-ДД или момент в формате ISO 8601")
        try:
            parse_moment(value, spec.key, zone(None))
        except ApiError as exc:
            raise ValueError(exc.detail or "Ожидается дата ГГГГ-ММ-ДД")
        return value.strip()
    if kind == "choice":
        items = value if isinstance(value, list) else [value]
        if not items or not all(isinstance(i, str) for i in items):
            raise ValueError("Допустимо: %s" % ", ".join(spec.choices or ()))
        try:
            return parse_choices(",".join(items), spec.choices or (), spec.key)
        except ApiError as exc:
            raise ValueError(exc.detail or "Недопустимое значение")
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        raise ValueError("Ожидается true или false")
    if not isinstance(value, str):
        raise ValueError("Ожидается текст")
    value = value.strip()
    if len(value) > 100:
        raise ValueError("Не длиннее 100 символов")
    return value


def normalize_filters(entity: str, raw: Dict[str, Any], actor: Any, errors: Problems) -> Dict[str, Any]:
    """Проверяет фильтры запроса целиком и возвращает очищенные значения. Пустое значение — фильтр не задан. Неизвестный фильтр —
    ошибка (опечатка не должна молча дать «все строки»). Администраторский фильтр организатору недоступен, как и в списке
    мероприятий (403); свой номер указать можно."""
    specs = {f.key: f for f in df.EXPORT_FILTERS[entity]}
    clean: Dict[str, Any] = {}
    for key, value in raw.items():
        field = "filters.%s" % key
        spec = specs.get(key) if isinstance(key, str) else None
        if spec is None:
            allowed = ", ".join(k for k, s in specs.items() if actor.is_admin or not s.admin_only)
            errors.add(field, "Неизвестный фильтр; допустимо: %s" % (allowed or "фильтров нет"))
            continue
        if value is None or (isinstance(value, str) and not value.strip()) or value == []:
            continue
        try:
            normal = _norm_filter(spec, value)
        except ValueError as exc:
            errors.add(field, str(exc))
            continue
        if spec.admin_only and not actor.is_admin:
            if normal != actor.id:
                raise forbidden("Фильтр по организатору доступен администратору")
            continue                         # свой номер: ограничение «только свои» действует и так
        clean[key] = normal
    for spec in specs.values():
        if spec.required and spec.key not in clean:
            errors.add("filters.%s" % spec.key, "Укажите условие «%s»: без него источник не выгрузить" % spec.label)
    return clean


def _where(entity: str, actor: Any, flt: Dict[str, Any], ids: Sequence[int]) -> q.Where:
    """Условия отбора: права (организатор — только своё), фильтры запроса и выделенные строки."""
    w = q.Where()
    tz = zone(None)

    def moment(name: str, end: bool = False):
        return parse_moment(flt.get(name), name, tz, end_of_day=end) if flt.get(name) else None

    if entity == "event":
        w.add("e.deleted_at IS NULL")
        if not actor.is_admin:
            w.add("e.organizer_id = %s" % w.param(actor.id))
        elif "organizer_id" in flt:
            w.add("e.organizer_id = %s" % w.param(flt["organizer_id"]))
        if flt.get("status"):
            w.add("e.status::text = ANY(CAST(%s AS text[]))" % w.param(flt["status"]))
        if flt.get("q"):
            pattern = w.param(q.ilike_pattern(flt["q"]))
            cond = "e.title ILIKE %s OR v.name ILIKE %s" % (pattern, pattern)
            if flt["q"].isdigit() and len(flt["q"]) <= 9:
                cond += " OR e.id = %s" % w.param(int(flt["q"]))
            w.add(cond)
        if moment("date_from"):
            w.add("e.start_at >= %s" % w.param(moment("date_from")))
        if moment("date_to", True):
            w.add("e.start_at <= %s" % w.param(moment("date_to", True)))
        if "category_id" in flt:
            w.add("e.category_id = %s" % w.param(flt["category_id"]))
        if "venue_id" in flt:
            w.add("e.venue_id = %s" % w.param(flt["venue_id"]))
        id_column = "e.id"
    elif entity == "ticket_type":
        w.add("tt.event_id = %s" % w.param(flt["event_id"]))
        if not actor.is_admin:
            w.add("e.organizer_id = %s" % w.param(actor.id))
        id_column = "tt.id"
    elif entity == "order":
        if not actor.is_admin:
            w.add("e.organizer_id = %s" % w.param(actor.id))
        if "event_id" in flt:
            w.add("e.id = %s" % w.param(flt["event_id"]))
        if flt.get("status"):
            w.add("o.status::text = ANY(CAST(%s AS text[]))" % w.param(flt["status"]))
        if moment("date_from"):
            w.add("COALESCE(o.paid_at, o.created_at) >= %s" % w.param(moment("date_from")))
        if moment("date_to", True):
            w.add("COALESCE(o.paid_at, o.created_at) <= %s" % w.param(moment("date_to", True)))
        if flt.get("number"):
            w.add("o.order_number ILIKE %s" % w.param(q.ilike_pattern(flt["number"])))
        id_column = "o.id"
    elif entity == "audit_log":
        if moment("date_from"):
            w.add("a.created_at >= %s" % w.param(moment("date_from")))
        if moment("date_to", True):
            w.add("a.created_at <= %s" % w.param(moment("date_to", True)))
        if "user_id" in flt:
            w.add("a.user_id = %s" % w.param(flt["user_id"]))
        if flt.get("action"):
            w.add("a.action = %s" % w.param(flt["action"]))
        if flt.get("entity_type"):
            w.add("a.entity_type = %s" % w.param(flt["entity_type"]))
        if flt.get("severity"):
            w.add("a.severity = ANY(CAST(%s AS text[]))" % w.param(flt["severity"]))
        id_column = "a.id"
    else:                                                                      # user
        if flt.get("role"):
            w.add("r.code = ANY(CAST(%s AS text[]))" % w.param(flt["role"]))
        if flt.get("q"):
            pattern = w.param(q.ilike_pattern(flt["q"]))
            w.add("u.login ILIKE %s OR u.full_name ILIKE %s OR u.email ILIKE %s" % (pattern, pattern, pattern))
        if "is_active" in flt:
            w.add("u.is_active = %s" % w.param(flt["is_active"]))
        id_column = "u.id"
    if ids:
        w.add("%s = ANY(CAST(%s AS bigint[]))" % (id_column, w.param(list(ids))))
    return w


def build_query(entity: str, keys: Sequence[str], actor: Any, flt: Dict[str, Any], ids: Sequence[int]) -> Tuple[str, str, Dict[str, Any]]:
    """SQL выгрузки: (запрос данных, запрос числа строк, параметры). Столбцы нумеруются c0, c1… в порядке файла; последним идёт
    часовой пояс строки. Имена и выражения берутся только из каталога выше, значения — только параметрами."""
    source = SOURCES[entity]
    expressions: List[str] = []
    needed: List[str] = []
    for key in keys:
        expression, join = source.columns[key]
        expressions.append("%s AS c%d" % (expression, len(expressions)))
        if join and join not in needed:
            needed.append(join)
    where = _where(entity, actor, flt, ids)
    audit_context = (", a.entity_type AS audit_entity, (SELECT setting_key FROM app_setting s WHERE s.id = a.entity_id) AS audit_setting_key"
                     if entity == "audit_log" else "")
    data_sql = "SELECT %s, %s AS tz%s FROM %s %s%s ORDER BY %s" % (
        ", ".join(expressions), source.tz or "NULL::text", audit_context, source.base,
        " ".join(source.joins[j] for j in needed), where.sql(), source.order)
    count_sql = "SELECT count(*) FROM %s%s" % (source.base, where.sql())
    return data_sql, count_sql, where.params


# ---------------------------------------------------------------- значения столбцов

_BUYER_MASKS: Dict[str, Callable[[Any], Any]] = {"buyer_name": author_label, "buyer_email": mask_email, "buyer_phone": mask_phone}


def _converters(entity: str, keys: Sequence[str], admin: bool, as_text: bool) -> List[Optional[Callable[[Any], Any]]]:
    """Преобразования значения столбца перед записью: маска контактов покупателя (не администратору), очистка секретов в снимках
    журнала, подписи перечислений («published» → «Опубликовано») — в файлах для людей; в JSON остаются машинные значения."""
    fields = {f.key: f for f in df.EXPORT_FIELDS[entity]}
    result: List[Optional[Callable[[Any], Any]]] = []
    for key in keys:
        steps: List[Callable[[Any], Any]] = []
        if entity == "order" and not admin and key in _BUYER_MASKS:
            steps.append(_BUYER_MASKS[key])
        if entity == "audit_log" and key in ("old_values", "new_values"):
            steps.append(audit.scrub)
        labels = fields[key].labels
        if as_text and labels:
            steps.append(lambda value, mapping=labels: mapping.get(value, value))

        def apply(value, chain=tuple(steps)):
            if value is None:
                return None
            for step in chain:
                value = step(value)
            return value

        result.append(apply if steps else None)
    return result


def _row_values(row: Any, count: int, converters: Sequence[Optional[Callable[[Any], Any]]],
                entity: str, keys: Sequence[str]) -> List[Any]:
    values = [value if conv is None else conv(value) for value, conv in zip(row[:count], converters)]
    if entity == "audit_log":
        for i, key in enumerate(keys):
            if key in ("old_values", "new_values"):
                values[i] = audit.scrub_snapshot(values[i], row[count + 1], row[count + 2])
    return values


class _Zones:
    """Часовые пояса строк (по городу мероприятия) без повторного разбора названия на каждой строке."""

    def __init__(self) -> None:
        self._cache: Dict[Optional[str], ZoneInfo] = {}

    def get(self, name: Optional[str]) -> ZoneInfo:
        if name not in self._cache:
            self._cache[name] = zone(name)
        return self._cache[name]


# ---------------------------------------------------------------- план выгрузки

@dataclass
class Plan:
    """Всё, что нужно для выгрузки, после проверки запроса. Хранится в параметрах задачи, поэтому фоновая работа не зависит от
    исходного запроса и шаблона (шаблон могли изменить или удалить, пока задача ждала очереди)."""
    entity: str
    fmt: str
    encoding: str
    delimiter: str
    columns: List[str]
    headers: Dict[str, str]
    filters: Dict[str, Any]
    ids: List[int]
    template_id: Optional[int] = None
    scheduled: bool = False
    slot: Optional[str] = None       # какому моменту расписания соответствует запуск (ISO, UTC) — только у запусков по расписанию

    def options(self, ip: Optional[str] = None) -> Dict[str, Any]:
        options = {"format": self.fmt, "encoding": self.encoding, "delimiter": self.delimiter, "columns": self.columns,
                   "headers": self.headers, "filters": self.filters, "ids": self.ids, "selected": len(self.ids),
                   "scheduled": self.scheduled, "ip": ip}
        if self.slot:
            options["scheduled_for"] = self.slot
        return options

    @classmethod
    def of_job(cls, job: Dict[str, Any]) -> "Plan":
        o = job["options"] or {}
        return cls(entity=job["entity_type"], fmt=job["file_format"], encoding=o.get("encoding") or DEFAULT_ENCODING,
                   delimiter=o.get("delimiter") or DEFAULT_DELIMITER, columns=list(o.get("columns") or []),
                   headers=dict(o.get("headers") or {}), filters=dict(o.get("filters") or {}), ids=list(o.get("ids") or []),
                   template_id=job.get("template_id"), scheduled=bool(o.get("scheduled")))

    def out_columns(self) -> List[OutColumn]:
        fields = {f.key: f for f in df.EXPORT_FIELDS[self.entity]}
        return [OutColumn(key, self.headers.get(key) or fields[key].label, fields[key].kind) for key in self.columns]


def check_source(actor: Any, entity: str) -> None:
    """Журнал аудита и пользователей выгружает только администратор (ЭКС-04): остальным — 403, а не пустой файл."""
    if entity in df.ADMIN_ENTITIES and not actor.is_admin:
        raise forbidden(ADMIN_ONLY_SOURCE % df.ENTITY_TITLES[entity])


def _check_event(conn: Connection, actor: Any, event_id: int) -> None:
    """Мероприятие из фильтра существует и принадлежит организатору; чужое неотличимо от несуществующего (404)."""
    row = q.one(conn, "SELECT organizer_id FROM event WHERE id = :id", {"id": event_id})
    if row is None or (not actor.is_admin and row["organizer_id"] != actor.id):
        raise not_found("Мероприятие")


def make_plan(conn: Connection, actor: Any, body: ExportRequest, template: Optional[Dict[str, Any]] = None) -> Plan:
    """Проверка запроса на выгрузку. Порядок: шаблон (404/422) → источник и права (403) → столбцы, формат и фильтры (все ошибки
    полей сразу, 422) → принадлежность мероприятия (404)."""
    if template is None and body.template_id is not None:
        template = templates.usable_template(conn, actor, body.template_id, "export")
    errors = Problems()
    entity = body.entity_type or (template["entity_type"] if template else None)
    if entity is None:
        errors.add("entity_type", "Укажите источник выгрузки или шаблон экспорта")
        errors.raise_if_any()
    if template is not None and template["entity_type"] != entity:
        errors.add("entity_type", "Шаблон «%s» относится к источнику «%s», а запрошен «%s»" % (
            template["name"], df.ENTITY_TITLES[template["entity_type"]], df.ENTITY_TITLES[entity]))
        errors.raise_if_any()
    check_source(actor, entity)

    fmt = body.format or (template["file_format"] if template else DEFAULT_FORMAT)
    encoding = body.encoding or (template["encoding"] if template else DEFAULT_ENCODING)
    delimiter = body.delimiter or (template["delimiter"] if template else DEFAULT_DELIMITER)
    mapping = (template["column_mapping"] if template else None) or {}

    everything = {f.key: f for f in df.EXPORT_FIELDS[entity]}
    visible = df.field_map("export", entity, actor.is_admin)
    keys: List[str] = []
    if body.columns is not None:
        for key in body.columns:
            if key in keys:
                errors.add("columns", "Столбец «%s» указан дважды" % key)
            elif key not in everything:
                errors.add("columns", "Неизвестный столбец «%s»; список — GET /export/columns?entity_type=%s" % (key, entity))
            elif key not in visible:
                errors.add("columns", "Столбец «%s» доступен только администратору" % key)
            else:
                keys.append(key)
    elif mapping:
        wanted = {v for v in mapping.values() if isinstance(v, str)}
        keys = [k for k in visible if k in wanted]                 # порядок задаёт каталог (JSONB порядок ключей не хранит)
        if not keys:
            errors.add("template_id", "В шаблоне нет столбцов, доступных вам: выберите столбцы в запросе")
    else:
        keys = df.default_columns(entity, actor.is_admin)
    if fmt == "pdf" and len(keys) > PDF_MAX_COLUMNS:
        errors.add("columns", "В PDF помещается не более %d столбцов: уберите лишние или выберите CSV или XLSX" % PDF_MAX_COLUMNS)

    flt = normalize_filters(entity, body.filters, actor, errors)
    errors.raise_if_any()
    if "event_id" in flt:
        _check_event(conn, actor, flt["event_id"])
    return Plan(entity=entity, fmt=fmt, encoding=encoding, delimiter=delimiter, columns=keys,
                headers=df.export_headers(keys, mapping, entity, actor.is_admin), filters=flt, ids=list(body.ids or []),
                template_id=template["id"] if template else None)


# ---------------------------------------------------------------- имя файла и описание условий

def file_name_for(entity: str, fmt: str, when: Optional[datetime] = None) -> str:
    """«Мероприятия_2026-12-01_15-30.csv»: источник и время создания по Москве."""
    moment = when or datetime.now(zone(None))
    return "%s_%s.%s" % (df.ENTITY_TITLES[entity].replace(" ", "_"), moment.strftime("%Y-%m-%d_%H-%M"), fmt)


def describe_filters(entity: str, filters: Dict[str, Any], selected: int = 0) -> str:
    """Условия выгрузки словами — для подзаголовка PDF и сообщений: «Статус: Опубликовано; Начало не раньше: 2026-12-01»."""
    labels = {f.key: f.label for f in df.EXPORT_FILTERS[entity]}
    parts = []
    for key, value in filters.items():
        names = _FILTER_LABELS.get((entity, key), {})
        shown = ", ".join(names.get(v, str(v)) for v in value) if isinstance(value, list) else names.get(value, value)
        if isinstance(shown, bool):
            shown = "да" if shown else "нет"
        parts.append("%s: %s" % (labels.get(key, key), shown))
    if selected:
        parts.append("выделенных строк: %d" % selected)
    return "; ".join(parts)


def content_disposition(name: str) -> str:
    """Заголовок скачивания с русским именем файла по RFC 5987/6266: запасное ASCII-имя для старых клиентов и filename* для остальных."""
    stem, dot, extension = name.rpartition(".")
    fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", unicodedata.normalize("NFKD", stem or name).encode("ascii", "ignore").decode("ascii"))
    fallback = (fallback.strip("_.") or "export") + (dot + re.sub(r"[^A-Za-z0-9]", "", extension) if dot else "")
    return "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (fallback, quote(name, safe=""))


def human_size(size: int) -> str:
    if size < 1024:
        return "%d Б" % size
    if size < 1024 * 1024:
        return ("%.1f КБ" % (size / 1024)).replace(".", ",")
    return ("%.1f МБ" % (size / 1024 / 1024)).replace(".", ",")


def columns_info(entity: str, admin: bool) -> Dict[str, Any]:
    """Ответ метода 91: каталог столбцов и фильтров источника плюс форматы, разделители и пределы PDF."""
    body = df.columns_description(entity, admin)
    body["delimiters"] = list(DELIMITER_CHOICES)
    body["limits"] = {"pdf_max_rows": PDF_MAX_ROWS, "pdf_max_columns": PDF_MAX_COLUMNS, "preview_rows": PREVIEW_ROWS,
                      "max_rows": EXPORT_MAX_ROWS}
    return body


# ---------------------------------------------------------------- запуск (метод 92)

def _check_pdf_rows(conn: Connection, actor: Any, plan: Plan) -> None:
    """В PDF строки раскладываются по страницам в памяти, поэтому их не больше PDF_MAX_ROWS: ошибка возвращается при запуске,
    а не после долгого ожидания «ошибочной» задачи."""
    if plan.fmt != "pdf":
        return
    _, count_sql, params = build_query(plan.entity, plan.columns, actor, plan.filters, plan.ids)
    total = q.scalar(conn, count_sql, params)
    if total > PDF_MAX_ROWS:
        errors = Problems()
        errors.add("format", "В PDF можно выгрузить не более %d строк, по вашим условиям их %d: выберите CSV или XLSX либо сузьте фильтры"
                   % (PDF_MAX_ROWS, total))
        errors.raise_if_any()


def start(user: Any, body: ExportRequest) -> Dict[str, Any]:
    """Ставит выгрузку в очередь. Всё, что можно проверить сразу, проверяется здесь (ответ 422 со списком полей), а не в задаче."""
    def work(conn: Connection) -> Tuple[int, str]:
        plan = make_plan(conn, user, body)
        _check_pdf_rows(conn, user, plan)
        name = file_name_for(plan.entity, plan.fmt)
        return jobs.create(conn, user.id, "export", plan.entity, name, plan.fmt, plan.template_id, plan.options(user.ip)), name

    job_id, name = run_tx(work, user_id=user.id, ip=user.ip)
    runner.submit(run_export_job, job_id)
    return {"id": job_id, "status": "queued", "progress_percent": 0, "rows_total": 0, "file_name": name}


def preview(user: Any, body: ExportRequest) -> Dict[str, Any]:
    """Шаг «Предпросмотр» мастера (ЭКС-03): первые три строки в том виде, как они попадут в файл, и общее число строк. Задача не
    создаётся, файл не пишется."""
    def work(conn: Connection):
        plan = make_plan(conn, user, body)
        data_sql, count_sql, params = build_query(plan.entity, plan.columns, user, plan.filters, plan.ids)
        total = q.scalar(conn, count_sql, params)
        rows = conn.execute(text(data_sql + " LIMIT %d" % PREVIEW_ROWS), params).fetchall()
        return plan, total, rows

    plan, total, rows = run_tx(work, readonly=True, isolation="REPEATABLE READ")
    columns = plan.out_columns()
    converters = _converters(plan.entity, plan.columns, user.is_admin, plan.fmt != "json")
    zones = _Zones()
    decimal = "." if plan.fmt == "csv" and plan.delimiter == "," else ","
    cells = []
    for row in rows:
        values = _row_values(row, len(columns), converters, plan.entity, plan.columns)
        tz = zones.get(row[len(columns)])
        cells.append([None if v is None else to_text(v, c.kind, tz, decimal) for c, v in zip(columns, values)])
    return {"entity_type": plan.entity, "title": df.ENTITY_TITLES[plan.entity], "format": plan.fmt, "encoding": plan.encoding,
            "delimiter": plan.delimiter if plan.fmt == "csv" else None, "file_name": file_name_for(plan.entity, plan.fmt),
            "columns": plan.columns, "headers": [c.header for c in columns], "rows": cells, "rows_total": total}


def schedule(conn: Connection, template: Dict[str, Any], actor: Actor, slot: Optional[datetime] = None) -> int:
    """Запуск по расписанию (ЭКС-06): задача создаётся от имени владельца шаблона по сохранённым настройкам и без фильтров,
    то есть выгружается источник целиком в пределах прав владельца. Ограничение «не больше трёх задач» не применяется:
    расписание не должно молча пропускать запуски. Возвращает номер задачи; в очередь её ставит вызывающий после фиксации."""
    body = ExportRequest(template_id=template["id"])
    plan = make_plan(conn, actor, body, template=template)
    plan.scheduled = True
    plan.slot = slot.astimezone(timezone.utc).isoformat() if slot else None
    return jobs.create(conn, actor.id, "export", plan.entity, file_name_for(plan.entity, plan.fmt), plan.fmt, plan.template_id,
                       plan.options(None), limit=False)


# ---------------------------------------------------------------- фоновая работа

def load_actor(user_id: int) -> Optional[Actor]:
    """Пользователь задачи по состоянию на момент выполнения: отключённый или удалённый выгружать не может."""
    row = run_tx(lambda c: q.one(c, """
        SELECT u.id, r.code AS role, u.is_active, u.deleted_at FROM user_account u JOIN user_role r ON r.id = u.role_id
         WHERE u.id = :id""", {"id": user_id}), readonly=True)
    if row is None or not row["is_active"] or row["deleted_at"] is not None:
        return None
    return Actor(id=row["id"], is_admin=row["role"] == ROLE_ADMIN)


class _Refused(Exception):
    """Выгрузку нельзя выполнять: учётная запись отключена или права изменились после запуска."""


class _Run:
    """Одно выполнение задачи экспорта."""

    def __init__(self, job: Dict[str, Any]):
        self.id = job["id"]
        self.user_id = job["user_id"]
        self.plan = Plan.of_job(job)
        self.options = job["options"] or {}
        self.total = 0
        self.rows = 0
        self.info = None

    # -- итоги

    def fail(self, message: str) -> None:
        """Задача завершается ошибкой, недописанный файл удаляется: у пользователя не бывает «половинчатого» результата."""
        jobs.remove_files(self.id)
        jobs.finish(self.id, "failed", rows_total=self.total, rows_ok=self.rows, rows_failed=0,
                    result={"message": message, "errors_total": 0})
        self._audit("failed", message=message)

    def _audit(self, status: str, **extra: Any) -> None:
        sensitive = self.plan.entity in df.ADMIN_ENTITIES
        audit.write_separate(self.user_id, "export", "import_job", self.id, "warning" if status != "done" or sensitive else "info",
                             new={"status": status, "entity": self.plan.entity, "format": self.plan.fmt, "rows": self.rows,
                                  "columns": self.plan.columns, "filters": self.plan.filters, **extra},
                             ip=self.options.get("ip"))

    # -- порядок работы

    def execute(self) -> None:
        try:
            self._run()
        except Cancelled:
            self.fail(CANCELLED_MESSAGE)
        except FileProblem as exc:
            self.fail(exc.message)
        except _Refused as exc:
            self.fail(str(exc))
        except Exception:       # noqa: BLE001 - ошибка БД, диска или самой программы: файл удаляется, причина — в журнале сервера
            log.exception("Выгрузка %s: ошибка при выполнении", self.id)
            self.fail(UNEXPECTED_MESSAGE)

    def _run(self) -> None:
        plan = self.plan
        actor = load_actor(self.user_id)
        if actor is None:
            raise _Refused(ACCOUNT_MESSAGE)
        if plan.entity in df.ADMIN_ENTITIES and not actor.is_admin:
            raise _Refused(ADMIN_ONLY_SOURCE % df.ENTITY_TITLES[plan.entity] + ": права пользователя изменились после запуска")
        path = jobs.result_path(self.id, plan.fmt)
        jobs.job_dir(self.id, create=True)
        columns = plan.out_columns()
        data_sql, count_sql, params = build_query(plan.entity, plan.columns, actor, plan.filters, plan.ids)
        converters = _converters(plan.entity, plan.columns, actor.is_admin, plan.fmt != "json")
        subtitle = "Сформировано %s" % datetime.now(zone(None)).strftime("%d.%m.%Y %H:%M")
        described = describe_filters(plan.entity, plan.filters, len(plan.ids))
        if described:
            subtitle += ". Условия — " + described

        def work(conn: Connection) -> None:
            self.rows = 0                           # транзакция может повториться (40001): счёт и файл начинаются заново
            self.total = q.scalar(conn, count_sql, params)
            if self.total > EXPORT_MAX_ROWS:
                raise FileProblem("Слишком много строк (%d): в один файл — не больше %d. Сузьте фильтры" % (self.total, EXPORT_MAX_ROWS),
                                  "too_many_rows")
            if plan.fmt == "pdf" and self.total > PDF_MAX_ROWS:
                raise FileProblem("В PDF можно выгрузить не более %d строк, по условиям их %d: выберите CSV или XLSX" % (PDF_MAX_ROWS, self.total),
                                  "too_many_rows")
            if jobs.progress(self.id, 0, 0, 0, self.total):
                raise Cancelled()
            zones = _Zones()
            width = len(columns)
            with open_writer(path, plan.fmt, columns, plan.encoding, plan.delimiter, df.ENTITY_TITLES[plan.entity], subtitle) as writer:
                result = conn.execute(text(data_sql).execution_options(yield_per=BATCH_SIZE), params)
                for chunk in result.partitions(BATCH_SIZE):         # размер указан явно: без него драйвер отдаёт всё одним пакетом
                    for row in chunk:
                        writer.write(_row_values(row, width, converters, plan.entity, plan.columns), zones.get(row[width]))
                    self.rows += len(chunk)
                    percent = self.rows * 100 // max(self.total, 1)
                    if jobs.progress(self.id, self.rows, 0, percent, self.total):
                        raise Cancelled()
            self.info = writer.info

        run_tx(work, readonly=True, isolation="REPEATABLE READ", timeout_ms=EXPORT_TIMEOUT_MS)
        size = path.stat().st_size
        message = "Выгружено строк: %d, размер файла — %s." % (self.rows, human_size(size))
        if not self.rows:
            message = "По выбранным условиям строк нет: файл содержит только заголовки."
        if self.info is not None and self.info.lossy_rows:
            message += " В %d строках символы, которых нет в кодировке Windows-1251, заменены на «?»." % self.info.lossy_rows
        if self.info is not None and self.info.truncated_cells:
            message += " Слишком длинных значений обрезано: %d." % self.info.truncated_cells
        done = jobs.finish(self.id, "done", rows_total=self.total, rows_ok=self.rows, rows_failed=0,
                           result={"message": message, "errors_total": 0, "file_size": size})
        if not done:                                # задачу успели закрыть (например, восстановлением): файл уже не нужен
            jobs.remove_files(self.id)
            return
        self._audit("done", file_size=size, scheduled=self.plan.scheduled)


def run_export_job(job_id: int) -> None:
    """Файл защищён на всё время работы, независимо от статуса строки БД."""
    with fslocks.job_lock(job_id):
        _run_export_job(job_id)


def _run_export_job(job_id: int) -> None:
    job = jobs.claim(job_id)
    if job is None:
        return
    try:
        _Run(job).execute()
    except Exception:       # noqa: BLE001 - сбой самого завершения (например, БД недоступна): задачу подберёт восстановление при старте
        log.exception("Выгрузка %s: не удалось записать итог задачи", job_id)
        jobs.remove_files(job_id)


# ---------------------------------------------------------------- скачивание (метод 97)

def download(conn: Connection, user: Any, job_id: int) -> Tuple[Path, Dict[str, Any]]:
    """Файл результата. Чужая задача — 404 (как и несуществующая); до готовности — 409; у ошибочной задачи файла нет (404)."""
    row = jobs.row_of(conn, user, job_id)
    if row["job_type"] != "export":
        raise ApiError(404, "not_found", HTTP_TITLES[404], "У задачи импорта нет файла результата: есть только отчёт об ошибках (GET /jobs/%d/report)" % job_id)
    if row["status"] in jobs.ACTIVE:
        raise conflict("Выгрузка ещё выполняется: дождитесь статуса «Завершена»", "job_not_ready")
    if row["status"] != "done":
        raise ApiError(404, "not_found", HTTP_TITLES[404], "Файла нет: выгрузка завершилась ошибкой или была отменена")
    path = jobs.result_path(job_id, row["file_format"])
    if not path.is_file():
        raise ApiError(404, "file_expired", HTTP_TITLES[404], "Файл удалён по сроку хранения (%d сут.): запустите выгрузку заново" % EXPORT_KEEP_DAYS)
    return path, row
