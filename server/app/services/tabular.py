"""Чтение и запись табличных файлов для импорта и экспорта (ИМП-01, ЭКС-01).

Читаются CSV (кодировки utf-8, utf-8-sig, cp1251; любой одиночный разделитель), XLSX и JSON; пишутся CSV, XLSX, JSON и PDF.
Модуль ничего не знает ни о БД, ни о мероприятиях: он превращает файл в строки значений и строки значений в файл, а что с ними
делать, решают службы импорта и экспорта.

Потоковость. Файл не загружается в память целиком (кроме JSON — формат не позволяет читать частями средствами стандартной
библиотеки — и PDF, которому для раскладки колонок нужны все строки): CSV читается построчно, XLSX открывается в режиме
read_only, при записи CSV и JSON строки сразу уходят в файл, XLSX пишется в режиме write_only. Поэтому файл на 100 000 строк
не требует сотен мегабайт оперативной памяти.

Защита. Файлы приходят от пользователей, поэтому проверяются размер (50 МБ), число строк (100 000) и колонок, у XLSX —
подпись и «бомбы сжатия» (архив, раздувающийся при чтении) и макросы; у CSV — «бинарность» (файл с нулевыми байтами). В
выгружаемые ячейки, которые Excel мог бы принять за формулу, подставляется защита от «CSV-инъекции» (значение, начинающееся
с «=», «+», «-» или «@», открывается как текст, а не вычисляется).

Номера строк. В CSV и XLSX строка 1 — заголовок, первая запись — строка 2 (так же нумерует Excel, пустые строки учитываются);
в JSON запись N — N-й объект массива. Эти номера попадают в отчёт об ошибках импорта.
"""
import codecs
import csv
import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence
from zoneinfo import ZoneInfo

MAX_ROWS = 100_000                    # записей в файле (ИМП-06)
MAX_FILE_BYTES = 50 * 1024 * 1024     # размер загружаемого файла (раздел «Ограничения загрузки» ТЗ)
MAX_COLUMNS = 100
MAX_CELL_CHARS = 32_000               # предел ячейки Excel — 32 767 знаков
MAX_UNPACKED_BYTES = 400 * 1024 * 1024    # XLSX после распаковки
MAX_ZIP_PARTS = 2_000
MAX_ZIP_RATIO = 200                   # во сколько раз часть архива может быть больше своего сжатого размера
PDF_MAX_ROWS = 5_000                  # в PDF строки раскладываются по страницам: для больших объёмов — CSV или XLSX
PDF_MAX_COLUMNS = 14
FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
MOSCOW = ZoneInfo("Europe/Moscow")

TRUE_TEXT, FALSE_TEXT = "Да", "Нет"
_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")        # старый формат XLS (Excel 97–2003)
_SAFE_NUMBERISH = re.compile(r"^[+\-]?[\d\s().*\-]+$")  # «+7 (999) 123-45-67», «-5»: начинаются со знака, но формулой не являются
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_JSON_ROOT_KEYS = ("items", "events", "data", "rows", "records", "results")


class FileProblem(Exception):
    """Файл нельзя прочитать или записать; текст понятен пользователю и показывается как есть."""

    def __init__(self, message: str, code: str = "bad_file"):
        super().__init__(message)
        self.message = message
        self.code = code


# ---------------------------------------------------------------- общие помощники

def is_blank(cells: Sequence[Any]) -> bool:
    """Строка без значений: все ячейки пустые или состоят из пробелов."""
    for c in cells:
        if c is None:
            continue
        if isinstance(c, str) and not c.strip():
            continue
        if isinstance(c, (list, tuple, dict)) and not c:
            continue
        return False
    return True


def clean_headers(raw: Sequence[Any]) -> List[str]:
    """Заголовки колонок: без BOM и лишних пробелов; пустые получают имя «Колонка N», повторы — « (2)», « (3)».
    Пустые колонки в конце заголовка отбрасываются (типичный «хвост» из лишних разделителей)."""
    cells = list(raw)
    while cells and (cells[-1] is None or not str(cells[-1]).replace("﻿", "").strip()):
        cells.pop()
    names: List[str] = []
    seen: Dict[str, int] = {}
    for i, value in enumerate(cells, 1):
        text = " ".join(("" if value is None else str(value)).replace("﻿", "").split())
        if not text:
            text = "Колонка %d" % i
        n = seen.get(text.lower(), 0) + 1
        seen[text.lower()] = n
        names.append(text if n == 1 else "%s (%d)" % (text, n))
    return names


def check_size(path: Path) -> int:
    size = Path(path).stat().st_size
    if size == 0:
        raise FileProblem("Файл пустой", "empty_file")
    if size > MAX_FILE_BYTES:
        raise FileProblem("Файл больше %d МБ" % (MAX_FILE_BYTES // 1024 // 1024), "file_too_large")
    return size


def _rows_limit() -> FileProblem:
    return FileProblem("В файле больше %s строк: разделите его на несколько файлов" % format(MAX_ROWS, ",").replace(",", " "), "too_many_rows")


# ---------------------------------------------------------------- чтение

@dataclass
class Row:
    number: int          # номер строки в файле (см. модуль)
    cells: List[Any]     # значения по колонкам; у CSV — строки, у XLSX и JSON — значения своего типа


class Table:
    """Прочитанный файл: заголовки сразу, записи — по требованию (`rows()`), без загрузки всего файла в память."""
    headers: List[str]
    row_label = "Строка"

    def rows(self) -> Iterator[Row]:
        raise NotImplementedError

    def fraction(self) -> Optional[float]:
        """Какая часть файла прочитана (0…1) — для индикатора выполнения; None, если оценить нельзя."""
        return None

    def close(self) -> None:
        pass

    def __enter__(self) -> "Table":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def sample(self, count: int) -> List[Row]:
        """Первые записи для предпросмотра."""
        result: List[Row] = []
        for row in self.rows():
            result.append(row)
            if len(result) >= count:
                break
        return result


class CsvTable(Table):
    def __init__(self, path: Path, encoding: str = "utf-8", delimiter: str = ";"):
        self._size = check_size(path)
        self._encoding = encoding
        self._delimiter = delimiter
        self._fh = open(path, "rb")
        head = self._fh.read(4096)
        self._fh.seek(0)
        if b"\x00" in head:
            self._fh.close()
            raise FileProblem("Файл не похож на текстовый CSV (в нём двоичные данные). Выберите правильный формат", "bad_file")
        self.suggested_delimiter: Optional[str] = None
        self._text = io.TextIOWrapper(self._fh, encoding=encoding, newline="")
        self._reader = csv.reader(self._text, delimiter=delimiter, quotechar='"', strict=False)
        self._row_no = 0
        self.headers = []
        try:
            first_raw = self._first_record()
        except Exception:
            self.close()
            raise
        self.headers = clean_headers(first_raw)
        if len(self.headers) > MAX_COLUMNS:
            self.close()
            raise FileProblem("В файле больше %d колонок: проверьте разделитель" % MAX_COLUMNS, "too_many_columns")
        if len(self.headers) <= 1 and first_raw:
            self.suggested_delimiter = _guess_delimiter(first_raw[0] if first_raw else "", delimiter)
        if not self.headers:
            self.close()
            raise FileProblem("В файле нет заголовка с названиями колонок", "no_header")

    def _next(self) -> Optional[List[str]]:
        try:
            record = next(self._reader)
        except StopIteration:
            return None
        except UnicodeDecodeError:
            raise FileProblem("Файл не читается в кодировке %s: выберите другую кодировку (utf-8, utf-8-sig или cp1251)" % self._encoding, "bad_encoding")
        except csv.Error as exc:
            raise FileProblem("Файл не разобран как CSV: %s" % exc, "bad_file")
        self._row_no += 1
        return record

    def fraction(self) -> Optional[float]:
        try:
            return min(1.0, self._fh.tell() / self._size)
        except (ValueError, OSError):
            return None

    def _first_record(self) -> List[str]:
        """Заголовок — первая непустая строка; пустые строки перед ним учитываются в нумерации."""
        while True:
            record = self._next()
            if record is None:
                raise FileProblem("В файле нет данных", "empty_file")
            if not is_blank(record):
                return record

    def rows(self) -> Iterator[Row]:
        count = 0
        while True:
            record = self._next()
            if record is None:
                return
            if is_blank(record):
                continue
            count += 1
            if count > MAX_ROWS:
                raise _rows_limit()
            yield Row(self._row_no, record)

    def close(self) -> None:
        try:
            self._text.close()
        except Exception:
            pass


def _guess_delimiter(line: str, current: str) -> Optional[str]:
    """Заголовок разобрался в одну колонку, хотя в нём есть другой разделитель — вероятно, выбран не тот: подсказка для мастера."""
    best, best_count = None, 0
    for candidate in (";", ",", "\t", "|"):
        if candidate == current:
            continue
        count = line.count(candidate)
        if count > best_count:
            best, best_count = candidate, count
    return best


class XlsxTable(Table):
    def __init__(self, path: Path):
        check_size(path)
        check_xlsx(path)
        import openpyxl
        # Файл открывается сами, а не по имени: openpyxl по расширению имени отказывается читать всё, что не .xlsx, а загруженный
        # файл лежит во временном каталоге с чужим расширением (.part).
        self._fh = open(path, "rb")
        try:
            self._wb = openpyxl.load_workbook(self._fh, read_only=True, data_only=True)
            self._ws = self._wb.worksheets[0]
        except FileProblem:
            self._fh.close()
            raise
        except Exception as exc:
            self._fh.close()
            raise FileProblem("Файл не читается как XLSX: %s" % _short(exc), "bad_file")
        self._iter = self._ws.iter_rows(values_only=True)
        self._row_no = 0
        self.headers = []
        try:
            raw = self._first_record()
        except Exception:
            self.close()
            raise
        self.headers = clean_headers(raw)
        if len(self.headers) > MAX_COLUMNS:
            self.close()
            raise FileProblem("В файле больше %d колонок" % MAX_COLUMNS, "too_many_columns")
        if not self.headers:
            self.close()
            raise FileProblem("В файле нет заголовка с названиями колонок", "no_header")

    def _next(self) -> Optional[List[Any]]:
        try:
            record = next(self._iter)
        except StopIteration:
            return None
        except Exception as exc:
            raise FileProblem("Файл не читается как XLSX: %s" % _short(exc), "bad_file")
        self._row_no += 1
        return list(record)

    def _first_record(self) -> List[Any]:
        while True:
            record = self._next()
            if record is None:
                raise FileProblem("В файле нет данных", "empty_file")
            if not is_blank(record):
                return record

    def fraction(self) -> Optional[float]:
        total = getattr(self._ws, "max_row", None)       # размер листа из заголовка файла; бывает не указан
        return min(1.0, self._row_no / total) if isinstance(total, int) and total > 0 else None

    def rows(self) -> Iterator[Row]:
        count = 0
        while True:
            record = self._next()
            if record is None:
                return
            if is_blank(record):
                continue
            count += 1
            if count > MAX_ROWS:
                raise _rows_limit()
            yield Row(self._row_no, record)

    def close(self) -> None:
        try:
            self._wb.close()
        except Exception:
            pass
        try:
            self._fh.close()
        except Exception:
            pass


class JsonTable(Table):
    row_label = "Запись"

    def __init__(self, path: Path, encoding: str = "utf-8"):
        check_size(path)
        raw = Path(path).read_bytes()
        try:
            text = raw.decode("utf-8-sig" if encoding == "utf-8" else encoding)
        except UnicodeDecodeError:
            raise FileProblem("Файл не читается в кодировке %s: выберите другую кодировку" % encoding, "bad_encoding")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise FileProblem("Файл не является корректным JSON: %s (строка %d, позиция %d)" % (exc.msg, exc.lineno, exc.colno), "bad_file")
        self._items = _json_items(data)
        if not self._items:
            raise FileProblem("В файле нет данных", "empty_file")
        keys: Dict[str, None] = {}
        for i, item in enumerate(self._items, 1):
            if not isinstance(item, dict):
                raise FileProblem("Запись %d: ожидается объект {\"поле\": значение}" % i, "bad_file")
            if i <= 1000:
                for k in item:
                    keys.setdefault(str(k), None)
        self._keys = list(keys)
        self._pos = 0
        self.headers = clean_headers(self._keys)
        if len(self.headers) > MAX_COLUMNS:
            raise FileProblem("В записях больше %d разных полей" % MAX_COLUMNS, "too_many_columns")

    def rows(self) -> Iterator[Row]:
        if len(self._items) > MAX_ROWS:
            raise _rows_limit()
        for i, item in enumerate(self._items, 1):
            self._pos = i
            cells = [item.get(k) for k in self._keys]
            if is_blank(cells):
                continue
            yield Row(i, cells)

    def fraction(self) -> Optional[float]:
        return self._pos / len(self._items) if self._items else None


def _json_items(data: Any) -> List[Any]:
    """Массив записей: сам массив или объект с одним массивом внутри («items», «events», «data» …)."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in _JSON_ROOT_KEYS:
            if isinstance(data.get(key), list):
                return data[key]
        lists = [v for v in data.values() if isinstance(v, list)]
        if len(lists) == 1:
            return lists[0]
    raise FileProblem("JSON должен быть массивом объектов [{...}, {...}] или объектом с массивом внутри (например, {\"items\": [...]})", "bad_file")


def _short(exc: Exception) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return text[:200]


def check_xlsx(path: Path) -> None:
    """Проверка XLSX до открытия: подпись, число и размеры частей архива («бомбы сжатия»), макросы."""
    with open(path, "rb") as fh:
        magic = fh.read(8)
    if magic.startswith(_OLE_MAGIC):
        raise FileProblem("Формат XLS (Excel 97–2003) не поддерживается: сохраните файл как «Книга Excel (.xlsx)»", "bad_file")
    if not magic.startswith(_ZIP_MAGIC):
        raise FileProblem("Файл не похож на XLSX: это не книга Excel", "bad_file")
    try:
        with zipfile.ZipFile(path) as archive:
            parts = archive.infolist()
            if len(parts) > MAX_ZIP_PARTS:
                raise FileProblem("Файл XLSX устроен необычно (слишком много частей)", "bad_file")
            total = 0
            for part in parts:
                total += part.file_size
                if part.file_size > 10 * 1024 * 1024 and part.compress_size and part.file_size / part.compress_size > MAX_ZIP_RATIO:
                    raise FileProblem("Файл XLSX отклонён: части архива слишком сильно сжаты (признак «бомбы сжатия»)", "bad_file")
            if total > MAX_UNPACKED_BYTES:
                raise FileProblem("Файл XLSX слишком большой после распаковки", "file_too_large")
            names = {p.filename.lower() for p in parts}
            if "xl/workbook.xml" not in names:
                raise FileProblem("Файл не похож на XLSX: в нём нет книги Excel", "bad_file")
            if "xl/vbaproject.bin" in names:
                raise FileProblem("Книги с макросами не принимаются: сохраните файл как обычный .xlsx", "bad_file")
    except zipfile.BadZipFile:
        raise FileProblem("Файл повреждён или не является XLSX", "bad_file")


def open_table(path: Path, fmt: str, encoding: str = "utf-8", delimiter: str = ";") -> Table:
    """Открыть файл для чтения; fmt — csv, xlsx или json. Ошибки чтения — FileProblem."""
    if fmt == "csv":
        return CsvTable(path, encoding, delimiter)
    if fmt == "xlsx":
        return XlsxTable(path)
    if fmt == "json":
        return JsonTable(path, encoding)
    raise FileProblem("Формат «%s» не поддерживается для импорта" % fmt, "bad_format")


# ---------------------------------------------------------------- значения ячеек для выгрузки

@dataclass(frozen=True)
class OutColumn:
    key: str       # ключ поля (в JSON — имя свойства)
    header: str    # заголовок столбца в файле
    kind: str = "text"   # text | integer | number | money | datetime | timestamp | boolean | list


def guard_formula(text: str) -> str:
    """Защита от CSV-инъекции: значение, которое Excel принял бы за формулу, получает впереди апостроф. Телефоны и числа со
    знаком («+7 (999) 123-45-67», «-5») формулами не являются и остаются как есть."""
    if text.startswith(_FORMULA_START) and not _SAFE_NUMBERISH.match(text):
        return "'" + text
    return text


def _decimal(value: Any) -> Optional[Decimal]:
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _number_text(value: Any, places: Optional[int], decimal_sep: str, thousands: str = "") -> str:
    d = _decimal(value)
    if d is None:
        return str(value)
    if places is not None:
        d = d.quantize(Decimal(1).scaleb(-places))
    text = format(d, ",f" if thousands else "f")
    if places is None and "." in text:
        text = text.rstrip("0").rstrip(".")
    if thousands:
        text = text.replace(",", thousands)
    return text.replace(".", decimal_sep)


def _local(moment: Any, tz: Optional[ZoneInfo]) -> Any:
    if isinstance(moment, datetime) and moment.tzinfo is not None:
        return moment.astimezone(tz or MOSCOW)
    return moment


def to_text(value: Any, kind: str, tz: Optional[ZoneInfo] = None, decimal_sep: str = ",", thousands: str = "") -> str:
    """Значение для CSV и PDF: то, что человек увидит в ячейке. Время — местное (часовой пояс города мероприятия)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return TRUE_TEXT if value else FALSE_TEXT
    if isinstance(value, (datetime, date)) and not isinstance(value, bool):
        if isinstance(value, datetime):
            local = _local(value, tz)
            return local.strftime("%Y-%m-%d %H:%M:%S" if kind == "timestamp" else "%Y-%m-%d %H:%M")
        return value.strftime("%Y-%m-%d")
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, (list, tuple)):
        return "; ".join(to_text(v, "text", tz, decimal_sep, thousands) for v in value if v is not None)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    if kind == "money" and isinstance(value, (int, float, Decimal, str)):
        return _number_text(value, 2, decimal_sep, thousands)
    if kind == "number" and isinstance(value, (int, float, Decimal)):
        return _number_text(value, None, decimal_sep, thousands)
    return str(value)


def to_json_value(value: Any, kind: str, tz: Optional[ZoneInfo] = None) -> Any:
    """Значение для JSON: типы сохраняются (числа — числами, время — ISO 8601 с часовым поясом города), деньги — строкой «1500.00»,
    как во всём API."""
    if value is None or isinstance(value, (bool, int, float, str)):
        if kind == "money" and value is not None and not isinstance(value, bool):
            return _number_text(value, 2, ".")
        return value
    if isinstance(value, Decimal):
        return _number_text(value, 2, ".") if kind == "money" else float(value)
    if isinstance(value, datetime):
        return _local(value, tz).isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [to_json_value(v, "text", tz) for v in value]
    if isinstance(value, dict):
        return {str(k): to_json_value(v, "text", tz) for k, v in value.items()}
    return str(value)


def to_xlsx_value(value: Any, kind: str, tz: Optional[ZoneInfo] = None) -> Any:
    """Значение для ячейки XLSX: числа — числами (их можно суммировать), даты — датами (местными, без пояса), прочее — текстом."""
    if value is None:
        return None
    if isinstance(value, bool):
        return TRUE_TEXT if value else FALSE_TEXT
    if isinstance(value, datetime):
        local = _local(value, tz)
        return local.replace(tzinfo=None, microsecond=0)
    if isinstance(value, (date, time, int, float)):
        return value
    if isinstance(value, Decimal):
        return float(value) if kind in ("money", "number") else int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, str) and kind in ("money", "number"):
        d = _decimal(value)
        return float(d) if d is not None else value
    return to_text(value, kind, tz)


# ---------------------------------------------------------------- запись

@dataclass
class WriteInfo:
    rows: int = 0
    size: int = 0
    lossy_rows: int = 0         # строк CSV, где часть символов заменена на «?» (их нет в выбранной кодировке)
    truncated_cells: int = 0    # ячеек, текст которых обрезан до предела формата


class Writer:
    """Запись выгрузки: `with open_writer(...) as w: w.write(values, tz)`; значения — Python-типы из БД."""
    info: WriteInfo

    def write(self, values: Sequence[Any], tz: Optional[ZoneInfo] = None) -> None:
        raise NotImplementedError

    def close(self) -> WriteInfo:
        raise NotImplementedError

    def abort(self) -> None:
        """Закрыть файл без завершения формата (отмена или ошибка): удаление файла — забота вызывающего."""
        try:
            self.close()
        except Exception:
            pass

    def __enter__(self) -> "Writer":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.close()
        else:
            self.abort()


class CsvWriter(Writer):
    def __init__(self, path: Path, columns: Sequence[OutColumn], encoding: str = "utf-8", delimiter: str = ";"):
        self._columns = list(columns)
        self._delimiter = delimiter
        self._decimal = "." if delimiter == "," else ","       # для Excel с русскими настройками десятичный разделитель — запятая
        self.info = WriteInfo()
        self._fh = open(path, "wb")
        self._encoding = encoding
        if encoding == "utf-8-sig":
            self._fh.write(codecs.BOM_UTF8)
            self._encoding = "utf-8"
        self._buf = io.StringIO(newline="")
        self._writer = csv.writer(self._buf, delimiter=delimiter, quotechar='"', quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
        self._emit([c.header for c in self._columns], count=False)

    def _emit(self, cells: List[str], count: bool = True) -> None:
        self._buf.seek(0)
        self._buf.truncate(0)
        self._writer.writerow(cells)
        text = self._buf.getvalue()
        try:
            data = text.encode(self._encoding)
        except UnicodeEncodeError:
            data = text.encode(self._encoding, errors="replace")
            self.info.lossy_rows += 1
        self._fh.write(data)
        if count:
            self.info.rows += 1

    def write(self, values: Sequence[Any], tz: Optional[ZoneInfo] = None) -> None:
        cells = []
        for column, value in zip(self._columns, values):
            text = to_text(value, column.kind, tz, self._decimal)
            cells.append(guard_formula(text) if isinstance(value, str) else text)
        self._emit(cells)

    def close(self) -> WriteInfo:
        if not self._fh.closed:
            self._fh.close()
        return self.info


class JsonWriter(Writer):
    """Массив объектов, по одному на строку: файл можно читать потоком и сравнивать построчно. Кодировка всегда UTF-8 (так требует
    стандарт JSON); ключи — машинные имена полей, а не подписи для людей."""

    def __init__(self, path: Path, columns: Sequence[OutColumn]):
        self._columns = list(columns)
        self.info = WriteInfo()
        self._fh = open(path, "wb")
        self._fh.write(b"[")

    def write(self, values: Sequence[Any], tz: Optional[ZoneInfo] = None) -> None:
        item = {c.key: to_json_value(v, c.kind, tz) for c, v in zip(self._columns, values)}
        self._fh.write((b",\n" if self.info.rows else b"\n") + json.dumps(item, ensure_ascii=False).encode("utf-8"))
        self.info.rows += 1

    def close(self) -> WriteInfo:
        if not self._fh.closed:
            self._fh.write(b"\n]\n")
            self._fh.close()
        return self.info


class XlsxWriter(Writer):
    def __init__(self, path: Path, columns: Sequence[OutColumn], title: str = "Выгрузка"):
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
        self._path = path
        self._columns = list(columns)
        self._cell = WriteOnlyCell
        self.info = WriteInfo()
        self._wb = Workbook(write_only=True)
        self._ws = self._wb.create_sheet(title=" ".join(re.sub(r"[\\/*?:\[\]]", " ", title).split())[:31] or "Выгрузка")
        self._ws.freeze_panes = "A2"
        for i, c in enumerate(self._columns, 1):
            width = {"text": 28, "list": 28}.get(c.kind, 16 if c.kind in ("datetime", "timestamp") else 14)
            self._ws.column_dimensions[get_column_letter(i)].width = max(width, min(len(c.header) + 3, 40))
        bold = Font(bold=True)
        fill = PatternFill("solid", start_color="E8ECF4", end_color="E8ECF4")
        head = []
        for c in self._columns:
            cell = WriteOnlyCell(self._ws, value=c.header)
            cell.font, cell.fill, cell.alignment = bold, fill, Alignment(wrap_text=True, vertical="center")
            head.append(cell)
        self._ws.append(head)
        self._last_col = get_column_letter(max(len(self._columns), 1))
        self._closed = False

    def write(self, values: Sequence[Any], tz: Optional[ZoneInfo] = None) -> None:
        from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
        out: List[Any] = []
        for column, value in zip(self._columns, values):
            v = to_xlsx_value(value, column.kind, tz)
            if isinstance(v, str):
                v = ILLEGAL_CHARACTERS_RE.sub("", v)
                if len(v) > MAX_CELL_CHARS:
                    v = v[:MAX_CELL_CHARS] + "…"
                    self.info.truncated_cells += 1
                if v.startswith(_FORMULA_START):          # текст, который openpyxl принял бы за формулу: сохраняем строкой
                    cell = self._cell(self._ws, value=v)
                    cell.data_type = "s"
                    v = cell
            out.append(v)
        self._ws.append(out)
        self.info.rows += 1

    def close(self) -> WriteInfo:
        if not self._closed:
            self._closed = True
            if self.info.rows:
                self._ws.auto_filter.ref = "A1:%s%d" % (self._last_col, self.info.rows + 1)
            self._wb.save(str(self._path))
            self.info.size = Path(self._path).stat().st_size
        return self.info


class PdfWriter(Writer):
    """PDF: таблица на страницах A4 альбомной ориентации с повторяющейся шапкой. Все строки хранятся в памяти (для расчёта ширины
    колонок), поэтому число строк ограничено PDF_MAX_ROWS."""

    def __init__(self, path: Path, columns: Sequence[OutColumn], title: str = "Выгрузка", subtitle: str = ""):
        if len(columns) > PDF_MAX_COLUMNS:
            raise FileProblem("В PDF помещается не более %d столбцов: уберите лишние или выберите CSV или XLSX" % PDF_MAX_COLUMNS, "too_many_columns")
        self._path = path
        self._columns = list(columns)
        self._title = title
        self._subtitle = subtitle
        self._rows: List[List[str]] = []
        self.info = WriteInfo()
        self._closed = False

    def write(self, values: Sequence[Any], tz: Optional[ZoneInfo] = None) -> None:
        if len(self._rows) >= PDF_MAX_ROWS:
            raise FileProblem("В PDF можно выгрузить не более %d строк: для больших выгрузок выберите CSV или XLSX" % PDF_MAX_ROWS, "too_many_rows")
        cells = []
        for column, value in zip(self._columns, values):
            text = to_text(value, column.kind, tz, ",", " ")
            if len(text) > 300:
                text = text[:300] + "…"
                self.info.truncated_cells += 1
            cells.append(text)
        self._rows.append(cells)
        self.info.rows += 1

    def close(self) -> WriteInfo:
        if self._closed:
            return self.info
        self._closed = True
        from xml.sax.saxutils import escape

        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

        for name, file in (("DejaVuSans", "DejaVuSans.ttf"), ("DejaVuSans-Bold", "DejaVuSans-Bold.ttf")):
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / file)))
        count = len(self._columns)
        size = 9 if count <= 6 else 8 if count <= 10 else 7
        base = ParagraphStyle("cell", fontName="DejaVuSans", fontSize=size, leading=size + 2)
        wrapped = ParagraphStyle("cell-wrap", parent=base, wordWrap="CJK")      # очень длинные «слова» (ссылки) переносятся где угодно
        head_style = ParagraphStyle("head", parent=base, fontName="DejaVuSans-Bold")
        page = landscape(A4)
        margin = 10 * mm
        usable = page[0] - 2 * margin
        # ширина колонок пропорциональна типичной длине содержимого (заголовок и первые 200 строк), но не меньше минимума
        weights = []
        for i, column in enumerate(self._columns):
            lengths = [len(r[i]) for r in self._rows[:200]] or [0]
            typical = sum(lengths) / len(lengths)
            weights.append(max(min(len(column.header), 22), min(typical, 40), 5))
        widths = [max(w / sum(weights) * usable, 24) for w in weights]
        scale = usable / sum(widths)
        widths = [w * scale for w in widths]

        def paragraph(text: str, style) -> Paragraph:
            safe = escape(text).replace("\n", "<br/>")
            return Paragraph(safe, wrapped if re.search(r"\S{28,}", text) else style)

        data = [[paragraph(c.header, head_style) for c in self._columns]]
        data.extend([paragraph(cell, base) for cell in row] for row in self._rows)
        table = LongTable(data, colWidths=widths, repeatRows=1)
        table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8ECF4")),
                                   ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#B8BEC9")),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                                   ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        title_style = ParagraphStyle("title", fontName="DejaVuSans-Bold", fontSize=13, leading=16)
        sub_style = ParagraphStyle("sub", fontName="DejaVuSans", fontSize=8, leading=10, textColor=colors.HexColor("#555555"))

        def footer(canvas, doc):
            canvas.saveState()
            canvas.setFont("DejaVuSans", 7)
            canvas.setFillColor(colors.HexColor("#777777"))
            canvas.drawRightString(page[0] - margin, 6 * mm, "Страница %d" % doc.page)
            canvas.drawString(margin, 6 * mm, "Афиша 11")
            canvas.restoreState()

        doc = SimpleDocTemplate(str(self._path), pagesize=page, leftMargin=margin, rightMargin=margin, topMargin=margin, bottomMargin=12 * mm,
                                title=self._title, author="Афиша 11")
        story = [Paragraph(escape(self._title), title_style)]
        if self._subtitle:
            story.append(Paragraph(escape(self._subtitle), sub_style))
        story.extend([Spacer(1, 4 * mm), table])
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
        self.info.size = Path(self._path).stat().st_size
        return self.info


def open_writer(path: Path, fmt: str, columns: Sequence[OutColumn], encoding: str = "utf-8", delimiter: str = ";",
                title: str = "Выгрузка", subtitle: str = "") -> Writer:
    """Открыть файл выгрузки для записи. Кодировка и разделитель действуют только для CSV (JSON — всегда UTF-8)."""
    if fmt == "csv":
        return CsvWriter(path, columns, encoding, delimiter)
    if fmt == "json":
        return JsonWriter(path, columns)
    if fmt == "xlsx":
        return XlsxWriter(path, columns, title)
    if fmt == "pdf":
        return PdfWriter(path, columns, title, subtitle)
    raise FileProblem("Формат «%s» не поддерживается для выгрузки" % fmt, "bad_format")


def file_size(path: Path) -> int:
    return Path(path).stat().st_size


CONTENT_TYPES = {
    "csv": "text/csv",
    "json": "application/json",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}
EXTENSIONS = {"csv": "csv", "json": "json", "xlsx": "xlsx", "pdf": "pdf"}


def content_type(fmt: str, encoding: str = "utf-8") -> str:
    base = CONTENT_TYPES.get(fmt, "application/octet-stream")
    if fmt == "csv":
        return "%s; charset=%s" % (base, "windows-1251" if encoding == "cp1251" else "utf-8")
    if fmt == "json":
        return base + "; charset=utf-8"
    return base
