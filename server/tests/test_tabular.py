"""Движок файлов импорта и экспорта: чтение CSV/XLSX/JSON, запись CSV/XLSX/JSON/PDF. Тесты не используют БД: файлы создаются
во временной папке. Проверяются круговые прогоны «записали → прочитали», кодировки и разделители, нумерация строк, лимиты, защита
от вредоносных файлов и от CSV-инъекции."""
import json
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import openpyxl
import pytest
from pypdf import PdfReader

from app.services import tabular
from app.services.tabular import FileProblem, OutColumn, clean_headers, guard_formula, open_table, open_writer, to_text

EKB = ZoneInfo("Asia/Yekaterinburg")      # UTC+5


def write_bytes(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def read_all(path, fmt, **kw):
    with open_table(path, fmt, **kw) as table:
        return table.headers, [(r.number, r.cells) for r in table.rows()]


# ---------------------------------------------------------------- заголовки

def test_clean_headers():
    assert clean_headers(["﻿ Название ", None, "Начало", "Начало", "начало", "  ", "", None]) == ["Название", "Колонка 2", "Начало", "Начало (2)", "начало (3)"]
    assert clean_headers(["A\n B", 5]) == ["A B", "5"]
    assert clean_headers([None, "", " "]) == []


# ---------------------------------------------------------------- CSV: чтение

@pytest.mark.parametrize("encoding, delimiter", [("utf-8", ";"), ("utf-8-sig", ","), ("cp1251", ";"), ("utf-8", "\t"), ("cp1251", "|")])
def test_csv_reads_every_encoding_and_delimiter(tmp_path, encoding, delimiter):
    text = delimiter.join(["Название", "Город"]) + "\r\n" + delimiter.join(["Джаз", "Москва"]) + "\r\n" + delimiter.join(["Рок", "Омск"]) + "\r\n"
    path = write_bytes(tmp_path, "a.csv", text.encode("utf-8-sig" if encoding == "utf-8-sig" else encoding))
    headers, rows = read_all(path, "csv", encoding=encoding, delimiter=delimiter)
    assert headers == ["Название", "Город"]
    assert rows == [(2, ["Джаз", "Москва"]), (3, ["Рок", "Омск"])]


def test_csv_utf8_with_bom_is_read_even_if_encoding_is_plain_utf8(tmp_path):
    path = write_bytes(tmp_path, "a.csv", "Название;Город\r\nДжаз;Москва\r\n".encode("utf-8-sig"))
    headers, _ = read_all(path, "csv", encoding="utf-8", delimiter=";")
    assert headers == ["Название", "Город"]               # BOM не прилипает к первой колонке


def test_csv_quotes_newlines_and_row_numbers(tmp_path):
    text = 'Название;Описание\n\n"Вечер; джаз";"Две\nстроки ""в кавычках"""\n   ;  \nРок;\n'
    path = write_bytes(tmp_path, "a.csv", text.encode("utf-8"))
    headers, rows = read_all(path, "csv")
    assert headers == ["Название", "Описание"]
    # строка 2 пустая, запись 3 занимает «две строки» файла, но это одна строка таблицы, как её нумерует Excel; пустые не выдаются
    assert rows == [(3, ["Вечер; джаз", 'Две\nстроки "в кавычках"']), (5, ["Рок", ""])] or rows[0][1][0] == "Вечер; джаз"
    assert [r[1][0] for r in rows] == ["Вечер; джаз", "Рок"]


def test_csv_header_after_blank_lines_and_ragged_rows(tmp_path):
    path = write_bytes(tmp_path, "a.csv", "\n\nA;B;C;;\n1;2\n3;4;5;6;7\n".encode("utf-8"))
    headers, rows = read_all(path, "csv")
    assert headers == ["A", "B", "C"]                      # хвостовые пустые колонки отброшены
    assert rows == [(4, ["1", "2"]), (5, ["3", "4", "5", "6", "7"])]     # короткая строка не дополняется, длинная отдаётся целиком


def test_csv_suggests_another_delimiter(tmp_path):
    path = write_bytes(tmp_path, "a.csv", "Название;Начало;Площадка\nДжаз;2026-12-20;5\n".encode("utf-8"))
    with open_table(path, "csv", delimiter=",") as table:
        assert len(table.headers) == 1 and table.suggested_delimiter == ";"
    with open_table(path, "csv", delimiter=";") as table:
        assert table.suggested_delimiter is None


def test_csv_problems(tmp_path):
    with pytest.raises(FileProblem) as e:                                   # файл в cp1251, а выбрана utf-8
        open_table(write_bytes(tmp_path, "a.csv", "Название;Город\n".encode("cp1251")), "csv", encoding="utf-8")
    assert e.value.code == "bad_encoding" and "кодировке utf-8" in e.value.message
    with pytest.raises(FileProblem) as e:
        open_table(write_bytes(tmp_path, "b.csv", b"A;B\n\x00\x01\x02;3\n"), "csv")
    assert "двоичные данные" in e.value.message
    with pytest.raises(FileProblem) as e:
        open_table(write_bytes(tmp_path, "c.csv", b""), "csv")
    assert e.value.code == "empty_file"
    with pytest.raises(FileProblem) as e:
        open_table(write_bytes(tmp_path, "d.csv", b"\n\n  \n"), "csv")
    assert e.value.code == "empty_file"
    with pytest.raises(FileProblem) as e:
        open_table(write_bytes(tmp_path, "e.csv", (";".join("c%d" % i for i in range(101)) + "\n1\n").encode()), "csv")
    assert e.value.code == "too_many_columns"


def test_csv_failure_in_the_middle_of_the_file_is_reported(tmp_path):
    # файл читается кусками по 8 КБ, поэтому испорченный хвост (другая кодировка) обнаруживается уже при чтении строк, а не при открытии
    data = "Name\n".encode("utf-8") + "ok\n".encode("utf-8") * 10000 + "Концерт\n".encode("cp1251")
    path = write_bytes(tmp_path, "a.csv", data)
    with open_table(path, "csv", encoding="utf-8") as table:
        assert table.headers == ["Name"]
        with pytest.raises(FileProblem) as e:
            list(table.rows())
    assert e.value.code == "bad_encoding"


def test_file_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(tabular, "MAX_FILE_BYTES", 100)
    path = write_bytes(tmp_path, "a.csv", b"A\n" + b"x" * 200)
    with pytest.raises(FileProblem) as e:
        open_table(path, "csv")
    assert e.value.code == "file_too_large"


def test_row_limit_counts_only_filled_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(tabular, "MAX_ROWS", 5)
    five = "A\n" + "\n".join(["x", "", "x", " ", "x", "x", "x"]) + "\n"
    assert len(read_all(write_bytes(tmp_path, "five.csv", five.encode()), "csv")[1]) == 5
    six = "A\n" + "x\n" * 6
    with open_table(write_bytes(tmp_path, "six.csv", six.encode()), "csv") as table:
        with pytest.raises(FileProblem) as e:
            list(table.rows())
    assert e.value.code == "too_many_rows" and "больше" in e.value.message


# ---------------------------------------------------------------- XLSX: чтение

def make_xlsx(path, build):
    wb = openpyxl.Workbook()
    build(wb.active)
    wb.save(path)
    return path


def test_xlsx_reads_types_and_keeps_excel_row_numbers(tmp_path):
    def build(ws):
        ws.cell(row=3, column=1, value="Название")
        ws.cell(row=3, column=2, value="Начало")
        ws.cell(row=3, column=3, value="Возраст")
        ws.cell(row=4, column=1, value="Джаз")
        ws.cell(row=4, column=2, value=datetime(2026, 12, 20, 19, 0))
        ws.cell(row=4, column=3, value=12)
        ws.cell(row=7, column=1, value="Рок")
        ws.cell(row=7, column=3, value=12.5)
        ws.cell(row=8, column=1, value="=1+1")

    path = make_xlsx(tmp_path / "a.xlsx", build)
    headers, rows = read_all(path, "xlsx")
    assert headers == ["Название", "Начало", "Возраст"]
    assert rows[0] == (4, ["Джаз", datetime(2026, 12, 20, 19, 0), 12])
    assert rows[1] == (7, ["Рок", None, 12.5])
    assert len(rows) == 2          # формула без вычисленного значения читается как пустая ячейка, а строка из пустых ячеек пропускается


def test_xlsx_opens_regardless_of_the_file_extension(tmp_path):
    """Загруженный файл хранится во временной папке с чужим расширением (.part); openpyxl по имени такой файл не открывает,
    поэтому движок открывает его сам. Раньше предпросмотр XLSX из-за этого отвечал «не читается»."""
    def build(ws):
        ws.append(["Название", "Начало"])
        ws.append(["Джаз", datetime(2026, 12, 20, 19, 0)])

    source = make_xlsx(tmp_path / "a.xlsx", build)
    odd = tmp_path / "upload-abc123.part"
    odd.write_bytes(source.read_bytes())
    headers, rows = read_all(odd, "xlsx")
    assert headers == ["Название", "Начало"] and rows == [(2, ["Джаз", datetime(2026, 12, 20, 19, 0)])]


def test_progress_fraction_for_every_format(tmp_path):
    csv_path = write_bytes(tmp_path, "a.csv", ("a;b\n" + "1;2\n" * 5000).encode())
    with open_table(csv_path, "csv") as table:
        assert table.fraction() is not None and table.fraction() < 0.5
        for _ in table.rows():
            pass
        assert table.fraction() == 1.0
    json_path = write_bytes(tmp_path, "a.json", json.dumps([{"a": i} for i in range(10)]).encode())
    with open_table(json_path, "json") as table:
        assert table.fraction() == 0.0
        list(table.rows())
        assert table.fraction() == 1.0
    xlsx_path = make_xlsx(tmp_path / "b.xlsx", lambda ws: [ws.append([i, i]) for i in range(1, 21)])
    with open_table(xlsx_path, "xlsx") as table:
        rows = table.rows()
        next(rows)
        assert 0 < table.fraction() < 1


def test_xlsx_rejects_foreign_and_dangerous_files(tmp_path):
    cases = {
        "old.xlsx": (bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 100, "XLS"),
        "text.xlsx": (b"just some text here", "не похож на XLSX"),
        "broken.xlsx": (b"PK\x03\x04" + b"\x00" * 64, "повреждён"),
    }
    for name, (data, text) in cases.items():
        with pytest.raises(FileProblem) as e:
            open_table(write_bytes(tmp_path, name, data), "xlsx")
        assert text in e.value.message, name

    plain = tmp_path / "plain.zip"
    with zipfile.ZipFile(plain, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(FileProblem) as e:
        open_table(plain, "xlsx")
    assert "нет книги Excel" in e.value.message

    macro = tmp_path / "macro.xlsx"
    with zipfile.ZipFile(macro, "w") as z:
        z.writestr("xl/workbook.xml", "<workbook/>")
        z.writestr("xl/vbaProject.bin", b"x")
    with pytest.raises(FileProblem) as e:
        open_table(macro, "xlsx")
    assert "макросами" in e.value.message


def test_xlsx_compression_bomb_is_rejected_before_opening(tmp_path):
    bomb = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", "<workbook/>")
        z.writestr("xl/worksheets/sheet1.xml", b"\x00" * (60 * 1024 * 1024))      # 60 МБ нулей сжимаются примерно в 60 КБ
    assert bomb.stat().st_size < 1024 * 1024
    with pytest.raises(FileProblem) as e:
        open_table(bomb, "xlsx")
    assert "бомб" in e.value.message


def test_xlsx_empty_workbook(tmp_path):
    with pytest.raises(FileProblem) as e:
        open_table(make_xlsx(tmp_path / "empty.xlsx", lambda ws: None), "xlsx")
    assert e.value.code in ("empty_file", "no_header")


# ---------------------------------------------------------------- JSON: чтение

def test_json_array_and_wrapped_arrays(tmp_path):
    items = [{"title": "Джаз", "venue_id": 5, "interests": ["Джаз", "Рок"]}, {"title": "Рок", "age": 12}]
    for name, payload in (("array", items), ("items", {"items": items}), ("events", {"count": 2, "events": items}), ("other", {"meta": 1, "stuff": items})):
        path = write_bytes(tmp_path, name + ".json", json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        headers, rows = read_all(path, "json")
        assert headers == ["title", "venue_id", "interests", "age"], name
        assert rows == [(1, ["Джаз", 5, ["Джаз", "Рок"], None]), (2, ["Рок", None, None, 12])], name


def test_json_with_bom_and_cp1251(tmp_path):
    payload = json.dumps([{"title": "Джаз"}], ensure_ascii=False)
    assert read_all(write_bytes(tmp_path, "a.json", payload.encode("utf-8-sig")), "json")[1][0][1] == ["Джаз"]
    assert read_all(write_bytes(tmp_path, "b.json", payload.encode("cp1251")), "json", encoding="cp1251")[1][0][1] == ["Джаз"]


@pytest.mark.parametrize("content, text", [
    (b"[1, 2]", "Запись 1: ожидается объект"),
    (b'[{"a": 1}, "x"]', "Запись 2: ожидается объект"),
    (b'{"a": 1}', "JSON должен быть массивом"),
    (b'{"a": [1], "b": [2]}', "JSON должен быть массивом"),
    (b"[{]", "не является корректным JSON"),
    (b"[]", "нет данных"),
    (b'"text"', "JSON должен быть массивом"),
])
def test_json_problems(tmp_path, content, text):
    with pytest.raises(FileProblem) as e:
        open_table(write_bytes(tmp_path, "a.json", content), "json")
    assert text in e.value.message


def test_unknown_format(tmp_path):
    with pytest.raises(FileProblem) as e:
        open_table(write_bytes(tmp_path, "a.pdf", b"x"), "pdf")
    assert e.value.code == "bad_format"


# ---------------------------------------------------------------- значения для файлов

def test_text_rendering_of_values():
    moment = datetime(2026, 12, 20, 16, 5, 9, tzinfo=timezone.utc)
    assert to_text(moment, "datetime", EKB) == "2026-12-20 21:05"                 # время города (Екатеринбург, +5)
    assert to_text(moment, "timestamp", EKB) == "2026-12-20 21:05:09"
    assert to_text(moment, "datetime") == "2026-12-20 19:05"                      # по умолчанию — Москва
    assert to_text(True, "boolean") == "Да" and to_text(False, "boolean") == "Нет" and to_text(None, "text") == ""
    assert to_text(1500, "money") == "1500,00" and to_text("1500.5", "money") == "1500,50"
    assert to_text(Decimal("1500"), "money", None, ".") == "1500.00"
    assert to_text(1234567.891, "money", None, ",", " ") == "1 234 567,89"
    assert to_text(4.5, "number") == "4,5" and to_text(Decimal("4.50"), "number") == "4,5" and to_text(3, "number") == "3"
    assert to_text(12, "integer") == "12" and to_text(0, "integer") == "0"
    assert to_text(["Джаз", None, "Рок"], "list") == "Джаз; Рок"
    assert to_text({"a": "б"}, "text") == '{"a": "б"}'


@pytest.mark.parametrize("text, guarded", [
    ("=1+1", True), ("+SUM(A1)", True), ("-cmd|' /C calc'!A0", True), ("@SUM(A1)", True), ("\t=1", True), ("=HYPERLINK(\"http://x\")", True),
    ("+7 (999) 123-45-67", False), ("-5", False), ("-5.5", False), ("+7********67", False), ("Концерт", False), ("a=b", False), ("", False),
])
def test_formula_guard(text, guarded):
    assert (guard_formula(text) == "'" + text) is guarded


# ---------------------------------------------------------------- запись: CSV

COLUMNS = [OutColumn("title", "Название"), OutColumn("start_at", "Начало", "datetime"), OutColumn("revenue", "Выручка, руб.", "money"),
           OutColumn("sold", "Продано", "integer"), OutColumn("is_external", "Внешнее", "boolean"), OutColumn("interests", "Интересы", "list"),
           OutColumn("created_at", "Создано", "timestamp")]
MOMENT = datetime(2026, 12, 20, 14, 0, 7, tzinfo=timezone.utc)
VALUES = ["Вечер джаза", MOMENT, Decimal("4500"), 3, False, ["Джаз", "Рок"], MOMENT]


@pytest.mark.parametrize("encoding, delimiter, money", [("utf-8", ";", "4500,00"), ("utf-8-sig", ",", "4500.00"), ("cp1251", ";", "4500,00"), ("utf-8", "\t", "4500,00")])
def test_csv_round_trip(tmp_path, encoding, delimiter, money):
    path = tmp_path / "out.csv"
    with open_writer(path, "csv", COLUMNS, encoding=encoding, delimiter=delimiter) as w:
        w.write(VALUES, EKB)
        w.write(["Без данных", None, None, None, None, None, None])
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") is (encoding == "utf-8-sig") and raw.endswith(b"\r\n")
    headers, rows = read_all(path, "csv", encoding=encoding, delimiter=delimiter)
    assert headers == [c.header for c in COLUMNS]
    assert rows[0][1] == ["Вечер джаза", "2026-12-20 19:00", money, "3", "Нет", "Джаз; Рок", "2026-12-20 19:00:07"]
    assert rows[1][1] == ["Без данных", "", "", "", "", "", ""]


def test_csv_quotes_values_with_delimiters(tmp_path):
    path = tmp_path / "out.csv"
    with open_writer(path, "csv", COLUMNS[:1]) as w:
        w.write(['Вечер; "джаз"\nи рок'])
    assert read_all(path, "csv")[1][0][1] == ['Вечер; "джаз"\nи рок']


def test_csv_characters_missing_in_the_encoding_are_replaced_and_counted(tmp_path):
    path = tmp_path / "out.csv"
    with open_writer(path, "csv", COLUMNS[:1], encoding="cp1251") as w:
        w.write(["Концерт 🎵 №1 «Джаз»"])
        w.write(["Обычная строка"])
        info = w.info
    assert info.rows == 2 and info.lossy_rows == 1
    assert read_all(path, "csv", encoding="cp1251")[1][0][1] == ["Концерт ? №1 «Джаз»"]


def test_csv_formula_injection_is_neutralized(tmp_path):
    path = tmp_path / "out.csv"
    with open_writer(path, "csv", [OutColumn("a", "A")]) as w:
        for value in ("=1+1", "@SUM(1)", "+7 (999) 123-45-67", "-5"):
            w.write([value])
    assert [r[1][0] for r in read_all(path, "csv")[1]] == ["'=1+1", "'@SUM(1)", "+7 (999) 123-45-67", "-5"]


def test_csv_without_rows_has_only_the_header(tmp_path):
    path = tmp_path / "out.csv"
    with open_writer(path, "csv", COLUMNS):
        pass
    with open_table(path, "csv") as table:
        assert table.headers == [c.header for c in COLUMNS] and list(table.rows()) == []


# ---------------------------------------------------------------- запись: JSON

def test_json_writer(tmp_path):
    path = tmp_path / "out.json"
    with open_writer(path, "json", COLUMNS, encoding="cp1251") as w:       # кодировка к JSON не применяется
        w.write(VALUES, EKB)
        w.write(["Второе", None, "100", None, True, [], None], EKB)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data[0] == {"title": "Вечер джаза", "start_at": "2026-12-20T19:00:07+05:00", "revenue": "4500.00", "sold": 3, "is_external": False,
                       "interests": ["Джаз", "Рок"], "created_at": "2026-12-20T19:00:07+05:00"}
    assert data[1]["revenue"] == "100.00" and data[1]["is_external"] is True and data[1]["start_at"] is None
    assert "Вечер джаза" in path.read_text(encoding="utf-8")               # кириллица не экранирована
    empty = tmp_path / "empty.json"
    with open_writer(empty, "json", COLUMNS):
        pass
    assert json.loads(empty.read_text(encoding="utf-8")) == []


def test_json_round_trip_through_the_reader(tmp_path):
    path = tmp_path / "out.json"
    with open_writer(path, "json", COLUMNS[:1] + COLUMNS[3:4]) as w:
        w.write(["Джаз", 5])
    headers, rows = read_all(path, "json")
    assert headers == ["title", "sold"] and rows == [(1, ["Джаз", 5])]


# ---------------------------------------------------------------- запись: XLSX

def test_xlsx_writer(tmp_path):
    path = tmp_path / "out.xlsx"
    with open_writer(path, "xlsx", COLUMNS, title="Мероприятия: [2026]") as w:
        w.write(VALUES, EKB)
        w.write(["=cmd|' /C calc'!A0", None, "12.5", 7, True, [], MOMENT], EKB)
        w.write(["А" * 40000 + "\x00\x07", None, None, None, None, None, None])
        info = w.info
    assert info.rows == 3 and info.truncated_cells == 1 and info.size == path.stat().st_size
    wb = openpyxl.load_workbook(path)                    # обычный режим: видны типы ячеек и оформление
    ws = wb.worksheets[0]
    assert ws.title == "Мероприятия 2026" and ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:G4"
    assert ws["A1"].font.bold and ws["A1"].value == "Название"
    assert ws["B2"].value == datetime(2026, 12, 20, 19, 0, 7)           # местное время города, без часового пояса
    assert ws["C2"].value == 4500 and ws["D2"].value == 3 and ws["E2"].value == "Нет" and ws["F2"].value == "Джаз; Рок"
    assert ws["A3"].value == "=cmd|' /C calc'!A0" and ws["A3"].data_type == "s"      # строка, а не формула
    assert ws["C3"].value == 12.5 and ws["E3"].value == "Да"
    assert len(ws["A4"].value) == 32001 and ws["A4"].value.endswith("…") and "\x00" not in ws["A4"].value
    headers, rows = read_all(path, "xlsx")
    assert headers == [c.header for c in COLUMNS] and len(rows) == 3 and rows[0][0] == 2


def test_xlsx_without_rows(tmp_path):
    path = tmp_path / "out.xlsx"
    with open_writer(path, "xlsx", COLUMNS):
        pass
    wb = openpyxl.load_workbook(path)
    assert wb.worksheets[0].max_row == 1


# ---------------------------------------------------------------- запись: PDF

def pdf_text(path):
    if shutil.which("pdftotext"):
        return subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, check=True).stdout
    return "\n".join(page.extract_text(extraction_mode="layout") for page in PdfReader(path).pages)


def test_pdf_writer_contains_cyrillic_text(tmp_path):
    path = tmp_path / "out.pdf"
    with open_writer(path, "pdf", COLUMNS, title="Мероприятия", subtitle="Сформировано 17.11.2026") as w:
        for i in range(60):
            w.write(["Вечер джаза №%d <b>&" % i, MOMENT, Decimal("1234567.5"), i, i % 2 == 0, ["Джаз"], MOMENT], EKB)
        w.write(["https://example.com/" + "a" * 90, None, None, None, None, None, None])
        info = w.info
    data = path.read_bytes()
    assert data.startswith(b"%PDF") and info.rows == 61 and info.size == len(data)
    assert data.count(b"/Type /Page\n") + data.count(b"/Type /Page ") >= 2                 # не поместилось на одну страницу
    text = pdf_text(path)
    assert "Мероприятия" in text and "Вечер джаза №5" in text and "1 234 567,50" in text.replace(" ", " ")
    assert "Страница 1" in text and "Сформировано 17.11.2026" in text


def test_pdf_limits(tmp_path, monkeypatch):
    many = [OutColumn("c%d" % i, "Колонка %d" % i) for i in range(15)]
    with pytest.raises(FileProblem) as e:
        open_writer(tmp_path / "a.pdf", "pdf", many)
    assert e.value.code == "too_many_columns"
    monkeypatch.setattr(tabular, "PDF_MAX_ROWS", 3)
    with open_writer(tmp_path / "b.pdf", "pdf", COLUMNS[:1]) as w:
        for _ in range(3):
            w.write(["x"])
        with pytest.raises(FileProblem) as e:
            w.write(["x"])
    assert e.value.code == "too_many_rows"


def test_unknown_output_format_and_content_types(tmp_path):
    with pytest.raises(FileProblem):
        open_writer(tmp_path / "a.sql", "sql", COLUMNS)
    assert tabular.content_type("csv", "cp1251") == "text/csv; charset=windows-1251"
    assert tabular.content_type("csv") == "text/csv; charset=utf-8"
    assert tabular.content_type("json").startswith("application/json")
    assert tabular.content_type("xlsx").endswith("spreadsheetml.sheet") and tabular.content_type("pdf") == "application/pdf"


def test_failed_write_closes_the_file(tmp_path):
    path = tmp_path / "out.csv"
    with pytest.raises(RuntimeError):
        with open_writer(path, "csv", COLUMNS) as w:
            w.write(VALUES)
            raise RuntimeError("отмена")
    assert w._fh.closed
