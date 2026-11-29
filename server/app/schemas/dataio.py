"""Схемы шаблонов, импорта, экспорта и задач (приложение Г.9, методы 84–97).

Модели проверяют каждое поле отдельно (длина, допустимые значения, формат) и возвращают сразу все ошибки полей. Связи между
полями — какой формат допустим для импорта, какие источники доступны не администратору, какие поля можно сопоставить —
проверяет служба: ей нужны тип шаблона и роль пользователя.
"""
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core import cron
from .common import FieldError, Loose
from .organizer import AGE_LIMITS, AGE_MESSAGE
from . import datafields as df

NAME_MESSAGE = "Название — от 3 символов"
NAME_MAX = 100
TYPE_MESSAGE = "Тип шаблона — import (импорт) или export (экспорт)"
ENTITY_MESSAGE = "Источник данных — одно из: %s" % ", ".join(df.EXPORT_ENTITIES)
FORMAT_MESSAGE = "Формат файла — одно из: %s" % ", ".join(df.EXPORT_FORMATS)
ENCODING_MESSAGE = "Кодировка — utf-8, utf-8-sig (UTF-8 с BOM) или cp1251 (Windows-1251)"
DELIMITER_MESSAGE = "Разделитель — один символ, например ; , | или табуляция (tab)"
MAPPING_MESSAGE = "Сопоставление — объект вида {\"Колонка в файле\": \"поле\"}"
CRON_MAX = 50


def _name_rule(value):
    if not isinstance(value, str) or len(value.strip()) < 3:
        raise ValueError(NAME_MESSAGE)
    value = value.strip()
    if len(value) > NAME_MAX:
        raise ValueError("Название — не длиннее %d символов" % NAME_MAX)
    return value


def _choice_rule(options, message):
    def rule(value):
        if not isinstance(value, str) or value.strip().lower() not in options:
            raise ValueError(message)
        return value.strip().lower()
    return rule


def _encoding_rule(value):
    encoding = df.normalize_encoding(value)
    if encoding is None:
        raise ValueError(ENCODING_MESSAGE)
    return encoding


def _delimiter_rule(value):
    delimiter = df.normalize_delimiter(value)
    if delimiter is None:
        raise ValueError(DELIMITER_MESSAGE)
    return delimiter


def _cron_rule(value):
    """Пусто — расписания нет. Иначе — полная проверка: пять полей, дни недели как в cron, не чаще раза в 5 минут."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(cron.FORMAT_MESSAGE)
    value = " ".join(value.split())
    if not value:
        return None
    if len(value) > CRON_MAX:
        raise ValueError("Расписание — не длиннее %d символов" % CRON_MAX)
    try:
        cron.validate(value)
    except cron.CronError as exc:
        raise ValueError(str(exc))
    return value


def _mapping_rule(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(MAPPING_MESSAGE)
    return value


class _Strict(BaseModel):
    """Лишние поля — ошибка: опечатка в названии поля не должна молча пропадать."""
    model_config = ConfigDict(extra="forbid")


class TemplateIn(_Strict):
    """Шаблон: сохранённые настройки мастера импорта или экспорта."""
    name: str = Field(description="Название: от 3 до 100 символов; не повторяется среди ваших шаблонов того же типа", examples=["Афиша на неделю"])
    template_type: str = Field(description="import — шаблон импорта, export — шаблон экспорта", examples=["export"])
    entity_type: str = Field(description="Источник данных. Импорт — event (мероприятия). Экспорт — event, ticket_type (продажи по мероприятию), order, "
                                         "audit_log и user (последние два — только администратору)", examples=["event"])
    file_format: str = Field("csv", description="csv, xlsx, json; для экспорта ещё pdf", examples=["csv"])
    column_mapping: Dict[str, Any] = Field(default_factory=dict,
                                           description="Сопоставление {колонка в файле: поле}. Импорт: поля мероприятия (title, start_at, venue_id…). "
                                                       "Экспорт: заголовок столбца → поле выгрузки; порядок столбцов задаёт сервер "
                                                       "(см. GET /export/columns)",
                                           examples=[{"Название": "title", "Начало": "start_at", "Площадка": "venue_id"}])
    delimiter: str = Field(";", description="Разделитель CSV: один символ (; , | или tab)")
    encoding: str = Field("utf-8", description="utf-8, utf-8-sig (UTF-8 с BOM) или cp1251 (Windows-1251)")
    schedule_cron: Optional[str] = Field(None, description="Расписание автоэкспорта, cron из пяти полей по московскому времени "
                                                           "(«0 3 * * 1» — по понедельникам в 03:00). Только для экспорта; не чаще раза в 5 минут",
                                         examples=["0 3 * * 1"])
    is_active: bool = Field(True, description="Шаблон доступен для выбора; у неактивного шаблона расписание не выполняется")
    shared: bool = Field(False, description="Общий шаблон (без владельца) — виден всем организаторам, изменяет только администратор. "
                                            "Создать общий шаблон может только администратор")

    _v_name = field_validator("name", mode="before")(_name_rule)
    _v_type = field_validator("template_type", mode="before")(_choice_rule(df.TEMPLATE_TYPES, TYPE_MESSAGE))
    _v_entity = field_validator("entity_type", mode="before")(_choice_rule(df.EXPORT_ENTITIES, ENTITY_MESSAGE))
    _v_format = field_validator("file_format", mode="before")(_choice_rule(df.EXPORT_FORMATS, FORMAT_MESSAGE))
    _v_mapping = field_validator("column_mapping", mode="before")(_mapping_rule)
    _v_delimiter = field_validator("delimiter", mode="before")(_delimiter_rule)
    _v_encoding = field_validator("encoding", mode="before")(_encoding_rule)
    _v_cron = field_validator("schedule_cron", mode="before")(_cron_rule)


class TemplatePut(TemplateIn):
    """Полная замена настроек шаблона (PUT). Тип и источник менять нельзя: они определяют смысл сопоставления;
    их можно не передавать (останутся прежними) или передать прежними."""
    template_type: Optional[str] = Field(None, description="Менять нельзя; если передан — должен совпасть с прежним")
    entity_type: Optional[str] = Field(None, description="Менять нельзя; если передан — должен совпасть с прежним")
    shared: Optional[bool] = Field(None, description="Менять нельзя: общий шаблон остаётся общим, личный — личным")


class TemplateOut(Loose):
    """Шаблон в ответе: настройки плюс владелец, права на шаблон, ближайший запуск и версия (ETag)."""
    id: int
    name: str
    template_type: str
    entity_type: str
    entity_title: str = Field(description="Название источника для людей: «Мероприятия», «Заказы»…")
    file_format: str
    column_mapping: Dict[str, Any]
    delimiter: str
    encoding: str
    schedule_cron: Optional[str] = None
    next_run_at: Optional[datetime] = Field(None, description="Ближайший автозапуск; пусто, если расписания нет или шаблон не активен")
    is_active: bool
    owner_id: Optional[int] = Field(None, description="Владелец; null — общий шаблон")
    owner_login: Optional[str] = None
    is_shared: bool = Field(description="Общий шаблон (без владельца)")
    can_edit: bool = Field(description="Вы можете изменить и удалить шаблон")
    created_at: datetime
    updated_at: datetime
    etag: str = Field(description="Версия: передайте в If-Match при PUT и DELETE, чтобы не затереть чужую правку")


# ---------------------------------------------------------------- импорт (методы 89, 90)

IMPORT_FORMAT_MESSAGE = "Формат файла — csv, xlsx или json"
MODE_MESSAGE = "Режим ошибок — valid_only (только корректные строки) или all_or_nothing (всё или ничего)"
OPTIONS_MESSAGE = "Параметры импорта — JSON-объект вида {\"mode\": \"valid_only\", \"mapping\": {...}}"


def _optional(rule):
    """Необязательное поле: «не передано» (None) проходит как есть, остальное проверяется правилом."""
    def wrapper(value):
        return None if value is None else rule(value)
    return wrapper


def _optional_mapping(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(MAPPING_MESSAGE)
    return value


def _default_age(value):
    if value is None:
        return None
    if isinstance(value, bool) or value not in AGE_LIMITS:
        raise ValueError(AGE_MESSAGE)
    return value


class ImportDefaults(_Strict):
    """Значения для строк, где колонка не сопоставлена или ячейка пуста. Так, например, весь файл можно загрузить на одну площадку,
    если в нём нет колонки «Площадка»."""
    venue_id: Optional[int] = Field(None, ge=1, description="Номер площадки по умолчанию (обязательное поле: можно не сопоставлять колонку)",
                                    examples=[7])
    category_id: Optional[int] = Field(None, ge=1, description="Номер категории по умолчанию; не указан — «Другое»", examples=[1])
    age_limit: Optional[int] = Field(None, description="Возрастное ограничение по умолчанию: 0, 6, 12, 16 или 18; не указано — 0", examples=[12])

    _v_age = field_validator("age_limit", mode="before")(_default_age)


class ImportOptions(_Strict):
    """Параметры импорта: поле `options` в multipart-запросе (JSON-строка)."""
    format: Optional[str] = Field(None, description="csv, xlsx или json; не указан — берётся из шаблона или расширения файла", examples=["csv"])
    encoding: Optional[str] = Field(None, description="Кодировка CSV и JSON: utf-8 (по умолчанию), utf-8-sig или cp1251", examples=["utf-8"])
    delimiter: Optional[str] = Field(None, description="Разделитель CSV: один символ (по умолчанию «;»), tab — табуляция", examples=[";"])
    mode: str = Field("valid_only", description="valid_only — записать строки без ошибок (по умолчанию); all_or_nothing — при любой ошибке "
                                                "не записывать ничего", examples=["valid_only"])
    mapping: Optional[Dict[str, Any]] = Field(None, description="Сопоставление {колонка файла: поле}. Не передано — берётся из шаблона, а без шаблона "
                                                                "подбирается автоматически по названиям колонок",
                                              examples=[{"Название": "title", "Начало": "start_at", "Площадка": "venue_id"}])
    defaults: ImportDefaults = Field(default_factory=ImportDefaults, description="Значения по умолчанию для пустых ячеек")
    template_id: Optional[int] = Field(None, ge=1, description="Шаблон импорта: из него берутся формат, кодировка, разделитель и сопоставление, "
                                                               "если они не переданы в запросе")

    _v_format = field_validator("format", mode="before")(_optional(_choice_rule(df.IMPORT_FORMATS, IMPORT_FORMAT_MESSAGE)))
    _v_encoding = field_validator("encoding", mode="before")(_optional(_encoding_rule))
    _v_delimiter = field_validator("delimiter", mode="before")(_optional(_delimiter_rule))
    _v_mode = field_validator("mode", mode="before")(_choice_rule(df.IMPORT_MODES, MODE_MESSAGE))
    _v_mapping = field_validator("mapping", mode="before")(_optional_mapping)


class ImportFieldOut(BaseModel):
    key: str = Field(examples=["start_at"])
    label: str = Field(examples=["Начало"])
    required: bool
    kind: str = Field(examples=["datetime"])
    description: str = Field(examples=["Дата и время: 2026-12-20 19:00 или 20.12.2026 19:00"])


class RowErrorOut(BaseModel):
    """Одна ошибка строки файла: где (строка, колонка), что за поле, какое было значение и почему не подошло."""
    row: Optional[int] = Field(None, description="Номер строки в файле (для JSON — номер записи); пусто для ошибок всего файла", examples=[57])
    column: Optional[str] = Field(None, description="Колонка файла", examples=["Начало"])
    field: Optional[str] = Field(None, description="Поле мероприятия", examples=["start_at"])
    value: Optional[str] = Field(None, description="Значение из файла", examples=["2020-01-01 10:00"])
    message: str = Field(examples=["Начало должно быть в будущем"])


class PreviewRowOut(BaseModel):
    row: int = Field(description="Номер строки в файле", examples=[2])
    cells: List[Optional[str]] = Field(description="Значения по колонкам заголовка")
    errors: List[FieldError] = Field(default_factory=list, description="Ошибки этой строки; пусто — строка будет загружена")


class ImportPreview(Loose):
    """Результат проверки файла без записи в БД (экран «Проверка» мастера импорта)."""
    file_name: Optional[str] = None
    format: str
    encoding: str
    delimiter: Optional[str] = Field(None, description="Разделитель CSV; для других форматов пусто")
    suggested_delimiter: Optional[str] = Field(None, description="Если в CSV одна колонка, вероятный разделитель; иначе пусто")
    headers: List[str] = Field(description="Названия колонок файла")
    rows_total: int = Field(description="Строк с данными в файле (пустые строки не считаются)")
    mapping: Dict[str, Optional[str]] = Field(description="Сопоставление {колонка: поле}; null — колонка не используется")
    auto_mapped: bool = Field(description="Сопоставление подобрано автоматически (в запросе его не было)")
    template_id: Optional[int] = None
    fields: List[ImportFieldOut] = Field(description="Поля мероприятия, которым можно сопоставить колонки")
    missing_required: List[str] = Field(description="Обязательные поля без колонки и без значения по умолчанию")
    can_continue: bool = Field(description="Можно запускать импорт: все обязательные поля сопоставлены")
    checked: bool = Field(description="Строки проверены; false, пока не сопоставлены обязательные поля")
    sample: List[PreviewRowOut] = Field(description="Первые строки файла с результатом проверки каждой")
    rows_ok: int = Field(description="Строк без ошибок")
    rows_failed: int = Field(description="Строк с ошибками")
    errors_total: int = Field(description="Всего ошибок (в строке их может быть несколько)")
    errors: List[RowErrorOut] = Field(description="Первые ошибки; полный отчёт — запрос с параметром report=true")
    truncated: bool = Field(description="Список errors неполный")
    warnings: List[str] = Field(default_factory=list, description="Подсказки: колонки без сопоставления, вероятный разделитель")


class ImportStarted(BaseModel):
    """Ответ на запуск импорта: задача поставлена в очередь, ход выполнения — метод GET /jobs/{id}."""
    id: int = Field(examples=[12])
    status: str = Field(examples=["queued"])
    progress_percent: int = Field(examples=[0])
    rows_total: int = Field(examples=[0])


class JobOut(Loose):
    """Задача импорта или экспорта: статус, ход выполнения и итог."""
    id: int
    job_type: str = Field(description="import или export")
    job_type_label: str
    entity_type: str
    entity_title: str
    file_name: Optional[str] = None
    file_format: str
    status: str = Field(description="queued, running, done, failed или rolled_back")
    status_label: str
    progress_percent: int
    rows_total: int
    rows_ok: int
    rows_failed: int
    message: Optional[str] = Field(None, description="Итог словами: что сделано и что пошло не так")
    errors_total: int = Field(0, description="Всего ошибок в отчёте")
    has_report: bool = Field(description="Есть отчёт об ошибках (GET /jobs/{id}/report)")
    has_file: bool = Field(description="Есть файл результата (GET /jobs/{id}/file)")
    cancel_requested: bool = Field(description="Отмена запрошена, задача ещё завершается")
    can_cancel: bool = Field(description="Задачу можно отменить")
    template_id: Optional[int] = None
    template_name: Optional[str] = None
    user_id: int
    user_login: str
    options: Dict[str, Any] = Field(default_factory=dict, description="Параметры запуска (формат, режим, сопоставление, фильтры)")
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    duration_seconds: Optional[float] = None


# ---------------------------------------------------------------- экспорт (методы 91, 92)

EXPORT_COLUMNS_MAX = 60
EXPORT_IDS_MAX = 10_000
COLUMNS_MESSAGE = "Столбцы — список ключей, например [\"title\", \"start_at\"] (список ключей — GET /export/columns)"
FILTERS_MESSAGE = "Фильтры — объект вида {\"status\": \"published\", \"date_from\": \"2026-12-01\"}"
IDS_MESSAGE = "Выделенные строки — список положительных номеров, например [12, 15, 31]"


def _columns_rule(value):
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(COLUMNS_MESSAGE)
    if not value:
        raise ValueError("Выберите хотя бы один столбец")
    if len(value) > EXPORT_COLUMNS_MAX:
        raise ValueError("Столбцов — не больше %d" % EXPORT_COLUMNS_MAX)
    return [v.strip() for v in value]


def _filters_rule(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(FILTERS_MESSAGE)
    return value


def _ids_rule(value):
    if value is None:
        return None
    if not isinstance(value, list) or any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in value):
        raise ValueError(IDS_MESSAGE)
    if not value:
        raise ValueError("Список выделенных строк пуст: уберите поле ids, если нужны все строки")
    if len(value) > EXPORT_IDS_MAX:
        raise ValueError("Выделено слишком много строк (больше %d): воспользуйтесь фильтром" % EXPORT_IDS_MAX)
    return sorted(set(value))


class ExportRequest(_Strict):
    """Запуск выгрузки (метод 92): что выгружать, с какими условиями, какие столбцы и в каком виде."""
    entity_type: Optional[str] = Field(None, description="Источник: event (мероприятия), ticket_type (продажи по типам билетов одного мероприятия), "
                                                         "order (заказы с билетами и мероприятием), audit_log и user (только администратору). "
                                                         "Не указан — берётся из шаблона", examples=["event"])
    template_id: Optional[int] = Field(None, ge=1, description="Шаблон экспорта: формат, кодировка, разделитель и столбцы берутся из него, "
                                                               "если не переданы в запросе")
    format: Optional[str] = Field(None, description="csv (по умолчанию), xlsx, json или pdf", examples=["csv"])
    encoding: Optional[str] = Field(None, description="Только для CSV: utf-8-sig (по умолчанию: файл сразу правильно открывается в Excel), utf-8 или cp1251",
                                    examples=["utf-8-sig"])
    delimiter: Optional[str] = Field(None, description="Только для CSV: один символ (по умолчанию «;»), tab — табуляция", examples=[";"])
    columns: Optional[List[str]] = Field(None, description="Ключи столбцов в нужном порядке (GET /export/columns). Не переданы — столбцы шаблона, "
                                                           "а без шаблона — отмеченные по умолчанию", examples=[["title", "start_at", "venue_name", "tickets_sold", "revenue"]])
    filters: Dict[str, Any] = Field(default_factory=dict, description="Условия отбора строк; допустимые ключи для источника — в ответе GET /export/columns "
                                                                       "(filters). Пример: {\"status\": \"published\", \"date_from\": \"2026-12-01\"}",
                                    examples=[{"status": "published", "date_from": "2026-12-01"}])
    ids: Optional[List[int]] = Field(None, description="Номера выделенных строк: выгружаются только они (и только если подходят под фильтры)")
    preview: bool = Field(False, description="true — ничего не запускать, а вернуть первые три строки и общее число строк (шаг «Предпросмотр» мастера)")

    _v_entity = field_validator("entity_type", mode="before")(_optional(_choice_rule(df.EXPORT_ENTITIES, ENTITY_MESSAGE)))
    _v_format = field_validator("format", mode="before")(_optional(_choice_rule(df.EXPORT_FORMATS, FORMAT_MESSAGE)))
    _v_encoding = field_validator("encoding", mode="before")(_optional(_encoding_rule))
    _v_delimiter = field_validator("delimiter", mode="before")(_optional(_delimiter_rule))
    _v_columns = field_validator("columns", mode="before")(_columns_rule)
    _v_filters = field_validator("filters", mode="before")(_filters_rule)
    _v_ids = field_validator("ids", mode="before")(_ids_rule)


class ExportColumnOut(BaseModel):
    key: str = Field(examples=["start_at"])
    label: str = Field(description="Заголовок столбца в файле по умолчанию", examples=["Начало"])
    kind: str = Field(description="text, integer, number, money, datetime, timestamp, boolean или list", examples=["datetime"])
    default: bool = Field(description="Отмечен в мастере по умолчанию")
    description: Optional[str] = None


class ExportGroupOut(BaseModel):
    name: str = Field(description="Связанная сущность: «Мероприятие», «Площадка», «Покупатель»…", examples=["Площадка"])
    columns: List[ExportColumnOut]


class ExportFilterOut(BaseModel):
    key: str = Field(examples=["status"])
    label: str
    kind: str = Field(description="text, integer, date, choice или boolean", examples=["choice"])
    required: bool
    choices: Optional[List[str]] = None


class ExportColumns(Loose):
    """Источник экспорта для мастера: столбцы по связанным сущностям, фильтры, форматы и пределы."""
    entity_type: str
    title: str
    groups: List[ExportGroupOut]
    default_columns: List[str]
    filters: List[ExportFilterOut]
    formats: List[str]
    encodings: List[str]
    delimiters: List[str] = Field(description="Разделители CSV для списка выбора (tab — табуляция)")
    limits: Dict[str, int] = Field(description="pdf_max_rows и pdf_max_columns — пределы формата PDF; preview_rows — строк в предпросмотре")


class ExportStarted(ImportStarted):
    """Ответ на запуск выгрузки: задача поставлена в очередь, ход выполнения — метод GET /jobs/{id}, файл — GET /jobs/{id}/file."""
    file_name: str = Field(description="Имя файла, под которым он будет скачан", examples=["Мероприятия_2026-12-01_15-30.csv"])


class ExportPreview(Loose):
    """Предпросмотр выгрузки: заголовки, первые строки в том виде, как они попадут в файл, и общее число строк."""
    entity_type: str
    title: str
    format: str
    encoding: str
    delimiter: Optional[str] = Field(None, description="Разделитель CSV; для других форматов пусто")
    file_name: str
    columns: List[str] = Field(description="Ключи столбцов в порядке файла")
    headers: List[str] = Field(description="Заголовки столбцов в файле")
    rows: List[List[Optional[str]]] = Field(description="Первые строки (до трёх) в виде текста")
    rows_total: int = Field(description="Сколько строк будет в файле")
