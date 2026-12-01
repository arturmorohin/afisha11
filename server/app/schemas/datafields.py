"""Словарь полей импорта и экспорта (приложение Г.9, методы 84–97).

Один перечень полей нужен трём местам, и описывать его в каждом отдельно значило бы получить расхождения («в шаблоне поле
есть, а выгрузка о нём не знает»):

* проверка шаблонов (методы 84–88): сопоставление «колонка файла → поле» может содержать только поля из этого словаря;
* мастер экспорта (метод 91): клиент строит список столбцов и фильтры из ответа сервера, а не из собственной копии;
* автосопоставление при импорте (метод 89): названия колонок файла сравниваются с подписями и синонимами полей.

Здесь нет ни SQL, ни обращений к БД: словарь — чистые данные и несколько функций над ними, поэтому его можно проверять
обычными тестами. Выражения SQL для столбцов выгрузки лежат в службе экспорта под теми же ключами (тест следит,
чтобы наборы совпадали).

Порядок столбцов выгрузки задаётся порядком в этом словаре. Шаблон хранит сопоставление в столбце JSONB, а JSONB
не сохраняет порядок ключей, поэтому порядок, выбранный в шаблоне, восстановить нельзя; единый порядок из словаря
делает файлы одного вида одинаковыми по структуре, что для выгрузок даже удобнее.
"""
import difflib
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

TEMPLATE_TYPES = ("import", "export")
IMPORT_ENTITIES = ("event",)
EXPORT_ENTITIES = ("event", "ticket_type", "order", "audit_log", "user")
ADMIN_ENTITIES = ("audit_log", "user")           # выгрузка журнала и пользователей — только администратору (ЭКС-04)
IMPORT_FORMATS = ("csv", "xlsx", "json")         # ИМП-01
EXPORT_FORMATS = ("csv", "xlsx", "json", "pdf")  # ЭКС-01
ENCODINGS = ("utf-8", "utf-8-sig", "cp1251")     # UTF-8, UTF-8 с BOM, Windows-1251
IMPORT_MODES = ("valid_only", "all_or_nothing")  # ИМП-05

ENTITY_TITLES = {
    "event": "Мероприятия",
    "ticket_type": "Продажи по типам билетов",
    "order": "Заказы",
    "audit_log": "Журнал аудита",
    "user": "Пользователи",
}

DEFAULT_DURATION_HOURS = 2     # окончание не указано в файле — мероприятие длится два часа

EVENT_STATUS_LABELS = {"draft": "Черновик", "published": "Опубликовано", "cancelled": "Отменено", "finished": "Завершено"}
ORDER_STATUS_LABELS = {"new": "Ожидает оплаты", "paid": "Оплачен", "completed": "Выполнен", "cancelled": "Отменён", "refunded": "Возврат"}
PAYMENT_LABELS = {"card": "Карта", "sbp": "СБП", "wallet": "Кошелёк"}
SEVERITY_LABELS = {"info": "Информация", "warning": "Предупреждение", "error": "Ошибка", "security": "Безопасность"}
ROLE_LABELS = {"user": "Пользователь", "organizer": "Организатор", "moderator": "Модератор", "admin": "Администратор"}


@dataclass(frozen=True)
class DataField:
    """Поле для импорта или столбец для экспорта."""
    key: str                                  # имя поля (в сопоставлении и в параметре columns)
    label: str                                # подпись по умолчанию (заголовок столбца в файле)
    group: str                                # связанная сущность: «Мероприятие», «Площадка»… (группировка в мастере)
    kind: str = "text"                        # text | integer | number | money | datetime (до минуты) | timestamp (до секунды) | boolean | list
    description: str = ""
    default: bool = True                      # отмечен в мастере по умолчанию
    admin_only: bool = False                  # столбец доступен только администратору
    required: bool = False                    # для импорта: без поля строку не создать
    synonyms: Tuple[str, ...] = ()            # для автосопоставления: как это поле называют в файлах
    labels: Optional[Dict[str, str]] = None   # для перечислений: значение → подпись (в файлах для людей)


@dataclass(frozen=True)
class FilterSpec:
    """Фильтр источника экспорта: что клиент может передать в запросе и что из этого обязательно."""
    key: str
    label: str
    kind: str = "text"
    required: bool = False
    choices: Optional[Tuple[str, ...]] = None
    admin_only: bool = False


# ---------------------------------------------------------------- импорт мероприятий

_EVENT = "Мероприятие"

IMPORT_FIELDS: Dict[str, List[DataField]] = {"event": [
    DataField("title", "Название", _EVENT, description="До 200 исходных символов; без краевых пробелов — от 5 до 120", required=True,
              synonyms=("название", "наименование", "название мероприятия", "заголовок", "мероприятие", "событие",
                        "title", "name", "event", "event name")),
    DataField("start_at", "Начало", _EVENT, "datetime", required=True,
              description="Дата и время: 2026-12-20 19:00 или 20.12.2026 19:00; без часового пояса — время города площадки. Должно быть в будущем",
              synonyms=("начало", "дата начала", "дата и время начала", "время начала", "дата", "дата и время", "старт",
                        "start", "start at", "start date", "start time", "begin", "datetime", "date")),
    DataField("venue_id", "Площадка", "Площадка", required=True,
              description="Номер площадки из справочника или её название (если названий несколько — нужен номер)",
              synonyms=("площадка", "место", "место проведения", "локация", "номер площадки", "id площадки",
                        "venue", "venue id", "venue name", "place", "location")),
    DataField("end_at", "Окончание", _EVENT, "datetime", default=True,
              description="Формат как у начала; позже начала, не более 14 суток. Не указано — два часа от начала",
              synonyms=("окончание", "конец", "дата окончания", "дата и время окончания", "время окончания", "финиш",
                        "end", "end at", "end date", "end time", "finish")),
    DataField("category_id", "Категория", "Категория",
              description="Номер или название категории; не указана — «Другое»",
              synonyms=("категория", "рубрика", "раздел", "номер категории", "id категории",
                        "category", "category id", "category name")),
    DataField("description", "Описание", _EVENT, description="От 20 до 5000 символов; пусто — без описания (его нужно добавить до публикации)",
              synonyms=("описание", "описание мероприятия", "подробности", "текст", "description", "details", "about")),
    DataField("age_limit", "Возраст", _EVENT, "integer", description="0, 6, 12, 16 или 18 (можно «12+»); не указан — 0",
              synonyms=("возраст", "возрастное ограничение", "возрастной ценз", "ограничение", "age", "age limit", "age restriction")),
    DataField("image_url", "Афиша", _EVENT, description="Ссылка http/https до 500 символов",
              synonyms=("афиша", "изображение", "картинка", "постер", "ссылка на изображение", "ссылка на афишу",
                        "image", "image url", "poster", "picture", "photo")),
    DataField("interests", "Интересы", "Интересы", "list", description="Названия или номера интересов через запятую, «;» или «|» (до 10)",
              synonyms=("интересы", "теги", "метки", "interests", "tags", "interest ids")),
]}


# ---------------------------------------------------------------- экспорт

_EVT, _CAT, _VEN, _CITY = "Мероприятие", "Категория", "Площадка", "Город"
_TIK, _SAL, _ORG, _ORD, _BUY, _CMP = "Билеты и продажи", "Продажи", "Организатор", "Заказ", "Покупатель", "Состав заказа"

EXPORT_FIELDS: Dict[str, List[DataField]] = {
    "event": [
        DataField("id", "Номер", _EVT, "integer"),
        DataField("title", "Название", _EVT),
        DataField("status", "Статус", _EVT, labels=EVENT_STATUS_LABELS),
        DataField("start_at", "Начало", _EVT, "datetime", description="Местное время города площадки"),
        DataField("end_at", "Окончание", _EVT, "datetime", description="Местное время города площадки"),
        DataField("age_limit", "Возраст", _EVT, "integer", default=False),
        DataField("description", "Описание", _EVT, default=False),
        DataField("image_url", "Афиша (ссылка)", _EVT, default=False),
        DataField("published_at", "Опубликовано", _EVT, "timestamp", default=False),
        DataField("created_at", "Создано", _EVT, "timestamp", default=False),
        DataField("updated_at", "Изменено", _EVT, "timestamp", default=False),
        DataField("is_external", "Из внешнего источника", _EVT, "boolean", default=False),
        DataField("category_name", "Категория", _CAT),
        DataField("venue_name", "Площадка", _VEN),
        DataField("venue_address", "Адрес площадки", _VEN, default=False),
        DataField("venue_capacity", "Вместимость площадки", _VEN, "integer", default=False),
        DataField("city_name", "Город", _CITY),
        DataField("interests", "Интересы", "Интересы", "list", default=False, description="Названия через «; »"),
        DataField("ticket_types_count", "Типов билетов", _TIK, "integer", default=False),
        DataField("tickets_total", "Билетов в продаже", _TIK, "integer", description="Сумма по активным типам"),
        DataField("tickets_available", "Осталось билетов", _TIK, "integer"),
        DataField("tickets_sold", "Продано", _TIK, "integer", description="Оплаченные и выполненные заказы"),
        DataField("tickets_reserved", "В резерве", _TIK, "integer", default=False, description="Заказы, ожидающие оплаты"),
        DataField("revenue", "Выручка, руб.", _TIK, "money", description="Оплаченные и выполненные заказы; возвраты не входят"),
        DataField("price_min", "Цена от, руб.", _TIK, "money", default=False),
        DataField("price_max", "Цена до, руб.", _TIK, "money", default=False),
        DataField("rating_avg", "Средняя оценка", "Отзывы и просмотры", "number", default=False),
        DataField("rating_count", "Отзывов", "Отзывы и просмотры", "integer", default=False),
        DataField("views_count", "Просмотров", "Отзывы и просмотры", "integer", default=False),
        DataField("organizer_id", "Номер организатора", _ORG, "integer", default=False, admin_only=True),
        DataField("organizer_name", "Организатор", _ORG, default=False, admin_only=True),
    ],
    "ticket_type": [
        DataField("id", "Номер", "Тип билета", "integer", default=False),
        DataField("name", "Тип билета", "Тип билета"),
        DataField("price", "Цена, руб.", "Тип билета", "money"),
        DataField("quantity_total", "Всего билетов", "Тип билета", "integer"),
        DataField("quantity_available", "Осталось", "Тип билета", "integer"),
        DataField("is_active", "В продаже", "Тип билета", "boolean"),
        DataField("max_per_order", "Максимум в заказе", "Тип билета", "integer", default=False),
        DataField("sales_start_at", "Начало продаж", "Тип билета", "datetime", default=False),
        DataField("sales_end_at", "Окончание продаж", "Тип билета", "datetime", default=False),
        DataField("description", "Пояснение", "Тип билета", default=False),
        DataField("sold", "Продано", _SAL, "integer"),
        DataField("reserved", "В резерве", _SAL, "integer"),
        DataField("revenue", "Выручка, руб.", _SAL, "money"),
        DataField("sold_percent", "Продано, %", _SAL, "number"),
        DataField("event_id", "Номер мероприятия", _EVT, "integer", default=False),
        DataField("event_title", "Мероприятие", _EVT),
        DataField("event_start_at", "Начало мероприятия", _EVT, "datetime", default=False),
    ],
    "order": [
        DataField("order_number", "Номер заказа", _ORD),
        DataField("status", "Статус", _ORD, labels=ORDER_STATUS_LABELS),
        DataField("created_at", "Создан", _ORD, "timestamp"),
        DataField("paid_at", "Оплачен", _ORD, "timestamp"),
        DataField("cancelled_at", "Отменён", _ORD, "timestamp", default=False),
        DataField("cancel_reason", "Причина отмены", _ORD, default=False),
        DataField("payment_method", "Способ оплаты", _ORD, default=False, labels=PAYMENT_LABELS),
        DataField("total_amount", "Сумма, руб.", _ORD, "money"),
        DataField("tickets_count", "Билетов", _CMP, "integer"),
        DataField("items", "Состав заказа", _CMP, description="Тип билета × количество"),
        DataField("ticket_codes", "Коды билетов", _CMP, "list", default=False, description="Через «; »"),
        DataField("event_id", "Номер мероприятия", _EVT, "integer", default=False),
        DataField("event_title", "Мероприятие", _EVT),
        DataField("event_start_at", "Начало мероприятия", _EVT, "datetime", default=False),
        DataField("venue_name", "Площадка", _VEN, default=False),
        DataField("buyer_name", "Покупатель", _BUY, description="Организатору — «Иван П.»"),
        DataField("buyer_email", "Почта покупателя", _BUY, description="Организатору — в маске: i***@example.com"),
        DataField("buyer_phone", "Телефон покупателя", _BUY, default=False, description="Организатору — в маске"),
    ],
    "audit_log": [
        DataField("id", "Номер", "Запись", "integer"),
        DataField("created_at", "Время", "Запись", "timestamp"),
        DataField("action", "Действие", "Запись"),
        DataField("entity_type", "Объект", "Запись"),
        DataField("entity_id", "Номер объекта", "Запись", "integer"),
        DataField("severity", "Важность", "Запись", labels=SEVERITY_LABELS),
        DataField("ip_address", "Адрес", "Запись"),
        DataField("user_id", "Номер пользователя", "Пользователь", "integer", default=False),
        DataField("user_login", "Логин", "Пользователь"),
        DataField("old_values", "Было", "Изменение", default=False, description="JSON"),
        DataField("new_values", "Стало", "Изменение", default=False, description="JSON"),
    ],
    "user": [
        DataField("id", "Номер", "Пользователь", "integer"),
        DataField("login", "Логин", "Пользователь"),
        DataField("full_name", "Имя", "Пользователь"),
        DataField("email", "Почта", "Пользователь"),
        DataField("phone", "Телефон", "Пользователь", default=False),
        DataField("role", "Роль", "Пользователь", labels=ROLE_LABELS),
        DataField("city_name", "Город", _CITY, default=False),
        DataField("is_active", "Активен", "Пользователь", "boolean"),
        DataField("two_factor_enabled", "Двухфакторная проверка", "Пользователь", "boolean", default=False),
        DataField("created_at", "Зарегистрирован", "Пользователь", "timestamp"),
        DataField("last_login_at", "Последний вход", "Пользователь", "timestamp", default=False),
        DataField("deleted_at", "Удалён", "Пользователь", "timestamp", default=False),
    ],
}

EXPORT_FILTERS: Dict[str, List[FilterSpec]] = {
    "event": [
        FilterSpec("status", "Статус", "choice", choices=tuple(EVENT_STATUS_LABELS)),
        FilterSpec("q", "Поиск по названию или площадке"),
        FilterSpec("date_from", "Начало не раньше", "date"),
        FilterSpec("date_to", "Начало не позже", "date"),
        FilterSpec("category_id", "Категория", "integer"),
        FilterSpec("venue_id", "Площадка", "integer"),
        FilterSpec("organizer_id", "Организатор", "integer", admin_only=True),
    ],
    "ticket_type": [
        FilterSpec("event_id", "Мероприятие", "integer", required=True),
    ],
    "order": [
        FilterSpec("event_id", "Мероприятие", "integer"),
        FilterSpec("status", "Статус заказа", "choice", choices=tuple(ORDER_STATUS_LABELS)),
        FilterSpec("date_from", "Оплачен не раньше", "date"),
        FilterSpec("date_to", "Оплачен не позже", "date"),
        FilterSpec("number", "Номер заказа"),
    ],
    "audit_log": [
        FilterSpec("date_from", "С даты", "date"),
        FilterSpec("date_to", "По дату", "date"),
        FilterSpec("user_id", "Пользователь", "integer"),
        FilterSpec("action", "Действие"),
        FilterSpec("entity_type", "Объект"),
        FilterSpec("severity", "Важность", "choice", choices=tuple(SEVERITY_LABELS)),
    ],
    "user": [
        FilterSpec("role", "Роль", "choice", choices=("user", "organizer", "moderator", "admin")),
        FilterSpec("q", "Поиск по логину, имени или почте"),
        FilterSpec("is_active", "Активные", "boolean"),
    ],
}


# ---------------------------------------------------------------- выборки из словаря

def entities_for(template_type: str) -> Tuple[str, ...]:
    return IMPORT_ENTITIES if template_type == "import" else EXPORT_ENTITIES


def formats_for(template_type: str) -> Tuple[str, ...]:
    return IMPORT_FORMATS if template_type == "import" else EXPORT_FORMATS


def fields_for(template_type: str, entity: str, admin: bool = True) -> List[DataField]:
    """Поля сущности для импорта или экспорта; не администратору столбцы «только администратору» не показываются."""
    table = IMPORT_FIELDS if template_type == "import" else EXPORT_FIELDS
    return [f for f in table.get(entity, []) if admin or not f.admin_only]


def field_map(template_type: str, entity: str, admin: bool = True) -> Dict[str, DataField]:
    return {f.key: f for f in fields_for(template_type, entity, admin)}


def default_columns(entity: str, admin: bool = True) -> List[str]:
    return [f.key for f in fields_for("export", entity, admin) if f.default]


def filters_for(entity: str, admin: bool = True) -> List[FilterSpec]:
    return [f for f in EXPORT_FILTERS.get(entity, []) if admin or not f.admin_only]


def required_import_fields(entity: str = "event") -> List[str]:
    return [f.key for f in IMPORT_FIELDS[entity] if f.required]


def columns_description(entity: str, admin: bool = True) -> Dict[str, Any]:
    """Ответ метода 91: столбцы по связанным сущностям и фильтры источника."""
    fields = fields_for("export", entity, admin)
    groups: List[Dict[str, Any]] = []
    index: Dict[str, Dict[str, Any]] = {}
    for f in fields:
        group = index.get(f.group)
        if group is None:
            group = index[f.group] = {"name": f.group, "columns": []}
            groups.append(group)
        group["columns"].append({"key": f.key, "label": f.label, "kind": f.kind, "default": f.default,
                                 "description": f.description or None})
    return {
        "entity_type": entity,
        "title": ENTITY_TITLES[entity],
        "groups": groups,
        "default_columns": [f.key for f in fields if f.default],
        "filters": [{"key": f.key, "label": f.label, "kind": f.kind, "required": f.required,
                     "choices": list(f.choices) if f.choices else None} for f in filters_for(entity, admin)],
        "formats": list(EXPORT_FORMATS),
        "encodings": list(ENCODINGS),
    }


# ---------------------------------------------------------------- кодировка и разделитель

_ENCODING_ALIASES = {
    "utf-8": "utf-8", "utf8": "utf-8", "utf 8": "utf-8",
    "utf-8-sig": "utf-8-sig", "utf8-sig": "utf-8-sig", "utf-8 bom": "utf-8-sig", "utf-8 с bom": "utf-8-sig", "utf-8-bom": "utf-8-sig",
    "cp1251": "cp1251", "windows-1251": "cp1251", "win-1251": "cp1251", "cp-1251": "cp1251", "1251": "cp1251", "windows1251": "cp1251",
}


def normalize_encoding(value: Any) -> Optional[str]:
    """Название кодировки в виде, который принимает БД (utf-8, utf-8-sig, cp1251); незнакомое — None."""
    if not isinstance(value, str):
        return None
    return _ENCODING_ALIASES.get(value.strip().lower())


def normalize_delimiter(value: Any) -> Optional[str]:
    """Разделитель CSV — один символ. «tab» и «\\t» означают табуляцию; буквы, цифры, кавычки и переводы строк не годятся."""
    if not isinstance(value, str):
        return None
    if value.lower() in ("tab", "\\t"):
        return "\t"
    if len(value) != 1 or value in "\"'\r\n" or value.isalnum():
        return None
    return value


# ---------------------------------------------------------------- автосопоставление колонок файла (ИМП-03)

_SPLIT_RE = re.compile(r"[\s_\-./\\:;,()«»\"'*]+")


def normalize_header(value: Any) -> str:
    """Название колонки для сравнения: без регистра, без «ё», без знаков и лишних пробелов («Start_At» → «start at»)."""
    text = str(value if value is not None else "").replace("﻿", "").strip().lower().replace("ё", "е")
    return " ".join(part for part in _SPLIT_RE.split(text) if part)


def _names(f: DataField) -> List[str]:
    return [normalize_header(n) for n in (f.key, f.label) + f.synonyms]


def auto_mapping(headers: Sequence[Any], entity: str = "event") -> Dict[str, Optional[str]]:
    """Подбор поля для каждой колонки файла: {колонка: поле или None}.

    Три прохода от надёжного к приблизительному: 1) название колонки совпало с ключом, подписью или синонимом поля;
    2) в названии колонки целиком содержится длинный синоним («Дата начала мероприятия» → start_at);
    3) названия похожи (difflib, опечатки: «Названиe»). Одно поле получает одну колонку — первую подходящую; остальные
    колонки остаются несопоставленными, пользователь укажет поле вручную."""
    fields = IMPORT_FIELDS[entity]
    result: Dict[str, Optional[str]] = {}
    keys = [str(h) if h is not None else "" for h in headers]
    for key in keys:
        result.setdefault(key, None)
    taken: Dict[str, str] = {}            # поле → колонка

    def assign(column: str, field_key: str) -> None:
        if result.get(column) is None and field_key not in taken:
            result[column] = field_key
            taken[field_key] = column

    normalized = {key: normalize_header(key) for key in result}
    for column, norm in normalized.items():                         # 1. точное совпадение
        if not norm:
            continue
        for f in fields:
            if norm in _names(f):
                assign(column, f.key)
                break
    for column, norm in normalized.items():                         # 2. синоним внутри названия колонки
        if result[column] is not None or not norm:
            continue
        best: Optional[Tuple[int, str]] = None
        for f in fields:
            if f.key in taken:
                continue
            for name in _names(f):
                if len(name) >= 6 and re.search(r"(?<!\w)%s(?!\w)" % re.escape(name), norm):
                    if best is None or len(name) > best[0]:
                        best = (len(name), f.key)
        if best:
            assign(column, best[1])
    free = {name: f.key for f in fields if f.key not in taken for name in _names(f)}
    for column, norm in normalized.items():                         # 3. похожие названия
        if result[column] is not None or not norm or not free:
            continue
        match = difflib.get_close_matches(norm, list(free), n=1, cutoff=0.8)
        if match and free[match[0]] not in taken:
            assign(column, free[match[0]])
    return result


def missing_required(mapping: Dict[str, Optional[str]], entity: str = "event") -> List[str]:
    """Обязательные поля, которым не сопоставлена ни одна колонка (ИМП-02: «Далее» неактивна, пока их нет)."""
    used = {v for v in mapping.values() if v}
    return [k for k in required_import_fields(entity) if k not in used]


def check_mapping(template_type: str, entity: str, mapping: Dict[str, Any], admin: bool = True) -> List[Dict[str, str]]:
    """Проверка сопоставления «колонка → поле» для шаблона: ошибки в виде [{field, message}].

    Колонка — непустая строка до 100 знаков; поле — из словаря для этой сущности; одно поле сопоставляется одной колонкой.
    Для шаблона импорта обязательные поля не требуются (шаблон можно сохранить частично заполненным: проверка полноты
    выполняется при запуске импорта). Для шаблона экспорта «колонка» — заголовок столбца в файле."""
    problems: List[Dict[str, str]] = []
    allowed = field_map(template_type, entity, admin)
    seen: Dict[str, str] = {}
    for column, target in mapping.items():
        where = "column_mapping.%s" % column
        if not isinstance(column, str) or not column.strip():
            problems.append({"field": "column_mapping", "message": "Название колонки не может быть пустым"})
            continue
        if len(column) > 100:
            problems.append({"field": where, "message": "Название колонки — не длиннее 100 символов"})
            continue
        if not isinstance(target, str) or target not in allowed:
            hint = ", ".join(allowed)
            problems.append({"field": where, "message": "Неизвестное поле «%s»; допустимо: %s" % (target, hint)
                             if isinstance(target, str) else "Поле указывается строкой; допустимо: %s" % hint})
            continue
        if target in seen:
            problems.append({"field": where, "message": "Поле «%s» уже сопоставлено колонке «%s»" % (target, seen[target])})
            continue
        seen[target] = column
    return problems


def export_headers(columns: Iterable[str], mapping: Optional[Dict[str, str]], entity: str, admin: bool = True) -> Dict[str, str]:
    """Заголовки столбцов выгрузки: из сопоставления шаблона («заголовок → поле»), иначе — подписи по умолчанию."""
    by_field = {target: column for column, target in (mapping or {}).items() if isinstance(target, str)}
    fields = field_map("export", entity, admin)
    return {key: by_field.get(key) or fields[key].label for key in columns if key in fields}
