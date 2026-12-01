"""Импорт мероприятий из файла (ИМП-01…ИМП-09, БП-33; приложение Г.9, методы 89 и 90).

Путь файла по шагам мастера.

1. Предпросмотр (метод 89). Сервер читает файл потоком, подбирает сопоставление колонок, проверяет каждую строку и возвращает
   заголовки, первые строки и ошибки с номером строки, колонкой, значением и причиной. В БД при этом ничего не пишется.
2. Запуск (метод 90). Файл сохраняется в каталог задачи, создаётся запись import_job со статусом «в очереди», и работа уходит
   в фоновый поток. Клиент сразу получает номер задачи и дальше опрашивает метод 94.
3. Фоновая работа в два прохода:
   * проход 1 — проверка: файл читается ещё раз, каждая строка разбирается и проверяется теми же правилами, что и форма
     мероприятия (приложение И). Ошибки копятся в отчёте. Это чтение, в БД ничего не меняется;
   * проход 2 — запись: одна транзакция, мероприятия вставляются пакетами по 1 000 строк (ИМП-06). После каждого пакета
     обновляется прогресс (отдельным подключением, чтобы клиент видел его до фиксации основной транзакции) и проверяется
     отметка отмены. Последний оператор транзакции переводит задачу в «выполнена», поэтому «готово» и данные появляются
     одновременно: задача не может «зависнуть» в статусе «выполняется» при уже записанных данных.

Почему строки проверяются в Python до вставки, а не отлавливаются ошибками БД. Ошибку базы данных не привязать к строке
файла, а откат одной строки внутри транзакции потребовал бы точки сохранения на каждую из 100 000 строк. Проверка в Python
даёт точное сообщение для каждой строки, а те ограничения БД, которые она не может предвидеть (например, площадку удалили
между проверкой и записью), срабатывают как «непредвиденная ошибка»: откатываются все пакеты и задача получает статус
rolled_back, как требует ИМП-06.

Режимы ошибок (ИМП-05, БП-33). «Только корректные» (по умолчанию): строки с ошибками пропускаются и попадают в отчёт, остальные
записываются. «Всё или ничего»: при любой ошибке не записывается ничего; задача получает статус rolled_back, а отчёт
указывает строки (проход 2 не начинается вовсе, так что откатывать нечего).

Повторный запуск того же файла не создаёт дубликатов: мероприятие с тем же названием, на той же площадке и с тем же началом
у того же организатора считается уже существующим, и такая строка попадает в отчёт с причиной «уже есть».
"""
import logging
import os
import re
import shutil
import uuid
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from math import isfinite
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy.engine import Connection

from ..core.context import get_settings
from ..core import fslocks
from ..core.errors import ApiError, HTTP_TITLES, unprocessable
from ..db import sql as q
from ..db.session import run_tx
from ..jobs import runner
from ..schemas import datafields as df
from ..schemas.dataio import ImportOptions
from ..schemas.organizer import (AGE_LIMITS, AGE_MESSAGE, DESCRIPTION_MAX, DESCRIPTION_MESSAGE, DESCRIPTION_MIN, MAX_DURATION_DAYS,
                                 MAX_INTERESTS, TITLE_MAX, TITLE_MESSAGE, TITLE_MIN, TITLE_RAW_MESSAGE, event_strip, _image_rule as image_rule)
from . import audit, jobs, templates
from .catalog import DEFAULT_TZ, zone
from .organizer import Problems, venue_of
from .tabular import MAX_FILE_BYTES, FileProblem, Row, Table, open_table

log = logging.getLogger("afisha.import")

BATCH_SIZE = 1000                  # ИМП-06: строк в одном пакете записи
PROGRESS_EVERY = 1000              # как часто при проверке обновляется прогресс и читается отметка отмены
CHECK_SHARE = 30                   # доля шкалы прогресса (%) на проверку файла; остальное — запись
PREVIEW_ROWS = 10                  # строк файла в предпросмотре
PREVIEW_ERRORS = 200               # ошибок в ответе предпросмотра (полный отчёт — report=true)
WRITE_TIMEOUT_MS = 10 * 60 * 1000  # предел времени одного оператора записи (пакета)
UPLOAD_CHUNK = 1024 * 1024

TITLE_BLANK = "Название не указано (от 5 до 120 символов)"
START_BLANK = "Начало не указано"
VENUE_BLANK = "Площадка не указана"
DATETIME_MESSAGE = "Дата и время — например, 2026-12-20 19:00 или 20.12.2026 19:00"
TIME_REQUIRED = "Укажите не только дату, но и время — например, 2026-12-20 19:00"
FUTURE_MESSAGE = "Начало должно быть в будущем"
END_ORDER_MESSAGE = "Окончание должно быть позже начала"
DURATION_MESSAGE = "Мероприятие не может длиться дольше %d дней" % MAX_DURATION_DAYS
DESCRIPTION_LONG = "Описание — не длиннее %d символов" % DESCRIPTION_MAX
IMAGE_MESSAGE = "Ссылка на изображение должна начинаться с http:// или https:// (до 500 символов)"
CANCELLED_MESSAGE = "Отменено пользователем: изменения не сохранены"
UNEXPECTED_MESSAGE = "Непредвиденная ошибка при записи: все изменения отменены. Повторите импорт; если ошибка повторяется, сообщите администратору"
ALREADY_EXISTS = "Такое мероприятие уже есть (№ %d): название, площадка и время начала совпадают"
REPEATED_IN_FILE = "Повтор строки %d: название, площадка и время начала совпадают"

_EXTENSIONS = {".csv": "csv", ".xlsx": "xlsx", ".json": "json"}
_DMY = re.compile(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})(?:[ T,]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$")
_INT = re.compile(r"^[+-]?\d{1,12}$")
_TOKEN_SPLIT = re.compile(r"[,;|]")


class Cancelled(Exception):
    """Пользователь отменил задачу: транзакция откатывается, задача получает статус rolled_back."""


class _Stale(Exception):
    """Задача уже не «выполняется» (её завершили иначе): данные откатываются, чтобы не остаться без записи о задаче."""


# ---------------------------------------------------------------- значения ячеек

def cell_text(value: Any) -> Optional[str]:
    """Значение ячейки строкой без пробелов по краям; пусто — None. У XLSX и JSON значения бывают числами, датами и списками."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.replace("﻿", "").strip()
        return text or None
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, float):
        if not isfinite(value):
            return None
        return str(int(value)) if value == int(value) else repr(value)
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S" if value.second else "%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return ", ".join(t for t in (cell_text(v) for v in value) if t) or None
    return str(value).strip() or None


def shorten(text: Optional[str], limit: int = 200) -> Optional[str]:
    if text is None or len(text) <= limit:
        return text
    return text[:limit - 1] + "…"


def parse_int(value: Any) -> Optional[int]:
    """Целое число из ячейки («7», 7, 7.0, «7,0»); всё остальное — None (это не номер)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if isfinite(value) and value == int(value) else None
    text = cell_text(value)
    if text is None:
        return None
    text = text.replace(" ", "").replace(" ", "")
    if text.endswith((".0", ",0")):
        text = text[:-2]
    return int(text) if _INT.match(text) else None


def parse_datetime(value: Any, tz: ZoneInfo) -> Tuple[Optional[datetime], Optional[str]]:
    """Момент времени из ячейки: (значение с часовым поясом, None) или (None, сообщение). Время без пояса — местное время города
    площадки; «2026-12-20 19:00», «2026-12-20T19:00+03:00» и «20.12.2026 19:00» понимаются, одна дата без времени — нет."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        return None, TIME_REQUIRED
    else:
        text = cell_text(value)
        if text is None:
            return None, DATETIME_MESSAGE
        match = _DMY.match(text)
        if match:
            day, month, year, hour, minute, second = match.groups()
            if hour is None:
                return None, TIME_REQUIRED
            try:
                moment = datetime(int(year), int(month), int(day), int(hour), int(minute), int(second or 0))
            except ValueError:
                return None, DATETIME_MESSAGE
        else:
            if ":" not in text:
                return None, TIME_REQUIRED if re.match(r"^\d{4}-?\d{2}-?\d{2}$", text) else DATETIME_MESSAGE
            try:
                moment = datetime.fromisoformat(text)
            except ValueError:
                return None, DATETIME_MESSAGE
    return (moment if moment.tzinfo is not None else moment.replace(tzinfo=tz)), None


def norm_name(text: str) -> str:
    """Название для сравнения: без регистра, без «ё», лишние пробелы схлопнуты."""
    return " ".join(text.split()).casefold().replace("ё", "е")


def tokens_of(value: Any) -> List[str]:
    """Список значений из ячейки: массив JSON или строка «Джаз; Рок | 3»."""
    if value is None:
        return []
    parts = value if isinstance(value, (list, tuple)) else _TOKEN_SPLIT.split(cell_text(value) or "")
    return [t for t in (cell_text(p) for p in parts) if t]


# ---------------------------------------------------------------- справочники для проверки строк

@dataclass
class Venue:
    id: int
    name: str
    city: str
    tz: ZoneInfo


class Lookups:
    """Справочники, нужные для проверки строк. Читаются один раз за задачу: для 100 000 строк запрос на каждую строку был бы
    слишком долгим, а сами справочники невелики (площадки, категории, интересы, будущие мероприятия организатора)."""

    def __init__(self) -> None:
        self.now: datetime
        self.venues: Dict[int, Venue] = {}
        self.venues_by_name: Dict[str, List[Venue]] = {}
        self.categories: Dict[int, str] = {}
        self.categories_by_name: Dict[str, int] = {}
        self.default_category: Optional[int] = None
        self.interests: Dict[int, str] = {}
        self.interests_by_name: Dict[str, List[int]] = {}
        self.existing: Dict[Tuple[str, int, datetime], int] = {}

    @classmethod
    def load(cls, conn: Connection, user_id: int) -> "Lookups":
        lk = cls()
        lk.now = q.scalar(conn, "SELECT CURRENT_TIMESTAMP")
        for r in q.rows(conn, """SELECT v.id, v.name, c.name AS city, c.timezone
                                   FROM venue v JOIN city c ON c.id = v.city_id WHERE v.deleted_at IS NULL"""):
            venue = Venue(r["id"], r["name"], r["city"], zone(r["timezone"]))
            lk.venues[venue.id] = venue
            lk.venues_by_name.setdefault(norm_name(venue.name), []).append(venue)
        for r in q.rows(conn, "SELECT id, name, slug FROM category ORDER BY id"):
            lk.categories[r["id"]] = r["name"]
            lk.categories_by_name.setdefault(norm_name(r["name"]), r["id"])
            if r["slug"] == "other":
                lk.default_category = r["id"]
        for r in q.rows(conn, "SELECT id, name FROM interest ORDER BY id"):
            lk.interests[r["id"]] = r["name"]
            lk.interests_by_name.setdefault(norm_name(r["name"]), []).append(r["id"])
        # Повторы ищем среди будущих мероприятий организатора: начало строки файла должно быть в будущем, так что прошедшие
        # мероприятия повторами быть не могут, а набор остаётся небольшим.
        for r in q.rows(conn, """SELECT id, title, venue_id, start_at FROM event
                                  WHERE organizer_id = :u AND deleted_at IS NULL AND start_at > CURRENT_TIMESTAMP""", {"u": user_id}):
            lk.existing.setdefault((r["title"].casefold(), r["venue_id"], r["start_at"]), r["id"])
        return lk


# ---------------------------------------------------------------- разбор одной строки

class RowParser:
    """Строка файла → мероприятие для вставки или список ошибок. Правила и тексты те же, что у формы мероприятия (приложение И)."""

    def __init__(self, lookups: Lookups, headers: Sequence[str], columns: Dict[str, int], defaults: Dict[str, Any]):
        self.lk = lookups
        self.headers = list(headers)
        self.columns = dict(columns)            # поле → номер колонки
        self.defaults = dict(defaults)
        self.seen: Dict[Tuple[str, int, datetime], int] = {}

    def _raw(self, cells: Sequence[Any], key: str) -> Any:
        i = self.columns.get(key)
        return cells[i] if i is not None and i < len(cells) else None

    def parse(self, row: Row, check_duplicates: bool = True) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        errors: List[Dict[str, Any]] = []
        cells = row.cells

        def fail(key: str, message: str, raw: Any = None) -> None:
            i = self.columns.get(key)
            errors.append({"row": row.number, "column": self.headers[i] if i is not None and i < len(self.headers) else None,
                           "field": key, "value": shorten(cell_text(raw)), "message": message})

        # название
        raw = self._raw(cells, "title")
        title = (event_strip(raw) or None) if isinstance(raw, str) else cell_text(raw)
        if title is None:
            fail("title", TITLE_BLANK)
        elif isinstance(raw, str) and len(raw) > 200:
            fail("title", TITLE_RAW_MESSAGE, raw)
            title = None
        else:
            if not TITLE_MIN <= len(title) <= TITLE_MAX:
                fail("title", TITLE_MESSAGE, raw)
                title = None

        # площадка (по ней определяется часовой пояс времени начала)
        venue = self._venue(cells, fail)
        tz = venue.tz if venue else zone(DEFAULT_TZ)

        # начало и окончание
        start = end = None
        raw_start, raw_end = self._raw(cells, "start_at"), self._raw(cells, "end_at")
        if cell_text(raw_start) is None and not isinstance(raw_start, (datetime, date)):
            fail("start_at", START_BLANK)
        else:
            start, problem = parse_datetime(raw_start, tz)
            if problem:
                fail("start_at", problem, raw_start)
            elif start <= self.lk.now:
                fail("start_at", FUTURE_MESSAGE, raw_start)
        if cell_text(raw_end) is None and not isinstance(raw_end, (datetime, date)):
            if start is not None:
                try:
                    end = start + timedelta(hours=df.DEFAULT_DURATION_HOURS)
                except OverflowError:
                    fail("start_at", DATETIME_MESSAGE, raw_start)
        else:
            end, problem = parse_datetime(raw_end, tz)
            if problem:
                fail("end_at", problem, raw_end)
                end = None
            elif start is not None:
                if end <= start:
                    fail("end_at", END_ORDER_MESSAGE, raw_end)
                elif end - start > timedelta(days=MAX_DURATION_DAYS):
                    fail("end_at", DURATION_MESSAGE, raw_end)

        category = self._category(cells, fail)
        age = self._age(cells, fail)

        raw = self._raw(cells, "description")
        description = (event_strip(raw) or None) if isinstance(raw, str) else cell_text(raw)
        if description is not None:
            if len(description) < DESCRIPTION_MIN:
                fail("description", DESCRIPTION_MESSAGE, raw)
            elif len(description) > DESCRIPTION_MAX:
                fail("description", DESCRIPTION_LONG, raw)

        raw = self._raw(cells, "image_url")
        image = cell_text(raw)
        if image is not None:
            try:
                image = image_rule(image)
            except ValueError:
                fail("image_url", IMAGE_MESSAGE, raw)

        interests = self._interests(cells, fail)

        if errors:
            return None, errors
        if check_duplicates:
            key = (title.casefold(), venue.id, start)
            if key in self.lk.existing:
                fail("title", ALREADY_EXISTS % self.lk.existing[key], title)
            elif key in self.seen:
                fail("title", REPEATED_IN_FILE % self.seen[key], title)
            else:
                self.seen[key] = row.number
            if errors:
                return None, errors
        return {"title": title, "description": description, "category_id": category, "venue_id": venue.id, "start_at": start,
                "end_at": end, "age_limit": age, "image_url": image, "interests": interests}, errors

    # -- поля со ссылками на справочники

    def _venue(self, cells, fail) -> Optional[Venue]:
        raw = self._raw(cells, "venue_id")
        text = cell_text(raw)
        if text is None:
            default = self.defaults.get("venue_id")
            if default is None:
                fail("venue_id", VENUE_BLANK)
                return None
            return self.lk.venues.get(default)
        number = parse_int(raw)
        if number is not None:
            venue = self.lk.venues.get(number)
            if venue is None:
                fail("venue_id", "Площадка с номером %d не найдена" % number, raw)
            return venue
        found = self.lk.venues_by_name.get(norm_name(text), [])
        if not found:
            fail("venue_id", "Площадка «%s» не найдена: укажите название точно, как в справочнике, или номер" % shorten(text, 60), raw)
            return None
        if len(found) > 1:
            fail("venue_id", "Площадок с названием «%s» несколько (%s): укажите номер" % (
                shorten(text, 60), ", ".join("№ %d, %s" % (v.id, v.city) for v in found[:4])), raw)
            return None
        return found[0]

    def _category(self, cells, fail) -> Optional[int]:
        raw = self._raw(cells, "category_id")
        text = cell_text(raw)
        if text is None:
            category = self.defaults.get("category_id") or self.lk.default_category
            if category is None:
                fail("category_id", "Категория не указана")
            return category
        number = parse_int(raw)
        if number is not None:
            if number not in self.lk.categories:
                fail("category_id", "Категория с номером %d не найдена" % number, raw)
                return None
            return number
        category = self.lk.categories_by_name.get(norm_name(text))
        if category is None:
            fail("category_id", "Категория «%s» не найдена" % shorten(text, 60), raw)
        return category

    def _age(self, cells, fail) -> int:
        raw = self._raw(cells, "age_limit")
        text = cell_text(raw)
        if text is None:
            return self.defaults.get("age_limit") or 0
        number = parse_int(re.sub(r"\s*\+\s*$", "", text))          # «12+» → 12
        if number is None or number not in AGE_LIMITS:
            fail("age_limit", AGE_MESSAGE, raw)
            return 0
        return number

    def _interests(self, cells, fail) -> List[int]:
        raw = self._raw(cells, "interests")
        result: List[int] = []
        for token in tokens_of(raw):
            number = parse_int(token)
            if number is not None:
                if number not in self.lk.interests:
                    fail("interests", "Интерес с номером %d не найден" % number, token)
                    continue
                found = [number]
            else:
                found = self.lk.interests_by_name.get(norm_name(token), [])
                if not found:
                    fail("interests", "Интерес «%s» не найден" % shorten(token, 60), token)
                    continue
                if len(found) > 1:
                    fail("interests", "Интересов с названием «%s» несколько (№ %s): укажите номер" % (
                        shorten(token, 60), ", ".join(str(i) for i in found[:5])), token)
                    continue
            if found[0] not in result:
                result.append(found[0])
        if len(result) > MAX_INTERESTS:
            fail("interests", "Интересов — не больше %d" % MAX_INTERESTS, raw)
        return result


# ---------------------------------------------------------------- проверка всего файла

@dataclass
class Checked:
    rows_total: int = 0
    rows_ok: int = 0
    rows_failed: int = 0
    errors: List[Dict[str, Any]] = field(default_factory=list)      # не больше error_limit записей
    errors_total: int = 0                                           # всех ошибок
    bad_rows: Set[int] = field(default_factory=set)                 # номера строк с ошибками
    sample: List[Dict[str, Any]] = field(default_factory=list)


def check_rows(table: Table, parser: Optional[RowParser], *, error_limit: int, sample_count: int = 0,
               tick: Optional[Callable[["Checked", Optional[float]], bool]] = None) -> Checked:
    """Проход по файлу потоком: разбирает и проверяет строки (parser=None — только считает), собирает ошибки и первые строки.
    tick вызывается каждые PROGRESS_EVERY строк; если он вернул True (отмена), выбрасывается Cancelled."""
    result = Checked()
    width = len(table.headers)
    for row in table.rows():
        result.rows_total += 1
        errors: List[Dict[str, Any]] = []
        if parser is not None:
            _, errors = parser.parse(row)
        if len(result.sample) < sample_count:
            cells = [shorten(cell_text(c)) for c in row.cells[:width]]
            cells += [None] * (width - len(cells))
            result.sample.append({"row": row.number, "cells": cells,
                                  "errors": [{"field": e["field"], "message": e["message"]} for e in errors]})
        if errors:
            result.rows_failed += 1
            result.bad_rows.add(row.number)
            result.errors_total += len(errors)
            room = error_limit - len(result.errors)
            if room > 0:
                result.errors.extend(errors[:room])
        elif parser is not None:
            result.rows_ok += 1
        if tick is not None and result.rows_total % PROGRESS_EVERY == 0 and tick(result, table.fraction()):
            raise Cancelled()
    return result


# ---------------------------------------------------------------- параметры запуска

@dataclass
class Prepared:
    """Итог разбора параметров: формат, кодировка, сопоставление и что ещё не хватает для запуска."""
    fmt: str
    encoding: str
    delimiter: str
    mode: str
    headers: List[str]
    mapping: Dict[str, Optional[str]]      # колонка → поле (None — колонка не используется)
    auto_mapped: bool
    columns: Dict[str, int]                # поле → номер колонки
    defaults: Dict[str, Any]
    template_id: Optional[int]
    missing: List[str]                     # обязательные поля без колонки и без значения по умолчанию
    suggested_delimiter: Optional[str] = None
    warnings: List[str] = field(default_factory=list)

    def check_complete(self) -> None:
        """ИМП-02: без обязательных полей импорт не запускается."""
        if self.missing:
            labels = {f.key: f.label for f in df.IMPORT_FIELDS["event"]}
            errors = Problems()
            for key in self.missing:
                errors.add("options.mapping.%s" % key, "Сопоставьте колонку с обязательным полем «%s»" % labels[key])
            errors.raise_if_any()

    def stored_options(self, file_name: Optional[str], ip: Optional[str]) -> Dict[str, Any]:
        """Параметры в записи задачи: по ним фоновая работа повторяет разбор файла без обращения к исходному запросу."""
        return {"format": self.fmt, "encoding": self.encoding, "delimiter": self.delimiter, "mode": self.mode,
                "mapping": {c: f for c, f in self.mapping.items() if f}, "defaults": self.defaults, "original_name": file_name, "ip": ip}


def file_error(exc: FileProblem) -> ApiError:
    """Файл нельзя прочитать: слишком большой — 413, остальное — 422 с полем file."""
    if exc.code == "file_too_large":
        return ApiError(413, "payload_too_large", HTTP_TITLES[413], exc.message)
    return unprocessable(exc.message, "file")


def clean_name(name: Optional[str]) -> Optional[str]:
    """Имя файла для показа: без пути и управляющих символов, не длиннее 255."""
    if not name:
        return None
    base = os.path.basename(name.replace("\\", "/"))
    base = "".join(ch for ch in base if ch.isprintable()).strip()
    return base[:255] or None


def format_of(file_name: Optional[str]) -> Optional[str]:
    return _EXTENSIONS.get(os.path.splitext(file_name or "")[1].lower())


def resolve_columns(headers: Sequence[str], mapping: Dict[str, Any], strict: bool) -> Tuple[Dict[str, int], List[Dict[str, str]]]:
    """Сопоставление «колонка → поле» превращается в «поле → номер колонки». Название колонки ищется точно, затем без учёта
    регистра и знаков. Колонки, которых нет в файле, при явном сопоставлении — ошибка, при шаблоне — пропускаются (файл мог
    прийти с другим набором колонок: тогда обязательные поля подскажут, чего не хватает)."""
    exact = {h: i for i, h in enumerate(headers)}
    loose: Dict[str, int] = {}
    for i, h in enumerate(headers):
        loose.setdefault(df.normalize_header(h), i)
    columns: Dict[str, int] = {}
    problems: List[Dict[str, str]] = []
    for column, target in mapping.items():
        index = exact.get(column)
        if index is None:
            index = loose.get(df.normalize_header(column))
        if index is None:
            if strict:
                problems.append({"field": "options.mapping.%s" % column, "message": "В файле нет колонки «%s»" % column})
            continue
        columns[target] = index
    return columns, problems


def _prepare(conn: Connection, user: Any, opts: ImportOptions, template: Optional[Dict[str, Any]], table: Table, fmt: str,
             encoding: str, delimiter: str) -> Prepared:
    errors = Problems()
    headers = table.headers
    defaults = {k: v for k, v in opts.defaults.model_dump().items() if v is not None}
    strict = False
    if opts.mapping is not None:                                   # явное сопоставление клиента
        source = {c: t for c, t in opts.mapping.items() if t not in (None, "")}
        for problem in df.check_mapping("import", "event", source):
            errors.add(problem["field"].replace("column_mapping", "options.mapping", 1), problem["message"])
        strict, auto = True, False
    elif template is not None and template["column_mapping"]:      # сопоставление из шаблона
        source, auto = dict(template["column_mapping"]), False
    else:                                                          # подбор по названиям колонок
        source, auto = {c: f for c, f in df.auto_mapping(headers).items() if f}, True
    columns, problems = resolve_columns(headers, {c: t for c, t in source.items() if isinstance(t, str)}, strict)
    for problem in problems:
        errors.add(problem["field"], problem["message"])
    mapping: Dict[str, Optional[str]] = {h: None for h in headers}
    for key, index in columns.items():
        mapping[headers[index]] = key
    if "venue_id" in defaults and venue_of(conn, defaults["venue_id"]) is None:
        errors.add("options.defaults.venue_id", "Площадка не найдена")
    if "category_id" in defaults and q.scalar(conn, "SELECT 1 FROM category WHERE id = :id", {"id": defaults["category_id"]}) is None:
        errors.add("options.defaults.category_id", "Категория не найдена")
    errors.raise_if_any()
    missing = [k for k in df.required_import_fields() if k not in columns and not (k == "venue_id" and "venue_id" in defaults)]
    warnings: List[str] = []
    unused = [h for h in headers if mapping[h] is None]
    if unused:
        shown = ", ".join("«%s»" % h for h in unused[:5]) + (" и ещё %d" % (len(unused) - 5) if len(unused) > 5 else "")
        warnings.append("Колонки без сопоставления не будут загружены: %s" % shown)
    suggested = getattr(table, "suggested_delimiter", None)
    if suggested and len(headers) <= 1:
        warnings.append("В файле одна колонка: возможно, разделитель — «%s», а не «%s»" % (suggested, delimiter))
    return Prepared(fmt, encoding, delimiter, opts.mode, list(headers), mapping, auto, columns, defaults,
                    template["id"] if template else None, missing, suggested, warnings)


def open_for(conn: Connection, user: Any, opts: ImportOptions, file_name: Optional[str], path: Path) -> Tuple[Table, Prepared]:
    """Открывает файл и разбирает параметры: формат, кодировку и разделитель (запрос → шаблон → умолчание), сопоставление
    колонок (запрос → шаблон → автоподбор). Возвращает открытый файл — его закрывает вызывающий."""
    template = templates.usable_template(conn, user, opts.template_id, "import") if opts.template_id else None
    fmt = opts.format or (template["file_format"] if template else None) or format_of(file_name)
    if fmt not in df.IMPORT_FORMATS:
        errors = Problems()
        errors.add("options.format", "Не удалось определить формат файла: укажите format — csv, xlsx или json")
        errors.raise_if_any()
    encoding = opts.encoding or (template["encoding"] if template else None) or "utf-8"
    delimiter = opts.delimiter or (template["delimiter"] if template else None) or ";"
    try:
        table = open_table(path, fmt, encoding, delimiter)
    except FileProblem as exc:
        raise file_error(exc)
    try:
        return table, _prepare(conn, user, opts, template, table, fmt, encoding, delimiter)
    except BaseException:
        table.close()
        raise


# ---------------------------------------------------------------- загрузка файла

@contextmanager
def staged_upload(stream: BinaryIO):
    """Защищает временный файл до конца обработки, даже после завершения записи."""
    folder = Path(get_settings().data_dir) / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("upload-%s.part" % uuid.uuid4().hex)
    with fslocks.upload_lock(path.name):
        created = False
        try:
            size = 0
            with path.open("xb") as out:
                created = True
                while True:
                    chunk = stream.read(UPLOAD_CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        raise ApiError(413, "payload_too_large", HTTP_TITLES[413], "Файл больше %d МБ" % (MAX_FILE_BYTES // 1024 // 1024))
                    out.write(chunk)
            yield path
        finally:
            if created:
                discard(path)


def discard(path: Optional[Path]) -> None:
    if path is not None:
        try:
            path.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- предпросмотр (метод 89)

def preview(user: Any, opts: ImportOptions, file_name: Optional[str], path: Path,
            full_report: bool = False) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Проверка файла без записи в БД. Возвращает ответ метода и список ошибок; full_report=True собирает их все (для CSV-отчёта),
    иначе — только первые 200."""
    def work(conn: Connection):
        table, prep = open_for(conn, user, opts, file_name, path)
        with table:
            parser = None
            if not prep.missing:
                parser = RowParser(Lookups.load(conn, user.id), prep.headers, prep.columns, prep.defaults)
            try:
                checked = check_rows(table, parser, error_limit=jobs.REPORT_LIMIT if full_report else PREVIEW_ERRORS, sample_count=PREVIEW_ROWS)
            except FileProblem as exc:
                raise file_error(exc)
        return prep, checked, parser is not None

    prep, checked, was_checked = run_tx(work, readonly=True)
    if checked.rows_total == 0:
        raise file_error(FileProblem("В файле нет строк с данными", "empty_file"))
    body = {
        "file_name": clean_name(file_name), "format": prep.fmt, "encoding": prep.encoding,
        "delimiter": prep.delimiter if prep.fmt == "csv" else None, "suggested_delimiter": prep.suggested_delimiter,
        "headers": prep.headers, "rows_total": checked.rows_total, "mapping": prep.mapping, "auto_mapped": prep.auto_mapped,
        "template_id": prep.template_id,
        "fields": [{"key": f.key, "label": f.label, "required": f.required, "kind": f.kind, "description": f.description}
                   for f in df.IMPORT_FIELDS["event"]],
        "missing_required": prep.missing, "can_continue": not prep.missing, "checked": was_checked,
        "sample": checked.sample, "rows_ok": checked.rows_ok, "rows_failed": checked.rows_failed,
        "errors_total": checked.errors_total, "errors": checked.errors[:PREVIEW_ERRORS],
        "truncated": checked.errors_total > min(len(checked.errors), PREVIEW_ERRORS), "warnings": prep.warnings,
    }
    return body, checked.errors


# ---------------------------------------------------------------- запуск (метод 90)

def start(user: Any, opts: ImportOptions, file_name: Optional[str], staged: Path) -> Dict[str, Any]:
    """Ставит импорт в очередь. Всё, что можно проверить сразу (формат, читаемость файла, сопоставление, обязательные поля,
    значения по умолчанию), проверяется здесь — клиент получает 422 в ответе, а не «ошибочную» задачу. Строки проверяет сама задача."""
    name = clean_name(file_name)

    locks = ExitStack()
    held_stripes = set()

    def work(conn: Connection) -> int:
        table, prep = open_for(conn, user, opts, file_name, staged)
        with table:
            try:
                has_rows = bool(table.sample(1))
            except FileProblem as exc:
                raise file_error(exc)
        if not has_rows:
            raise file_error(FileProblem("В файле нет строк с данными", "empty_file"))
        prep.check_complete()
        job_id = jobs.create(conn, user.id, "import", "event", name, prep.fmt, prep.template_id, prep.stored_options(name, user.ip))
        stripe = fslocks.job_stripe(job_id)
        if stripe not in held_stripes:
            locks.enter_context(fslocks.job_lock(job_id))
            held_stripes.add(stripe)
        jobs.job_dir(job_id, create=True)
        shutil.copyfile(staged, jobs.source_path(job_id, prep.fmt))
        return job_id

    with locks:
        job_id = run_tx(work, user_id=user.id, ip=user.ip)
    runner.submit(run_import_job, job_id)
    return {"id": job_id, "status": "queued", "progress_percent": 0, "rows_total": 0}


# ---------------------------------------------------------------- фоновая работа

def insert_batch(conn: Connection, user_id: int, events: List[Dict[str, Any]]) -> int:
    """Один пакет: все мероприятия одним оператором INSERT … SELECT FROM unnest(массивы), затем их интересы вторым.
    Номера созданных мероприятий сопоставляются со строками по ключу «название + площадка + начало» (он уникален в пакете —
    повторы отсеяла проверка), а не по порядку ответа: порядок RETURNING стандарт SQL не гарантирует."""
    rows = q.rows(conn, """
        INSERT INTO event (organizer_id, venue_id, category_id, title, description, start_at, end_at, age_limit, image_url)
        SELECT :o, u.venue_id, u.category_id, u.title, u.description, u.start_at, u.end_at, u.age_limit, u.image_url
          FROM unnest(CAST(:venue AS bigint[]), CAST(:category AS bigint[]), CAST(:title AS text[]), CAST(:description AS text[]),
                      CAST(:start AS timestamptz[]), CAST(:end AS timestamptz[]), CAST(:age AS smallint[]), CAST(:image AS text[]))
               AS u(venue_id, category_id, title, description, start_at, end_at, age_limit, image_url)
        RETURNING id, venue_id, title, start_at""",
                  {"o": user_id, "venue": [e["venue_id"] for e in events], "category": [e["category_id"] for e in events],
                   "title": [e["title"] for e in events], "description": [e["description"] for e in events],
                   "start": [e["start_at"] for e in events], "end": [e["end_at"] for e in events],
                   "age": [e["age_limit"] for e in events], "image": [e["image_url"] for e in events]})
    if len(rows) != len(events):
        raise RuntimeError("В пакете вставлено %d строк из %d" % (len(rows), len(events)))
    ids = {(r["title"].casefold(), r["venue_id"], r["start_at"]): r["id"] for r in rows}
    event_ids: List[int] = []
    interest_ids: List[int] = []
    for e in events:
        if e["interests"]:
            event_id = ids[(e["title"].casefold(), e["venue_id"], e["start_at"])]
            for interest_id in e["interests"]:
                event_ids.append(event_id)
                interest_ids.append(interest_id)
    if event_ids:
        q.execute(conn, "INSERT INTO event_interest (event_id, interest_id) SELECT unnest(CAST(:e AS bigint[])), unnest(CAST(:i AS bigint[]))",
                  {"e": event_ids, "i": interest_ids})
    return len(rows)


class _Run:
    """Одно выполнение задачи импорта: состояние и порядок работы (проверка, запись, итог)."""

    def __init__(self, job: Dict[str, Any]):
        self.id = job["id"]
        self.user_id = job["user_id"]
        self.fmt = job["file_format"]
        self.options = job["options"] or {}
        self.phase = "check"
        self.total = self.failed = self.written = 0
        self.errors: List[Dict[str, Any]] = []
        self.errors_total = 0

    # -- итоги

    def finish(self, status: str, message: str, ok: int = 0, report: Optional[List[Dict[str, Any]]] = None) -> None:
        jobs.finish(self.id, status, rows_total=self.total, rows_ok=ok, rows_failed=self.failed,
                    report=self.errors if report is None else report,
                    result={"message": message, "errors_total": self.errors_total})
        # Событие приложения для журнала аудита (изменения самих мероприятий пишут триггеры БД). Откат и ошибка — предупреждения.
        audit.write_separate(self.user_id, "import", "import_job", self.id, "info" if status == "done" else "warning",
                             new=self._audit_values(status, ok), ip=self.options.get("ip"))

    def _audit_values(self, status: str, ok: int) -> Dict[str, Any]:
        return {"status": status, "mode": self.options.get("mode"), "file_name": self.options.get("original_name"),
                "rows_total": self.total, "rows_ok": ok, "rows_failed": self.failed}

    # -- порядок работы

    def execute(self) -> None:
        try:
            self._run()
        except Cancelled:
            self.finish("rolled_back", CANCELLED_MESSAGE)
        except FileProblem as exc:
            self.finish("failed", exc.message, report=[{"row": None, "column": None, "field": None, "value": None, "message": exc.message}])
        except Exception:       # noqa: BLE001 - ошибка БД, диска или самой программы: запись откатывается, причина — в журнале
            log.exception("Импорт %s: ошибка на этапе «%s»", self.id, self.phase)
            self.finish("rolled_back" if self.phase == "write" else "failed", UNEXPECTED_MESSAGE)

    def _run(self) -> None:
        path = jobs.source_path(self.id, self.fmt)
        if not path.is_file():
            raise FileProblem("Файл задачи не найден на сервере: загрузите файл заново", "bad_file")
        mode = self.options.get("mode", "valid_only")
        encoding, delimiter = self.options.get("encoding", "utf-8"), self.options.get("delimiter", ";")
        defaults = self.options.get("defaults") or {}
        lookups = run_tx(lambda c: Lookups.load(c, self.user_id), readonly=True)

        with open_table(path, self.fmt, encoding, delimiter) as table:
            columns, _ = resolve_columns(table.headers, self.options.get("mapping") or {}, strict=False)
            parser = RowParser(lookups, table.headers, columns, defaults)
            checked = check_rows(table, parser, error_limit=jobs.REPORT_LIMIT, tick=self._tick_check)
        self.total, self.failed = checked.rows_total, checked.rows_failed
        self.errors, self.errors_total = checked.errors, checked.errors_total

        if checked.rows_failed and mode == "all_or_nothing":
            self.finish("rolled_back", "Режим «всё или ничего»: строк с ошибками — %d, ничего не записано. Исправьте файл и повторите импорт"
                        % checked.rows_failed)
        elif checked.rows_ok == 0:
            self.finish("done", "Ничего не загружено: все строки (%d) содержат ошибки. Скачайте отчёт, исправьте файл и повторите импорт"
                        % checked.rows_failed)
        else:
            self._write(path, parser, checked, encoding, delimiter)

    def _tick_check(self, checked: Checked, fraction: Optional[float]) -> bool:
        self.total, self.failed = checked.rows_total, checked.rows_failed
        percent = min(CHECK_SHARE, int((fraction or 0.0) * CHECK_SHARE))
        # При проверке ничего ещё не записано, поэтому «успешно» (rows_ok) здесь 0: клиент видит, сколько строк проверено и сколько
        # из них с ошибками, а число созданных мероприятий растёт только на этапе записи.
        return jobs.progress(self.id, ok=0, failed=checked.rows_failed, percent=percent, total=checked.rows_total)

    def _write(self, path: Path, parser: RowParser, checked: Checked, encoding: str, delimiter: str) -> None:
        """Проход 2: одна транзакция, пакеты по BATCH_SIZE строк. При любой ошибке и при отмене откатывается всё."""
        self.phase = "write"
        valid = checked.rows_ok

        def work(conn: Connection) -> None:
            self.written = 0                # транзакция может повториться (40001, 40P01): счёт начинается заново
            batch: List[Dict[str, Any]] = []
            with open_table(path, self.fmt, encoding, delimiter) as table:
                for row in table.rows():
                    if row.number in checked.bad_rows:
                        continue
                    event, errors = parser.parse(row, check_duplicates=False)
                    if event is None:       # строка прошла проверку, а при повторном разборе нет: так быть не должно
                        raise RuntimeError("Строка %d разобрана неодинаково при проверке и записи" % row.number)
                    batch.append(event)
                    if len(batch) >= BATCH_SIZE:
                        self._flush(conn, batch, valid)
                        batch = []
            if batch:
                self._flush(conn, batch, valid)
            # Запись в аудит и итог задачи — в той же транзакции, что и данные: либо всё вместе, либо ничего.
            audit.write(conn, self.user_id, "import", "import_job", self.id, new=self._audit_values("done", self.written),
                        ip=self.options.get("ip"))
            done = jobs.finish_sql(conn, self.id, "done", rows_total=self.total, rows_ok=self.written, rows_failed=self.failed,
                                   report=self.errors, result={"message": self._done_message(), "errors_total": self.errors_total})
            if not done:
                raise _Stale()

        run_tx(work, user_id=self.user_id, ip=self.options.get("ip"), timeout_ms=WRITE_TIMEOUT_MS)

    def _flush(self, conn: Connection, batch: List[Dict[str, Any]], valid: int) -> None:
        self.written += insert_batch(conn, self.user_id, batch)
        percent = min(99, CHECK_SHARE + (100 - CHECK_SHARE) * self.written // max(valid, 1))     # 100 ставит итог задачи в той же транзакции
        if jobs.progress(self.id, ok=self.written, failed=self.failed, percent=percent, total=self.total):
            raise Cancelled()

    def _done_message(self) -> str:
        text = "Создано мероприятий: %d (черновики)" % self.written
        if self.failed:
            text += "; строк с ошибками пропущено: %d — скачайте отчёт" % self.failed
        return text + "."


def run_import_job(job_id: int) -> None:
    """Файл защищён на всё время работы, независимо от статуса строки БД."""
    with fslocks.job_lock(job_id):
        _run_import_job(job_id)


def _run_import_job(job_id: int) -> None:
    job = jobs.claim(job_id)
    if job is None:
        return
    run = _Run(job)
    try:
        run.execute()
    except Exception:       # noqa: BLE001 - сбой самого завершения (например, БД недоступна): задачу подберёт восстановление при старте
        log.exception("Импорт %s: не удалось записать итог задачи", job_id)
    finally:
        jobs.remove_files(job_id)       # исходный файл больше не нужен: итог и отчёт хранятся в БД
