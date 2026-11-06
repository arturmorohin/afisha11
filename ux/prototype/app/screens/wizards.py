# -*- coding: utf-8 -*-
"""F28 Мастер импорта (4 шага) · F29 Мастер экспорта (3 шага) · F41 Шаблоны импорта и экспорта (+ диалог template_edit)"""
import csv
import json
import os
import tempfile
from datetime import datetime, timedelta

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QFileDialog, QHBoxLayout, QTextEdit, QWidget

from .. import fmt, mock
from ..registry import dialog, page
from ..screen import Screen, clear_layout
from ..widgets.basic import (STRETCH, ChipGroup, Field, StepBar, btn, card, col, empty_state, hsep, icon_btn, kpi, lbl, line_edit,
                             note, row, status_text)
from ..widgets.dialogs import Dialog, ask
from ..widgets.table import Col, DataTable
from .common import combo, date_filter, date_value

SAMPLE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "resources", "sample")

TARGETS = [("title", "Название", True), ("starts_at", "Дата и время начала", True), ("venue", "Площадка", True),
           ("category", "Категория", False), ("price", "Цена от, ₽", False), ("description", "Описание", False)]
AUTO = {"title": ["назван", "title", "name"], "starts_at": ["дата", "date", "начал", "start"], "venue": ["площад", "venue", "место"],
        "category": ["категор", "category"], "price": ["цена", "price", "стоимост"], "description": ["описан", "desc"]}
ENCODINGS = [("utf-8-sig", "UTF-8"), ("cp1251", "Windows-1251")]
DELIMS = [(";", "; (точка с запятой)"), (",", ", (запятая)"), ("\t", "Табуляция")]
DATE_FORMATS = ["%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d"]
MAX_ROWS, MAX_BYTES = 5000, 5 * 1024 * 1024


def out_dir(ctx):
    """Папка для файлов экспорта: в тестах и без графической оболочки — временная, иначе «Документы» пользователя."""
    if ctx.test_mode or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return tempfile.gettempdir()
    d = os.path.join(os.path.expanduser("~"), "Documents")
    return d if os.path.isdir(d) else os.path.expanduser("~")


SAMPLE_ROWS = [      # (название, через сколько дней, площадка, категория, цена, описание)
    ("Вечер джаза: Квартет Козлова", 20, "20:00", "Театр на Таганке", "Концерты", "2500", "Камерный вечер джазовых стандартов"),
    ("Симфонический вечер: Прокофьев", 27, "19:00", "Московская консерватория", "Концерты", "1800", "Седьмая симфония и фортепианный концерт"),
    ("Лекция «Тайны русских усадеб»", 25, "19:30", "Лекторий «Знание»", "Лекции и образование", "600", "Лекция с презентацией и вопросами из зала"),
    ("Стендап: Открытый микрофон", 18, "21:00", "Клуб «Икра»", "Стендап", "1000", "Вечер с новыми комиками"),
    ("Выставка «Свет и цвет»", 34, "11:00", "Галерея «Современник»", "Выставки", "500", "Интерактивная экспозиция о цвете"),
    ("Хоккей: Динамо — Спартак", 36, "19:00", "ВТБ Арена", "Спорт", "1500", "Матч регулярного чемпионата"),
    ("Кинопоказ: «Зеркало»", 41, "20:00", "Кинотеатр «Иллюзион»", "Кино", "700", "Фильм Тарковского с обсуждением"),
    ("Рождественский гала-концерт", 56, "18:00", "БКЗ «Октябрьский»", "Концерты", "3200", "Праздничный концерт симфонического оркестра"),
    ("", 46, "19:00", "Крокус Сити Холл", "Концерты", "2000", "Пустое название — строка с ошибкой"),
    ("Фестиваль «Зима»", None, "12:00", "Парк «Лужники»", "Фестивали", "1200", "Несуществующая дата — строка с ошибкой"),
    ("Театр теней", 54, "19:00", "Неизвестный зал", "Театр", "900", "Площадки нет в справочнике — строка с ошибкой"),
    ("Концерт по заявкам", 58, "19:00", "Крокус Сити Холл", "Концерты", "-500", "Отрицательная цена — строка с ошибкой"),
]


def make_sample(path=None):
    """Пример файла для импорта: 12 строк, 4 из них с ошибками. Даты считаются от «сегодня», поэтому пример не устаревает."""
    path = path or os.path.join(tempfile.gettempdir(), "afisha11_events_sample.csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Название", "Дата", "Площадка", "Категория", "Цена", "Описание"])
        for title, days, hhmm, venue, cat, price, desc in SAMPLE_ROWS:
            when = "31.02.2026 " + hhmm if days is None else (mock.TODAY + timedelta(days=days)).strftime("%d.%m.%Y ") + hhmm
            w.writerow([title, when, venue, cat, price, desc])
    return path


# ================================================================ разбор файла и проверка строк
def read_source(path, fmt_, enc, delim, header):
    """Возвращает (колонки, строки-словари). Бросает ValueError с понятным сообщением."""
    if not path or not os.path.isfile(path):
        raise ValueError("Файл не найден.")
    if os.path.getsize(path) > MAX_BYTES:
        raise ValueError("Файл больше 5 МБ. Разбейте его на части.")
    try:
        with open(path, encoding=enc, newline="") as f:
            if fmt_ == "json":
                data = json.load(f)
                if not isinstance(data, list) or not data or not all(isinstance(x, dict) for x in data):
                    raise ValueError("JSON должен быть непустым списком объектов.")
                cols = []
                for x in data:
                    for k in x:
                        if k not in cols:
                            cols.append(k)
                rows = [{c: ("" if x.get(c) is None else str(x.get(c))) for c in cols} for x in data]
            else:
                lines = list(csv.reader(f, delimiter=delim))
                lines = [ln for ln in lines if any(c.strip() for c in ln)]
                if not lines:
                    raise ValueError("Файл пуст.")
                if header:
                    cols, body = [c.strip() or f"Колонка {i + 1}" for i, c in enumerate(lines[0])], lines[1:]
                else:
                    cols, body = [f"Колонка {i + 1}" for i in range(len(lines[0]))], lines
                if len(cols) < 2:
                    raise ValueError("Найдена одна колонка. Проверьте разделитель.")
                rows = [{c: (ln[i].strip() if i < len(ln) else "") for i, c in enumerate(cols)} for ln in body]
    except UnicodeDecodeError:
        raise ValueError("Не удалось прочитать файл в выбранной кодировке. Попробуйте Windows-1251.") from None
    except json.JSONDecodeError as ex:
        raise ValueError(f"Некорректный JSON: {ex.msg} (строка {ex.lineno}).") from None
    if len(rows) > MAX_ROWS:
        raise ValueError(f"В файле {len(rows)} строк — больше лимита {MAX_ROWS}.")
    if not rows:
        raise ValueError("В файле нет строк с данными.")
    return cols, rows


def parse_date(text):
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), f)
        except ValueError:
            continue
    return None


def validate_row(db, raw, mapping, seen):
    """(данные для save_event | None, [ошибки])."""
    g = lambda k: raw.get(mapping.get(k) or "", "").strip() if mapping.get(k) else ""
    errs = []
    title = g("title")
    if len(title) < 5:
        errs.append("Название — минимум 5 символов" if title else "Пустое название")
    starts = parse_date(g("starts_at")) if g("starts_at") else None
    if not g("starts_at"):
        errs.append("Не указана дата")
    elif starts is None:
        errs.append(f"Неверная дата «{g('starts_at')}»")
    elif starts <= mock.NOW:
        errs.append("Дата в прошлом")
    venue = next((v for v in db.venues.values() if v["name"].lower() == g("venue").lower()), None) if g("venue") else None
    if not g("venue"):
        errs.append("Не указана площадка")
    elif venue is None:
        errs.append(f"Площадки «{g('venue')}» нет в справочнике")
    cat_id = 1
    if g("category"):
        cat = next((c for c in mock.CATEGORIES if c[1].lower() == g("category").lower()), None)
        if cat is None:
            errs.append(f"Категории «{g('category')}» нет в справочнике")
        else:
            cat_id = cat[0]
    price = 1000
    if g("price"):
        try:
            price = int(float(g("price").replace(" ", "").replace(",", ".")))
            if price < 0:
                errs.append("Цена не может быть отрицательной")
        except ValueError:
            errs.append(f"Цена «{g('price')}» не число")
    if not errs:
        key = (title.lower(), starts, venue["id"])
        dup = any(e["title"].lower() == title.lower() and e["starts_at"] == starts and e["venue_id"] == venue["id"] for e in db.events)
        if dup or key in seen:
            errs.append("Дубликат: такое мероприятие уже есть")
        seen.add(key)
    if errs:
        return None, errs
    return dict(title=title, starts=starts, venue=venue, category_id=cat_id, price=price, description=g("description")), []


# ================================================================ общий каркас мастера
class Wizard(Screen):
    TITLE = SUBTITLE = ""
    STEPS = []
    CANCEL_TID = FINISH_TID = ""
    LAST_LABEL = "Готово"
    EXIT_ROUTE = "org_events"

    def cancel_tid(self):
        return self.CANCEL_TID

    def finish_tid(self):
        return self.FINISH_TID

    def build(self):
        self.step = 0
        self.confirmed = False
        self.header(self.TITLE, self.SUBTITLE)
        self.bar = StepBar(self.STEPS, 0)
        self.add(card(self.bar, margins=(18, 8)))
        self.body = col(spacing=12)
        self.add(self.body)
        self.b_cancel = btn("Отмена", "ghost", on=self.cancel)
        self.b_cancel.setObjectName("btn_wiz_cancel")
        self.b_back = btn("Назад", "secondary", on=self.prev)
        self.b_back.setObjectName("btn_wiz_back")
        self.b_next = btn("Далее", on=self.next)
        self.b_next.setObjectName("btn_wiz_next")
        self.bind(self.cancel_tid(), self.b_cancel)
        self.bind(self.finish_tid(), self.b_next)
        self.footer = row(self.b_cancel, STRETCH, self.b_back, self.b_next, spacing=8)     # закреплена под прокруткой страницы
        self.stretch()
        self.init_state()
        self.show_step(0)

    def on_refresh(self):
        """F5 в мастере не сбрасывает введённое."""

    def init_state(self):
        pass

    def show_step(self, i):
        self.step = i
        clear_layout(self.body.layout())
        self.bar.set_current(i)
        getattr(self, f"step{i}")()
        self.update_nav()

    def update_nav(self):
        last = self.step == len(self.STEPS) - 1
        self.b_back.setVisible(0 < self.step < len(self.STEPS) - 1)
        self.b_cancel.setVisible(not last)
        self.b_next.setText(self.next_label() if not last else self.LAST_LABEL)
        self.b_next.setEnabled(self.can_next())

    def next_label(self):
        return "Далее"

    def can_next(self):
        return True

    def prev(self):
        if self.step > 0:
            self.show_step(self.step - 1)

    def next(self):
        if not self.can_next():
            return
        if self.step == len(self.STEPS) - 1:
            return self.finish()
        if self.leave_step(self.step) is False:
            return
        self.show_step(self.step + 1)

    def leave_step(self, i):
        return True

    def leave(self):
        self.confirmed = True
        self.go(self.EXIT_ROUTE)

    def cancel(self):
        if self.step == 0:
            return self.leave()
        ask(self, "Прервать мастер?", self.cancel_text(), ok="Прервать", cancel="Продолжить", danger=True, on_yes=self.leave)

    def cancel_text(self):
        return "Введённые настройки будут потеряны."

    def guard_leave(self, proceed):
        """Уход из середины мастера (меню, «назад», ссылка на шаблоны) требует подтверждения: настройки шагов не сохраняются."""
        if self.confirmed or self.step == 0 or self.step == len(self.STEPS) - 1:
            return False

        def go_on():
            self.confirmed = True
            proceed()
        ask(self, "Прервать мастер?", self.cancel_text(), ok="Прервать", cancel="Продолжить", danger=True, on_yes=go_on)
        return True

    def finish(self):
        self.leave()


# ================================================================ F28 Мастер импорта
@page("import_wizard")
class ImportWizard(Wizard):
    TITLE = "Мастер импорта"
    SUBTITLE = "Загрузите CSV или JSON, сопоставьте колонки, проверьте данные и импортируйте мероприятия как черновики."
    STEPS = ["Файл", "Сопоставление", "Проверка", "Готово"]
    CANCEL_TID, FINISH_TID = "import_wizard.cancel", "import_wizard.finish"
    LAST_LABEL = "Готово"

    def init_state(self):
        self.path, self.fmt, self.enc, self.delim, self.header_row = None, "csv", "utf-8-sig", ";", True
        self.cols, self.rows, self.read_error = [], [], ""
        self.mapping = {}
        self.checked, self.mode, self.result = [], "valid", None
        self.tpl_id = self.params.get("template_id")
        self.import_templates = [t for t in self.db.templates if t["kind"] == "import"]

    def cancel_text(self):
        return "Импорт будет прерван. Транзакция откатывается, в базе ничего не изменится."

    # ---- шаг 1: файл
    def step0(self):
        lay = self.body.layout()
        if self.tpl_id:
            t = next((x for x in self.db.templates if x["id"] == self.tpl_id), None)
            if t:
                lay.addWidget(note(f"Шаблон «{t['name']}» будет применён на шаге «Сопоставление».", "info"))
        choose = btn("Выбрать файл…", icon="upload", on=self.choose_file)
        choose.setObjectName("btn_choose_file")
        sample = btn("Использовать пример", "secondary", on=lambda: self.load(make_sample()))
        sample.setObjectName("btn_use_sample")
        self.file_lbl = lbl(self.file_text(), "muted", wrap=True)
        self.fmt_chips = ChipGroup([("csv", "CSV"), ("json", "JSON")], multi=False, selected=[self.fmt])
        self.fmt_chips.changed.connect(self.opts_changed)
        self.enc_cb = combo(ENCODINGS, self.enc)
        self.delim_cb = combo(DELIMS, self.delim)
        self.hdr_chk = QCheckBox("Первая строка — заголовки колонок")
        self.hdr_chk.setChecked(self.header_row)
        self.enc_cb.currentIndexChanged.connect(self.opts_changed)
        self.delim_cb.currentIndexChanged.connect(self.opts_changed)
        self.hdr_chk.stateChanged.connect(self.opts_changed)
        lay.addWidget(card(lbl("Файл с мероприятиями", "h3"), row(choose, sample, STRETCH, spacing=8), self.file_lbl,
                           lbl("Размер до 5 МБ, до 5000 строк. Пример содержит 12 строк, из них 4 с ошибками — чтобы показать проверку.", "small", wrap=True),
                           margins=18, spacing=10))
        lay.addWidget(card(lbl("Параметры чтения", "h3"), row(Field("Формат", self.fmt_chips), Field("Кодировка", self.enc_cb),
                                                            Field("Разделитель (CSV)", self.delim_cb), spacing=12), self.hdr_chk,
                           margins=18, spacing=10))
        self.delim_cb.setEnabled(self.fmt == "csv")
        self.err_box = col(spacing=0)
        lay.addWidget(self.err_box)
        self.preview_box = col(spacing=8)
        lay.addWidget(self.preview_box)
        self.refresh_preview()

    def file_text(self):
        if not self.path:
            return "Файл не выбран."
        return f"{os.path.basename(self.path)} · {os.path.getsize(self.path) / 1024:.1f} КБ"

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите файл импорта", os.path.expanduser("~"), "Таблицы (*.csv *.json *.txt)")
        if path:
            self.load(path)

    def load(self, path):
        self.path = path
        if path.lower().endswith(".json"):
            self.fmt, self.enc = "json", "utf-8-sig"
        self.show_step(0)

    def opts_changed(self, *_):
        self.fmt = (self.fmt_chips.selected or ["csv"])[0]
        self.enc, self.delim, self.header_row = self.enc_cb.currentData(), self.delim_cb.currentData(), self.hdr_chk.isChecked()
        self.delim_cb.setEnabled(self.fmt == "csv")
        self.refresh_preview()
        self.update_nav()

    def refresh_preview(self):
        clear_layout(self.err_box.layout())
        clear_layout(self.preview_box.layout())
        self.cols, self.rows, self.read_error = [], [], ""
        self.file_lbl.setText(self.file_text())
        if not self.path:
            return
        try:
            self.cols, self.rows = read_source(self.path, self.fmt, self.enc, self.delim, self.header_row)
        except ValueError as ex:
            self.read_error = str(ex)
            self.err_box.layout().addWidget(note(self.read_error, "error", "Файл не прочитан"))
            return
        self.auto_map()
        t = DataTable([Col(c, c, 0) for c in self.cols[:6]], multi_sort=False)
        t.MIN_STRETCH = 120
        t._apply_widths()
        t.set_rows(self.rows[:5])
        self.preview_box.layout().addWidget(card(row(lbl("Предпросмотр", "h3"), STRETCH, lbl(f"Строк в файле: {len(self.rows)} · колонок: {len(self.cols)}", "small")),
                                                 t, margins=18, spacing=8))

    def auto_map(self):
        self.mapping = {}
        for key, _, _ in TARGETS:
            for c in self.cols:
                if any(h in c.lower() for h in AUTO[key]):
                    self.mapping[key] = c
                    break

    # ---- шаг 2: сопоставление
    def step1(self):
        lay = self.body.layout()
        self.map_cbs = {}
        rows_ = []
        for key, title, req in TARGETS:
            cb = combo([("", "— не загружать —")] + [(c, c) for c in self.cols], self.mapping.get(key, ""))
            cb.setObjectName(f"map_{key}")
            cb.currentIndexChanged.connect(lambda *_: self.map_changed())
            self.map_cbs[key] = cb
            rows_.append(row(col(lbl(title + (" *" if req else ""), "h3"), lbl("обязательное поле" if req else "необязательное", "small"), spacing=0),
                             STRETCH, cb, spacing=12))
            cb.setMinimumWidth(260)
            rows_.append(hsep())
        rows_.pop()
        tpl = combo([(0, "— без шаблона —")] + [(t["id"], t["name"]) for t in self.import_templates], self.tpl_id or 0)
        tpl.setObjectName("map_template")
        tpl.currentIndexChanged.connect(lambda *_: self.apply_template(tpl.currentData()))
        self.tpl_cb = tpl
        self.tpl_name = line_edit("Название нового шаблона", max_len=60)
        self.tpl_name.setObjectName("tpl_name")
        save_tpl = btn("Сохранить как шаблон", "secondary", icon="save", on=self.save_template)
        save_tpl.setObjectName("btn_save_template")
        manage = btn("Управление шаблонами", "link", on=lambda: self.go("templates"))
        manage.setObjectName("btn_manage_templates")
        self.bind("import_wizard.templates", manage)
        lay.addWidget(card(lbl("Шаблон сопоставления", "h3"), row(Field("Использовать шаблон", tpl), STRETCH, manage, spacing=12),
                           row((self.tpl_name, 1), save_tpl, spacing=8), margins=18, spacing=10))
        self.map_err = col(spacing=0)
        lay.addWidget(card(lbl("Поля мероприятия ← колонки файла", "h3"), *rows_, margins=18, spacing=10))
        lay.addWidget(self.map_err)
        if self.tpl_id and not getattr(self, "_tpl_applied", False):
            self._tpl_applied = True
            self.apply_template(self.tpl_id)
        self.map_changed()

    def map_changed(self):
        self.mapping = {k: cb.currentData() for k, cb in self.map_cbs.items() if cb.currentData()}
        clear_layout(self.map_err.layout())
        miss = [t for k, t, req in TARGETS if req and k not in self.mapping]
        if miss:
            self.map_err.layout().addWidget(note("Сопоставьте обязательные поля: " + ", ".join(miss) + ".", "warning"))
        self.update_nav()

    def apply_template(self, tid):
        t = next((x for x in self.import_templates if x["id"] == tid), None)
        if not t:
            return
        target_by_title = {"title": "title", "starts_at": "starts_at", "venue": "venue", "price": "price", "category": "category", "description": "description"}
        for src, tgt in t["mapping"].items():
            key = target_by_title.get(tgt, tgt)
            if key in self.map_cbs:
                i = self.map_cbs[key].findData(src)
                if i >= 0:
                    self.map_cbs[key].setCurrentIndex(i)
        self.ctx.info(f"Применён шаблон «{t['name']}».", timeout=2)

    def save_template(self):
        name = self.tpl_name.text().strip()
        if len(name) < 3:
            self.ctx.err("Введите название шаблона (от 3 символов).")
            return
        if any(t["name"].lower() == name.lower() for t in self.db.templates):
            self.ctx.err("Шаблон с таким названием уже есть.")
            return
        self.db.templates.append(dict(id=max(t["id"] for t in self.db.templates) + 1, name=name, kind="import", format=self.fmt.upper(),
                                      encoding="UTF-8" if self.enc.startswith("utf") else "Windows-1251", delimiter=self.delim if self.fmt == "csv" else "—",
                                      schedule="—", mapping={src: key for key, src in self.mapping.items()}))
        self.import_templates = [t for t in self.db.templates if t["kind"] == "import"]
        self.db.audit_add(self.s.user["login"], "INSERT", "template", self.db.templates[-1]["id"], "—", f"name='{name}'")
        self.ctx.ok(f"Шаблон «{name}» сохранён.")
        self.show_step(1)

    # ---- шаг 3: проверка
    def step2(self):
        lay = self.body.layout()
        seen = set()
        self.checked = []
        for i, raw in enumerate(self.rows, start=1):
            data, errs = validate_row(self.db, raw, self.mapping, seen)
            self.checked.append(dict(n=i, raw=raw, data=data, errs=errs))
        ok = [c for c in self.checked if not c["errs"]]
        bad = [c for c in self.checked if c["errs"]]
        lay.addWidget(row(*[(k, 1) for k in (kpi("Всего строк", len(self.checked), "в файле", icon="list"), kpi("Корректных", len(ok), "будут созданы", icon="check_circle", kind="success"),
                                             kpi("С ошибками", len(bad), "пропускаются или откатывают импорт", icon="error", kind="error" if bad else None))], spacing=12))
        g = lambda c, k: c["raw"].get(self.mapping.get(k, ""), "")
        t = DataTable([Col("n", "№", 60, "r"), Col("title", "Название", 0), Col("date", "Дата", 140), Col("venue", "Площадка", 170),
                       Col("state", "Результат", 130, badge=lambda s: s, sort=lambda v: 0 if v[1] == "error" else 1), Col("msg", "Сообщение", 0)],
                      multi_sort=True)
        t.set_rows([dict(n=c["n"], title=g(c, "title") or "—", date=g(c, "starts_at"), venue=g(c, "venue"),
                         state=("Ошибка", "error") if c["errs"] else ("Готово", "success"), msg="; ".join(c["errs"]) or "ок") for c in self.checked[:60]])
        t.sort_by(4)    # ошибки сверху
        lay.addWidget(card(lbl("Результат проверки", "h3"), t, lbl("Показаны первые 60 строк." if len(self.checked) > 60 else "", "small"), margins=18, spacing=8))
        self.mode_chips = ChipGroup([("valid", "Импортировать только корректные строки"), ("all", "Всё или ничего (откат при любой ошибке)")],
                                    multi=False, selected=[self.mode])
        self.mode_chips.changed.connect(lambda: setattr(self, "mode", (self.mode_chips.selected or ["valid"])[0]))
        rep = btn("Скачать отчёт об ошибках (CSV)", "secondary", icon="download", on=self.save_report, enabled=bool(bad))
        rep.setObjectName("btn_error_report")
        lay.addWidget(card(lbl("Как поступить с ошибками", "h3"), self.mode_chips,
                           lbl("Импорт выполняется в одной транзакции: в режиме «всё или ничего» при любой ошибке не создаётся ни одной записи.", "small", wrap=True),
                           row(rep, STRETCH), margins=18, spacing=10))
        if not ok:
            lay.addWidget(note("Нет ни одной корректной строки. Вернитесь к сопоставлению колонок или исправьте файл.", "error"))

    def next_label(self):
        return "Импортировать" if self.step == 2 else "Далее"

    def can_next(self):
        if self.step == 0:
            return bool(self.rows) and not self.read_error
        if self.step == 1:
            return all(k in getattr(self, "mapping", {}) for k, _, req in TARGETS if req)
        if self.step == 2:
            return any(not c["errs"] for c in self.checked)
        return True

    def leave_step(self, i):
        if i == 2:                              # нажали «Импортировать»
            if not self.ctx.need_online("Импорт"):
                return False
            self.run_import()
        return True

    def save_report(self):
        path = os.path.join(out_dir(self.ctx), f"import_errors_{datetime.now():%Y%m%d_%H%M%S}.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["Строка", "Название", "Ошибки"])
            for c in self.checked:
                if c["errs"]:
                    w.writerow([c["n"], c["raw"].get(self.mapping.get("title", ""), ""), "; ".join(c["errs"])])
        self.report_path = path
        self.ctx.ok(f"Отчёт сохранён: {path}", title="Отчёт об ошибках")

    # ---- шаг 4: результат
    def run_import(self):
        ok = [c for c in self.checked if not c["errs"]]
        bad = [c for c in self.checked if c["errs"]]
        self.result = dict(created=[], skipped=len(bad), rolled_back=False, total=len(self.checked))
        if self.mode == "all" and bad:
            self.result["rolled_back"] = True
            self.db.log("WARNING", f"import: откат транзакции, ошибок: {len(bad)}")
            self.db.audit_add(self.s.user["login"], "IMPORT", "event", 0, "—", f"rollback, errors={len(bad)}")
            return
        u = self.s.user
        for c in ok:
            d = c["data"]
            ev = self.db.new_event_template(u)
            ev.update(title=d["title"], description=d["description"] or "Импортировано из файла. Заполните описание перед публикацией.",
                      category_id=d["category_id"], venue_id=d["venue"]["id"], starts_at=d["starts"], ends_at=d["starts"] + timedelta(hours=2),
                      types=[dict(id=None, name="Стандарт", price=d["price"], total=min(100, d["venue"]["capacity"]))])
            e = self.db.save_event(ev, u)
            self.result["created"].append(e)
        self.db.log("INFO", f"import: создано {len(ok)} черновиков, пропущено {len(bad)}")
        self.db.audit_add(u["login"], "IMPORT", "event", 0, "—", f"created={len(ok)}, skipped={len(bad)}")

    def step3(self):
        lay = self.body.layout()
        r = self.result
        if r["rolled_back"]:
            lay.addWidget(note(f"Найдены ошибки ({r['skipped']}), выбран режим «всё или ничего»: транзакция откатена, ни одна запись не создана.",
                               "error", "Импорт отменён"))
        else:
            n = len(r["created"])
            lay.addWidget(note(f"Создано черновиков: {n}. Пропущено строк с ошибками: {r['skipped']}. Опубликовать мероприятия можно в редакторе.",
                               "success", "Импорт выполнен"))
            lay.addWidget(row(*[(k, 1) for k in (kpi("Создано", n, "черновиков", icon="check_circle", kind="success"), kpi("Пропущено", r["skipped"], "с ошибками", icon="error",
                                                                                                                  kind="error" if r["skipped"] else None),
                                                 kpi("Всего строк", r["total"], "в файле", icon="list"))], spacing=12))
            t = DataTable([Col("title", "Название", 0), Col("starts_at", "Начало", 150, fmt=fmt.dt),
                           Col("status", "Статус", 150, badge=lambda s: status_text("event", s))], multi_sort=False)
            t.set_rows(r["created"])
            lay.addWidget(card(lbl("Созданные мероприятия", "h3"), t, margins=18, spacing=8))
        rep = btn("Сохранить отчёт об ошибках", "secondary", icon="download", on=self.save_report, enabled=r["skipped"] > 0)
        rep.setObjectName("btn_error_report2")
        lay.addWidget(row(rep, STRETCH))

    def finish(self):
        self.go("org_events")


# ================================================================ F29 Мастер экспорта
EXPORT_ENTITIES = [("events", "Мероприятия"), ("sales", "Продажи по мероприятию"), ("orders", "Заказы"), ("audit", "Журнал аудита")]
FORMATS = [("csv", "CSV"), ("json", "JSON")]
EXPORT_ENC = [("utf-8-sig", "UTF-8 (с BOM, для Excel)"), ("utf-8", "UTF-8"), ("cp1251", "Windows-1251")]


@page("export_wizard")
class ExportWizard(Wizard):
    TITLE = "Мастер экспорта"
    SUBTITLE = "Выберите данные, формат и столбцы — приложение сохранит файл в выбранную папку."
    STEPS = ["Данные", "Формат", "Готово"]
    CANCEL_TID, FINISH_TID = "export_wizard.cancel", "export_wizard.finish"

    def cancel_tid(self):
        return "export_wizard.cancel_audit" if self.params.get("entity") == "audit" else self.CANCEL_TID

    def finish_tid(self):
        return "export_wizard.finish_audit" if self.params.get("entity") == "audit" else self.FINISH_TID

    def init_state(self):
        self.entity = self.params.get("entity", "events")
        if self.entity == "audit" and self.s.role != "admin":
            self.entity = "events"
        self.origin_audit = self.entity == "audit"
        self.EXIT_ROUTE = "admin_audit" if self.origin_audit else "org_events"
        self.ids = list(self.params.get("ids", []))
        self.event_id = self.params.get("event_id")
        self.fmt, self.enc, self.delim = "csv", "utf-8-sig", ";"
        self.columns = None
        self.tpl_id = self.params.get("template_id")
        self.result = None
        self.export_templates = [t for t in self.db.templates if t["kind"] == "export"]
        self.fname = ""

    def cancel_text(self):
        return "Файл не будет создан."

    # ---- данные по сущностям
    def dataset(self):
        db, u = self.db, self.s.user
        d1, d2 = getattr(self, "d_from", None), getattr(self, "d_to", None)
        f1, f2 = (date_value(d1) if d1 else None), (date_value(d2) if d2 else None)
        inr = lambda dt: (not f1 or dt.date() >= f1) and (not f2 or dt.date() <= f2)
        if self.entity == "events":
            evs = db.org_events(u)
            if self.ids and getattr(self, "scope", "selected") == "selected":
                evs = [e for e in evs if e["id"] in self.ids]
            evs = [e for e in evs if inr(e["starts_at"])]
            cols = ["id", "Название", "Статус", "Категория", "Площадка", "Город", "Начало", "Окончание", "Возраст", "Цена от", "Билетов всего", "Продано", "Выручка"]
            rows = []
            for e in evs:
                v = db.venue(e["venue_id"])
                rows.append({"id": e["id"], "Название": e["title"], "Статус": status_text("event", e["status"])[0], "Категория": db.category(e["category_id"]),
                             "Площадка": v["name"], "Город": db.city(v["city_id"]), "Начало": fmt.dt(e["starts_at"]), "Окончание": fmt.dt(e["ends_at"]),
                             "Возраст": f"{e['age']}+", "Цена от": db.min_price(e), "Билетов всего": sum(t["total"] for t in e["types"]),
                             "Продано": sum(t["sold"] for t in e["types"]), "Выручка": sum(t["sold"] * t["price"] for t in e["types"])})
            return cols, rows
        if self.entity == "sales":
            cols = ["Мероприятие", "Тип билета", "Цена", "Всего", "Продано", "Осталось", "Выручка"]
            mine = db.org_events(u)
            e = db.event(self.event_id) if self.event_id else (mine[0] if mine else None)
            if e is None:
                return cols, []
            return cols, [{"Мероприятие": e["title"], "Тип билета": t["name"], "Цена": t["price"], "Всего": t["total"], "Продано": t["sold"],
                           "Осталось": t["total"] - t["sold"], "Выручка": t["price"] * t["sold"]} for t in e["types"]]
        if self.entity == "orders":
            mine = {e["id"] for e in db.org_events(u)}
            cols = ["№", "Мероприятие", "Покупатель", "Оформлен", "Билетов", "Сумма", "Статус"]
            return cols, [{"№": o["id"], "Мероприятие": db.event(o["event_id"])["title"], "Покупатель": db.user_name(o["user_id"]), "Оформлен": fmt.dt(o["created_at"]),
                           "Билетов": sum(i["qty"] for i in o["items"]), "Сумма": o["total"], "Статус": status_text("order", o["status"])[0]}
                          for o in db.orders if o["event_id"] in mine and inr(o["created_at"])]
        cols = ["id", "Время", "Пользователь", "Действие", "Сущность", "ID записи", "Было", "Стало"]
        return cols, [{"id": a["id"], "Время": fmt.dt(a["ts"]), "Пользователь": a["user"], "Действие": a["action"], "Сущность": a["entity"],
                       "ID записи": a["entity_id"], "Было": a["before"], "Стало": a["after"]} for a in db.audit if inr(a["ts"])]

    # ---- шаг 1
    def step0(self):
        lay = self.body.layout()
        ents = [("audit", "Журнал аудита")] if self.origin_audit else [(k, t) for k, t in EXPORT_ENTITIES if k != "audit"]
        self.ent_chips = ChipGroup(ents, multi=False, selected=[self.entity])
        self.ent_chips.changed.connect(self.ent_changed)
        self.d_from, self.d_to = date_filter("Дата с"), date_filter("Дата по")
        for w in (self.d_from, self.d_to):
            w.dateChanged.connect(lambda *_: self.refresh_count())
        self.scope = "selected" if self.ids else "all"
        items = [Field("Что выгрузить", self.ent_chips)]
        if self.entity == "events" and self.ids:
            self.scope_chips = ChipGroup([("selected", f"Выбранные в списке ({len(self.ids)})"), ("all", "Все мои мероприятия")], multi=False, selected=[self.scope])
            self.scope_chips.changed.connect(lambda: (setattr(self, "scope", (self.scope_chips.selected or ["all"])[0]), self.refresh_count()))
            items.append(Field("Объём", self.scope_chips))
        if self.entity == "sales":
            evs = self.db.org_events(self.s.user)
            self.ev_cb = combo([(e["id"], e["title"]) for e in evs], self.event_id)
            self.ev_cb.currentIndexChanged.connect(lambda *_: (setattr(self, "event_id", self.ev_cb.currentData()), self.refresh_count()))
            self.event_id = self.ev_cb.currentData()
            items.append(Field("Мероприятие", self.ev_cb))
        if self.entity != "sales":
            items.append(row(Field("Период с", self.d_from), Field("по", self.d_to), STRETCH, spacing=12))
        self.count_lbl = lbl("", "h3")
        items.append(self.count_lbl)
        lay.addWidget(card(lbl("Источник данных", "h3"), *items, margins=18, spacing=12))
        if self.params.get("entity") == "audit":
            lay.addWidget(note("Журнал аудита неизменяем: выгрузка не изменяет записи и сама попадает в журнал.", "info"))
        self.refresh_count()

    def ent_changed(self):
        self.entity = (self.ent_chips.selected or ["events"])[0]
        self.columns = None
        self.show_step(0)

    def refresh_count(self):
        cols, rows = self.dataset()
        self.count_lbl.setText(f"Будет выгружено записей: {len(rows)}")
        self.update_nav()

    def can_next(self):
        if self.step == 0:
            try:
                return len(self.dataset()[1]) > 0
            except Exception:
                return False
        if self.step == 1:
            return bool(self.selected_columns()) and bool(self.fname.strip())
        return True

    # ---- шаг 2
    def selected_columns(self):
        if not hasattr(self, "col_checks"):
            return []
        return [c for c, chk in self.col_checks.items() if chk.isChecked()]

    def step1(self):
        lay = self.body.layout()
        cols, rows = self.dataset()
        self.all_cols, self.all_rows = cols, rows
        self.fmt_chips = ChipGroup(FORMATS, multi=False, selected=[self.fmt])
        self.fmt_chips.changed.connect(self.fmt_changed)
        self.enc_cb = combo(EXPORT_ENC, self.enc)
        self.delim_cb = combo(DELIMS, self.delim)
        self.enc_cb.currentIndexChanged.connect(lambda *_: setattr(self, "enc", self.enc_cb.currentData()))
        self.delim_cb.currentIndexChanged.connect(lambda *_: setattr(self, "delim", self.delim_cb.currentData()))
        pending = lbl("XLSX и PDF появятся в боевой версии (openpyxl / reportlab). В прототипе доступны CSV и JSON.", "small", wrap=True)
        tpl = combo([(0, "— без шаблона —")] + [(t["id"], t["name"]) for t in self.export_templates], self.tpl_id or 0)
        tpl.setObjectName("export_template")
        tpl.currentIndexChanged.connect(lambda *_: self.apply_template(tpl.currentData()))
        manage = btn("Управление шаблонами", "link", on=lambda: self.go("templates"))
        manage.setObjectName("btn_manage_templates")
        self.bind("export_wizard.templates", manage)
        lay.addWidget(card(lbl("Формат файла", "h3"), row(Field("Формат", self.fmt_chips), Field("Кодировка", self.enc_cb), Field("Разделитель (CSV)", self.delim_cb), spacing=12),
                           pending, row(Field("Шаблон экспорта", tpl), STRETCH, manage, spacing=12), margins=18, spacing=10))
        self.col_checks = {}
        chips = []
        for c in cols:
            chk = QCheckBox(c)
            chk.setChecked(self.columns is None or c in self.columns)
            chk.stateChanged.connect(lambda *_: (self.update_nav(), self.refresh_prev()))
            self.col_checks[c] = chk
            chips.append(chk)
        grid = col(*[row(*chips[i:i + 4], STRETCH, spacing=18) for i in range(0, len(chips), 4)], spacing=6)
        lay.addWidget(card(lbl("Столбцы", "h3"), grid, margins=18, spacing=8))
        self.prev_box = col(spacing=0)
        lay.addWidget(self.prev_box)
        default = f"afisha11_{self.entity}_{datetime.now():%Y%m%d_%H%M}"
        self.fname = self.fname or default
        self.path_edit = line_edit("Имя файла", text=self.fname, max_len=80)
        self.path_edit.setObjectName("export_filename")
        self.path_edit.textChanged.connect(lambda *_: (setattr(self, "fname", self.path_edit.text()), self.update_nav()))
        pick = btn("Выбрать папку…", "secondary", on=self.pick_dir)
        self.dir = getattr(self, "dir", out_dir(self.ctx))
        self.dir_lbl = lbl(self.dir, "small", wrap=True)
        lay.addWidget(card(lbl("Куда сохранить", "h3"), row((Field("Имя файла (расширение добавится само)", self.path_edit), 1), pick, spacing=10),
                           self.dir_lbl, margins=18, spacing=8))
        self.refresh_prev()

    def fmt_changed(self):
        self.fmt = (self.fmt_chips.selected or ["csv"])[0]
        self.delim_cb.setEnabled(self.fmt == "csv")

    def pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Папка для файла", self.dir)
        if d:
            self.dir = d
            self.dir_lbl.setText(d)

    def refresh_prev(self):
        clear_layout(self.prev_box.layout())
        sel = self.selected_columns()
        if not sel:
            self.prev_box.layout().addWidget(note("Выберите хотя бы один столбец.", "warning"))
            return
        t = DataTable([Col(c, c, 0) for c in sel[:7]], multi_sort=False)
        t.MIN_STRETCH = 110
        t._apply_widths()
        t.set_rows(self.all_rows[:3])
        self.prev_box.layout().addWidget(card(lbl("Предпросмотр (первые 3 строки)", "h3"), t, margins=18, spacing=8))

    def apply_template(self, tid):
        t = next((x for x in self.export_templates if x["id"] == tid), None)
        if not t:
            return
        self.fmt = t["format"].lower() if t["format"].lower() in ("csv", "json") else "csv"
        self.fmt_chips.set_selected([self.fmt])
        i = self.enc_cb.findData("cp1251" if "1251" in t["encoding"] else "utf-8-sig")
        self.enc_cb.setCurrentIndex(max(0, i))
        if t["delimiter"] in (";", ",", "\t"):
            self.delim_cb.setCurrentIndex(max(0, self.delim_cb.findData(t["delimiter"])))
        self.ctx.info(f"Применён шаблон «{t['name']}».", timeout=2)

    def leave_step(self, i):
        if i == 1:
            self.columns = self.selected_columns()
            self.enc_text = dict(EXPORT_ENC).get(self.enc, self.enc)
            self.run_export()
        return True

    def next_label(self):
        return "Экспортировать" if self.step == 1 else "Далее"

    # ---- шаг 3
    def run_export(self):
        cols, rows = self.all_cols, self.all_rows
        sel = self.columns
        base = self.fname.strip().replace("/", "_").replace("\\", "_")
        path = os.path.join(self.dir, f"{base}.{self.fmt}")
        try:
            os.makedirs(self.dir, exist_ok=True)
            if self.fmt == "json":
                with open(path, "w", encoding="utf-8") as f:
                    json.dump([{c: r[c] for c in sel} for r in rows], f, ensure_ascii=False, indent=2, default=str)
            else:
                with open(path, "w", encoding=self.enc, newline="") as f:
                    w = csv.writer(f, delimiter=self.delim)
                    w.writerow(sel)
                    for r in rows:
                        w.writerow([r[c] for c in sel])
            self.result = dict(path=path, rows=len(rows), size=os.path.getsize(path), error="")
            self.db.log("INFO", f"export: {self.entity} → {os.path.basename(path)}, строк: {len(rows)}")
            self.db.audit_add(self.s.user["login"], "EXPORT", self.entity, 0, "—", f"rows={len(rows)}, format={self.fmt}")
        except OSError as ex:
            self.result = dict(path=path, rows=0, size=0, error=str(ex))

    def step2(self):
        lay = self.body.layout()
        r = self.result
        if r["error"]:
            lay.addWidget(note(f"Не удалось записать файл: {r['error']}. Проверьте права на папку и свободное место.", "error", "Экспорт не выполнен"))
            return
        lay.addWidget(note(f"Файл сохранён: {r['path']}", "success", "Экспорт выполнен"))
        lay.addWidget(row(*[(k, 1) for k in (kpi("Строк", fmt.num(r["rows"]), "в файле", icon="list"), kpi("Размер", f"{r['size'] / 1024:.1f} КБ", "", icon="database"),
                                             kpi("Формат", self.fmt.upper(), self.enc_text if self.fmt == "csv" else "UTF-8", icon="save"))], spacing=12))
        open_btn = btn("Открыть папку", "secondary", icon="open", on=lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(r["path"]))),
                       enabled=not self.ctx.test_mode)
        open_btn.setObjectName("btn_open_folder")
        lay.addWidget(row(open_btn, STRETCH))
        self.ctx.ok(f"Экспорт завершён: {os.path.basename(r['path'])}", title="Файл сохранён")


# ================================================================ F41 Шаблоны импорта и экспорта
@page("templates")
class TemplatesScreen(Screen):
    def build(self):
        new = btn("Создать шаблон", icon="add", on=self.create_new, shortcut_hint="Ctrl+N")
        new.setObjectName("btn_create_template")
        self.bind("templates.create", new)
        self.header("Шаблоны импорта и экспорта", "Шаблон хранит формат, кодировку, сопоставление колонок и расписание автоэкспорта.", new)
        tpls = self.db.templates
        t = DataTable([Col("name", "Название", 0), Col("kind", "Тип", 110, badge=lambda k: ("Импорт", "info") if k == "import" else ("Экспорт", "accent")),
                       Col("format", "Формат", 80), Col("encoding", "Кодировка", 120), Col("delimiter", "Разд.", 60, "c"),
                       Col("schedule", "Расписание", 170), Col("id", "", 200, "c", widget=self.actions_cell, export=False)])
        t.set_rows(tpls)
        t.row_activated.connect(lambda r: self.dlg("template_edit", template_id=r["id"], on_saved=self.on_refresh))
        self.bind("templates.edit", t)
        self.add(t if tpls else empty_state("Шаблонов нет", "Создайте шаблон, чтобы повторять импорт и экспорт в один клик.", "save", new))
        self.stretch()

    def create_new(self):
        self.dlg("template_edit", on_saved=self.on_refresh)
        return True

    def actions_cell(self, r):
        host = QWidget()
        lay = QHBoxLayout(host)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(2)
        use = btn("В мастер", "secondary", on=lambda: self.go("import_wizard" if r["kind"] == "import" else "export_wizard", template_id=r["id"]))
        use.setObjectName(f"use_{r['id']}")
        use.setToolTip("Использовать в мастере " + ("импорта" if r["kind"] == "import" else "экспорта"))
        ed = icon_btn("edit", "Изменить", lambda: self.dlg("template_edit", template_id=r["id"], on_saved=self.on_refresh))
        de = icon_btn("delete", "Удалить", lambda: self.delete(r), color="error")
        ed.setObjectName(f"tpl_edit_{r['id']}")
        de.setObjectName(f"tpl_delete_{r['id']}")
        self.bind("templates.use" if r["kind"] == "import" else "templates.use_export", use)
        self.bind("templates.edit", ed)
        for w in (use, ed, de):
            lay.addWidget(w)
        return host

    def delete(self, t):
        def do():
            self.db.templates.remove(t)
            self.db.audit_add(self.s.user["login"], "DELETE", "template", t["id"], f"name='{t['name']}'", "—")
            self.ctx.ok(f"Шаблон «{t['name']}» удалён.", action=("Отменить", lambda: (self.db.templates.append(t), self.on_refresh())))
            self.on_refresh()
        ask(self, "Удалить шаблон?", f"«{t['name']}» будет удалён. Мастера импорта и экспорта больше не смогут его применить.", ok="Удалить", danger=True, on_yes=do)


SCHEDULES = [("—", "Без расписания"), ("ежедневно в 03:00", "Ежедневно в 03:00"), ("по понедельникам в 07:00", "По понедельникам в 07:00"),
             ("1-го числа в 02:00", "1-го числа месяца в 02:00")]


@dialog("template_edit")
def template_edit_dialog(ctx, params):
    db = ctx.db
    cur = next((t for t in db.templates if t["id"] == params.get("template_id")), None)
    d = Dialog(ctx.shell, "Изменить шаблон" if cur else "Новый шаблон", "Шаблон можно применить в мастере импорта или экспорта.", width=540, name="template_edit")
    name = line_edit("Например: Импорт афиши партнёра", text=cur["name"] if cur else "", max_len=60)
    name.setObjectName("tpl_edit_name")
    taken = {t["name"].lower() for t in db.templates if t is not cur}
    f_name = Field("Название", name, required=True, rule=lambda: "Название — от 3 символов" if len(name.text().strip()) < 3 else
                   ("Шаблон с таким названием уже есть" if name.text().strip().lower() in taken else ""))
    kind = ChipGroup([("import", "Импорт"), ("export", "Экспорт")], multi=False, selected=[cur["kind"] if cur else "import"])
    fmt_cb = combo([("CSV", "CSV"), ("JSON", "JSON")], cur["format"] if cur and cur["format"] in ("CSV", "JSON") else "CSV")
    enc_cb = combo([("UTF-8", "UTF-8"), ("Windows-1251", "Windows-1251")], cur["encoding"] if cur else "UTF-8")
    delim_cb = combo([(";", ";"), (",", ","), ("\t", "Табуляция")], cur["delimiter"] if cur and cur["delimiter"] in (";", ",") else ";")
    sched = combo(SCHEDULES, cur["schedule"] if cur else "—")
    mapping = QTextEdit()
    mapping.setObjectName("tpl_mapping")
    mapping.setFixedHeight(100)
    mapping.setPlaceholderText("Колонка файла = поле\nНапример:\nНазвание = title\nДата = starts_at")
    mapping.setPlainText("\n".join(f"{k} = {v}" for k, v in (cur["mapping"].items() if cur else [])))
    valid = {k for k, _, _ in TARGETS}

    def mapping_rule():
        if kind.selected and kind.selected[0] == "export":
            return ""
        for i, ln in enumerate(mapping.toPlainText().splitlines(), start=1):
            if not ln.strip():
                continue
            if "=" not in ln:
                return f"Строка {i}: нужен формат «Колонка = поле»"
            if ln.split("=", 1)[1].strip() not in valid:
                return f"Строка {i}: неизвестное поле «{ln.split('=', 1)[1].strip()}». Допустимо: " + ", ".join(sorted(valid))
        return ""
    f_map = Field("Сопоставление колонок (для импорта)", mapping, rule=mapping_rule)

    def kind_changed():
        is_imp = (kind.selected or ["import"])[0] == "import"
        f_map.setVisible(is_imp)
        sched.setEnabled(not is_imp)
    kind.changed.connect(kind_changed)
    d.add(f_name, Field("Тип", kind), row(Field("Формат", fmt_cb), Field("Кодировка", enc_cb), Field("Разделитель", delim_cb), spacing=10),
          f_map, Field("Расписание автоэкспорта (для экспорта)", sched))
    kind_changed()

    def save():
        if not (f_name.check() and f_map.check()):
            return
        k = (kind.selected or ["import"])[0]
        mp = {}
        if k == "import":
            for ln in mapping.toPlainText().splitlines():
                if "=" in ln:
                    a, b = ln.split("=", 1)
                    mp[a.strip()] = b.strip()
        rec = dict(name=name.text().strip(), kind=k, format=fmt_cb.currentData(), encoding=enc_cb.currentData(),
                   delimiter=delim_cb.currentData() if fmt_cb.currentData() == "CSV" else "—", schedule=sched.currentData() if k == "export" else "—", mapping=mp)
        if cur:
            cur.update(rec)
            tid = cur["id"]
        else:
            tid = max([t["id"] for t in db.templates] + [0]) + 1
            db.templates.append(dict(id=tid, **rec))
        db.audit_add(ctx.session.user["login"], "UPDATE" if cur else "INSERT", "template", tid, "—", f"name='{rec['name']}'")
        d.accept()
        ctx.ok(f"Шаблон «{rec['name']}» сохранён.")
        if params.get("on_saved"):
            params["on_saved"]()
    ok = btn("Сохранить", on=save)
    ok.setObjectName("btn_dialog_save")
    d.buttons(btn("Отмена", "secondary", on=d.reject), ok)
    d.name_edit, d.save_fn = name, save
    return d
