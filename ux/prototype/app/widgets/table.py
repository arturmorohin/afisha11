# -*- coding: utf-8 -*-
"""
DataTable — таблица прототипа (SRS 3.6):
  • сортировка по одному столбцу щелчком по заголовку, мультисортировка — Shift+щелчок (▲1 ▼2);
  • изменение ширины и порядка столбцов мышью;
  • выделение нескольких строк, экспорт выделенных строк в CSV (контекстное меню / кнопка);
  • ячейки-бейджи статусов и произвольные виджеты (кнопки, переключатели);
  • высота подгоняется под число строк, поэтому таблица лежит внутри прокручиваемой страницы без вложенной прокрутки.
"""
import csv
from dataclasses import dataclass
from typing import Any, Callable, Optional

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QFileDialog, QHBoxLayout, QHeaderView, QMenu,
                               QTableWidget, QTableWidgetItem, QWidget)

from .. import theme
from .basic import badge, lbl


@dataclass
class Col:
    key: Any                                    # имя поля словаря или функция row -> значение
    title: str
    width: int = 0                              # 0 — растягиваемый столбец
    align: str = "l"                            # l | r | c
    fmt: Optional[Callable] = None              # значение -> строка
    badge: Optional[Callable] = None            # значение -> (текст, вид); ячейка-бейдж
    sort: Optional[Callable] = None             # значение -> ключ сортировки
    widget: Optional[Callable] = None           # row -> QWidget (кнопка, переключатель…)
    link: bool = False                          # оформить как ссылку
    export: bool = True                         # попадает в CSV


def _get(row, key):
    return key(row) if callable(key) else row.get(key)


class DataTable(QTableWidget):
    row_activated = Signal(object)              # данные строки (dict)
    selection_rows = Signal(list)

    ROW_H = 44

    def __init__(self, columns, activate="double", multi_sort=True, parent=None, empty_text="Нет данных", min_stretch=None):
        super().__init__(0, len(columns), parent)
        if min_stretch:
            self.MIN_STRETCH = min_stretch          # минимальная ширина растягиваемого столбца (узкие карточки)
        self.cols = columns
        self.rows, self.view = [], []
        self.sort_keys = []                     # [(индекс столбца, по возрастанию)]
        self.activate = activate
        self.empty_text = empty_text
        self.multi_sort = multi_sort
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setShowGrid(False)
        self.setAlternatingRowColors(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setWordWrap(False)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(self.ROW_H)
        h = self.horizontalHeader()
        h.setSectionsClickable(True)
        h.setSectionsMovable(True)
        h.setHighlightSections(False)
        h.setStretchLastSection(False)
        h.setMinimumSectionSize(40)
        h.sectionClicked.connect(self._on_header)
        h.sectionResized.connect(lambda *_: self._enforce_need())
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.itemSelectionChanged.connect(lambda: self.selection_rows.emit(self.selected_rows()))
        if activate == "click":
            self.cellClicked.connect(lambda r, c: self._activate(r))
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.cellDoubleClicked.connect(lambda r, c: self._activate(r))
        self._set_headers()
        self._apply_widths()

    # ---------------------------------------------------------------- данные
    def set_rows(self, rows):
        self.rows = list(rows)
        self._render()

    def _sorted(self):
        view = list(self.rows)
        for idx, asc in reversed(self.sort_keys):
            c = self.cols[idx]
            kf = c.sort or (lambda v: (v is None, v))

            def key(r, c=c, kf=kf):
                v = _get(r, c.key)
                try:
                    return kf(v)
                except TypeError:
                    return str(v)
            try:
                view.sort(key=key, reverse=not asc)
            except TypeError:
                view.sort(key=lambda r: str(_get(r, c.key)), reverse=not asc)
        return view

    def _render(self):
        self.clearContents()
        self.view = self._sorted()
        self.setRowCount(len(self.view))
        for r, data in enumerate(self.view):
            for ci, c in enumerate(self.cols):
                v = _get(data, c.key)
                if c.widget:
                    w = c.widget(data)
                    self.setCellWidget(r, ci, w)
                    self.setItem(r, ci, QTableWidgetItem(""))
                    continue
                if c.badge:
                    t, kind = c.badge(v)
                    host = QWidget()
                    lay = QHBoxLayout(host)
                    lay.setContentsMargins(8, 0, 8, 0)
                    lay.addWidget(badge(t, kind), 0, Qt.AlignLeft | Qt.AlignVCenter)
                    lay.addStretch(1)
                    self.setCellWidget(r, ci, host)
                    self.setItem(r, ci, QTableWidgetItem(""))
                    continue
                text = c.fmt(v) if c.fmt else ("" if v is None else str(v))
                it = QTableWidgetItem(text)
                it.setToolTip(text)
                al = {"l": Qt.AlignLeft, "r": Qt.AlignRight, "c": Qt.AlignCenter}[c.align]
                it.setTextAlignment(al | Qt.AlignVCenter)
                if c.link:
                    it.setForeground(QColor(theme.c("accent")))
                self.setItem(r, ci, it)
        self.fit_height()
        self._set_headers()
        self._measure_widget_cols()

    def _measure_widget_cols(self):
        """Столбцы с кнопками и бейджами не уже своего содержимого: иначе подписи обрезаются («Восстанови…»)."""
        self._need = {}
        for ci, c in enumerate(self.cols):
            if not (c.widget or c.badge):
                continue
            need = 0
            for r in range(self.rowCount()):
                w = self.cellWidget(r, ci)
                if w is not None:
                    need = max(need, w.sizeHint().width())
            if need:
                self._need[ci] = need + self.CELL_INSET
        self._enforce_need()

    def _enforce_need(self):
        if getattr(self, "_in_enforce", False):
            return
        self._in_enforce = True
        try:
            for ci, need in getattr(self, "_need", {}).items():
                if self.columnWidth(ci) < need:
                    self.setColumnWidth(ci, need)
        finally:
            self._in_enforce = False

    def fit_height(self, min_rows=3):
        n = max(len(self.view), min_rows if not self.view else 0)
        hh = self.horizontalHeader().height() or 36
        self.setFixedHeight(hh + max(1, n) * self.ROW_H + 3)

    # ---------------------------------------------------------------- заголовки и сортировка
    def _set_headers(self):
        titles = []
        for i, c in enumerate(self.cols):
            mark = ""
            for n, (idx, asc) in enumerate(self.sort_keys, start=1):
                if idx == i:
                    mark = (" ▲" if asc else " ▼") + (str(n) if len(self.sort_keys) > 1 else "")
            titles.append(c.title + mark)
        self.setHorizontalHeaderLabels(titles)
        for i, c in enumerate(self.cols):
            it = self.horizontalHeaderItem(i)
            if it is not None:
                it.setTextAlignment({"l": Qt.AlignLeft, "r": Qt.AlignRight, "c": Qt.AlignCenter}[c.align] | Qt.AlignVCenter)

    MIN_STRETCH = 190
    CELL_INSET = 24             # QSS «QTableWidget::item { padding: 4px 10px }» сужает виджет ячейки на 20 px, плюс запас

    def _apply_widths(self):
        h = self.horizontalHeader()
        for i, c in enumerate(self.cols):
            h.setSectionResizeMode(i, QHeaderView.Interactive)
            self.setColumnWidth(i, c.width or self.MIN_STRETCH)
        self._fit_columns()

    def _fit_columns(self):
        """Растягиваемые столбцы (width=0) делят свободное место, но не уже MIN_STRETCH — иначе включается прокрутка."""
        stretch = [i for i, c in enumerate(self.cols) if not c.width]
        if not stretch:
            return
        fixed = sum(self.columnWidth(i) for i, c in enumerate(self.cols) if c.width)
        each = max(self.MIN_STRETCH, (self.viewport().width() - fixed) // len(stretch))
        for i in stretch:
            self.setColumnWidth(i, each)
        self._enforce_need()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_columns()

    def _on_header(self, logical):
        shift = bool(QApplication.keyboardModifiers() & Qt.ShiftModifier)
        self.sort_by(logical, add=shift and self.multi_sort)

    def sort_by(self, idx, add=False):
        """Клик: ▲ → ▼ → без сортировки по этому столбцу; Shift добавляет столбец к текущей сортировке."""
        cur = next(((i, a) for i, a in self.sort_keys if i == idx), None)
        if not add:
            self.sort_keys = [(idx, True)] if cur is None else ([(idx, False)] if cur[1] else [])
        else:
            if cur is None:
                self.sort_keys.append((idx, True))
            else:
                pos = self.sort_keys.index(cur)
                self.sort_keys[pos] = (idx, False) if cur[1] else None
                self.sort_keys = [k for k in self.sort_keys if k]
        self._render()

    def sort_description(self):
        return ", ".join(f"{self.cols[i].title} {'↑' if a else '↓'}" for i, a in self.sort_keys) or "без сортировки"

    # ---------------------------------------------------------------- выбор и экспорт
    def selected_rows(self):
        rows = sorted({i.row() for i in self.selectedIndexes()})
        return [self.view[r] for r in rows if r < len(self.view)]

    def _activate(self, r):
        if 0 <= r < len(self.view):
            self.row_activated.emit(self.view[r])

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and self.currentRow() >= 0:
            self._activate(self.currentRow())
        else:
            super().keyPressEvent(e)

    def export_rows(self, rows, path, delimiter=";", encoding="utf-8-sig"):
        cols = [c for c in self.cols if c.export and not c.widget]
        order = [self.horizontalHeader().logicalIndex(v) for v in range(self.columnCount())]
        cols = [self.cols[i] for i in order if self.cols[i] in cols]
        with open(path, "w", newline="", encoding=encoding) as f:
            w = csv.writer(f, delimiter=delimiter)
            w.writerow([c.title for c in cols])
            for r in rows:
                line = []
                for c in cols:
                    v = _get(r, c.key)
                    if c.badge:
                        line.append(c.badge(v)[0])
                    else:
                        line.append(c.fmt(v) if c.fmt else ("" if v is None else v))
                w.writerow(line)
        return len(rows)

    def export_selected_dialog(self, rows=None):
        rows = rows if rows is not None else self.selected_rows()
        if not rows:
            return None
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт выделенных строк", "selected.csv", "CSV (*.csv)")
        if path:
            return self.export_rows(rows, path), path
        return None

    def _menu(self, pos: QPoint):
        m = QMenu(self)
        sel = self.selected_rows()
        a1 = m.addAction(f"Экспортировать выделенное в CSV ({len(sel)})")
        a1.setEnabled(bool(sel))
        a2 = m.addAction("Копировать значение ячейки")
        m.addSeparator()
        a3 = m.addAction("Сбросить сортировку")
        a3.setEnabled(bool(self.sort_keys))
        act = m.exec(self.viewport().mapToGlobal(pos))
        if act is a1:
            self.export_selected_dialog(sel)
        elif act is a2:
            it = self.itemAt(pos)
            if it:
                QApplication.clipboard().setText(it.text())
        elif act is a3:
            self.sort_keys = []
            self._render()
