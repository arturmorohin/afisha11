# -*- coding: utf-8 -*-
"""F24 Мои мероприятия · F25 Редактор мероприятия · F26 Продажи · F27 Корзина · F30 Справочники (+ диалог catalog_edit)"""
from datetime import datetime, timedelta

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtWidgets import (QDateTimeEdit, QDoubleSpinBox, QHBoxLayout, QProgressBar, QSpinBox, QTextEdit, QVBoxLayout,
                               QWidget)

from .. import fmt, mock, theme
from ..registry import dialog, page
from ..screen import Redirect, Screen, clear_layout
from ..widgets.basic import (STRETCH, ChipGroup, Field, StateFlow, Tabs, badge, btn, card, col, empty_state, hsep, icon_btn,
                             kpi, lbl, line_edit, note, row, search_edit, status_badge, status_text)
from ..widgets.charts import BarChart
from ..widgets.dialogs import Dialog, ask, ask3
from ..widgets.table import Col, DataTable
from .common import TwoCol, combo
from .social import cell


def stats(e):
    sold = sum(t["sold"] for t in e["types"])
    cap = sum(t["total"] for t in e["types"])
    revenue = sum(t["sold"] * t["price"] for t in e["types"])
    return sold, cap, revenue


def owns(screen, e):
    """Организатор работает со своими мероприятиями, администратор — со всеми."""
    u = screen.s.user
    return u["role"] == "admin" or e["organizer_id"] == u["organizer_id"]


def progress_cell(sold, cap):
    host = QWidget()
    lay = QVBoxLayout(host)
    lay.setContentsMargins(8, 6, 8, 6)
    lay.setSpacing(3)
    lay.addWidget(lbl(f"{fmt.num(sold)} / {fmt.num(cap)}", "small"))
    bar = QProgressBar()
    bar.setRange(0, max(1, cap))
    bar.setValue(sold)
    bar.setTextVisible(False)
    bar.setFixedHeight(8)
    lay.addWidget(bar)
    return host


def qdt(d):
    return QDateTime(d.year, d.month, d.day, d.hour, d.minute, 0)


def pydt(q):
    return datetime(q.date().year(), q.date().month(), q.date().day(), q.time().hour(), q.time().minute())


# ================================================================ F24 Мои мероприятия
@page("org_events")
class OrgEventsScreen(Screen):
    FILTERS = [("all", "Все"), ("draft", "Черновики"), ("published", "Опубликованные"), ("finished", "Завершённые"),
               ("cancelled", "Отменённые")]

    def build(self):
        db, u = self.db, self.s.user
        trash_n = len(db.org_events(u, deleted=True))
        new = btn("Создать", icon="add", on=self.create_new, shortcut_hint="Ctrl+N")
        new.setObjectName("btn_create_event")
        imp = btn("Импорт", "secondary", icon="upload", on=lambda: self.go("import_wizard"), shortcut_hint="Ctrl+I")
        imp.setObjectName("btn_import")
        exp = btn("Экспорт", "secondary", icon="download", on=self.export, shortcut_hint="Ctrl+E")
        exp.setObjectName("btn_export")
        trash = btn(f"Корзина ({trash_n})", "link", icon="delete", on=lambda: self.go("event_trash"))
        trash.setObjectName("btn_trash")
        for tid, w in (("org_events.create", new), ("org_events.import", imp), ("org_events.export", exp), ("org_events.trash", trash)):
            self.bind(tid, w)
        title = "Мои мероприятия" if self.s.role == "organizer" else "Все мероприятия"
        self.header(title, "Создавайте, публикуйте и отслеживайте продажи. Двойной щелчок по строке открывает редактор.",
                    trash, imp, exp, new)
        self.search = search_edit("Название или площадка (Ctrl+F)")
        self.search.setObjectName("org_search")
        self.search.textChanged.connect(lambda *_: self.render())
        self.chips = ChipGroup(self.FILTERS, multi=False, selected=["all"])
        self.chips.changed.connect(self.render)
        self.add(card(self.search, self.chips, margins=14, spacing=10))
        self.info = lbl("", "muted")
        self.add(self.info)
        self.box = col(spacing=8)
        self.add(self.box)
        self.stretch()
        self.render()

    def create_new(self):
        self.go("event_editor")
        return True

    def filtered(self):
        sel = (self.chips.selected or ["all"])[0]
        q = self.search.text().strip().lower()
        res = []
        for e in self.db.org_events(self.s.user):
            if sel != "all" and e["status"] != sel:
                continue
            v = self.db.venue(e["venue_id"])
            if q and q not in e["title"].lower() and q not in v["name"].lower():
                continue
            res.append(e)
        return sorted(res, key=lambda e: e["starts_at"], reverse=True)

    def render(self):
        clear_layout(self.box.layout())
        self.table = None
        evs = self.filtered()
        total = len(self.db.org_events(self.s.user))
        self.info.setText(f"Показано: {len(evs)} из {total}")
        if not evs:
            act = btn("Создать мероприятие", on=self.create_new)
            self.box.layout().addWidget(empty_state("Мероприятий не найдено", "Измените фильтр или создайте новое мероприятие.", "calendar", act))
            return
        rows = []
        for e in evs:
            sold, cap, rev = stats(e)
            rows.append(dict(id=e["id"], title=e["title"], status=e["status"], starts_at=e["starts_at"],
                             venue=self.db.venue(e["venue_id"])["name"], sold=sold, cap=cap, revenue=rev, e=e))
        self.table = DataTable([
            Col("title", "Название", 0, link=True), Col("status", "Статус", 160, badge=lambda s: status_text("event", s)),
            Col("starts_at", "Начало", 140, fmt=fmt.dt), Col("venue", "Площадка", 120),
            Col("sold", "Продано", 125, widget=lambda r: progress_cell(r["sold"], r["cap"]), sort=lambda v: v, export=False),
            Col("revenue", "Выручка", 115, "r", fmt=fmt.money), Col("id", "", 120, "c", widget=self.actions_cell, export=False)])
        self.table.set_rows(rows)
        self.table.row_activated.connect(lambda r: self.go("event_editor", event_id=r["id"]))
        self.bind("org_events.edit", self.table)
        exp = btn("Экспорт выделенных строк", "secondary", icon="download", on=lambda: self.table.export_selected_dialog())
        self.box.layout().addWidget(row((lbl("Shift+щелчок по заголовку — сортировка по нескольким столбцам; Ctrl/Shift+щелчок по строкам — выделение.",
                                             "small", wrap=True), 1), exp))
        self.box.layout().addWidget(self.table)

    def actions_cell(self, r):
        e = r["e"]
        host = QWidget()
        lay = QHBoxLayout(host)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(2)
        ed = icon_btn("edit", "Изменить", lambda e=e: self.go("event_editor", event_id=e["id"]))
        sa = icon_btn("chart", "Продажи", lambda e=e: self.go("event_sales", event_id=e["id"]))
        de = icon_btn("delete", "Удалить", lambda e=e: self.delete(e), color="error")
        ed.setObjectName(f"edit_{e['id']}")
        sa.setObjectName(f"sales_{e['id']}")
        de.setObjectName(f"delete_{e['id']}")
        self.bind("org_events.edit", ed)
        self.bind("org_events.sales", sa)
        self.bind("org_events.delete", de)
        for b in (ed, sa, de):
            lay.addWidget(b)
        return host

    def export(self):
        sel = self.table.selected_rows() if getattr(self, "table", None) is not None else []
        ids = [r["id"] for r in sel] or [e["id"] for e in self.filtered()]
        self.go("export_wizard", entity="events", ids=ids)

    def delete(self, e):
        busy = [o for o in self.db.orders if o["event_id"] == e["id"] and o["status"] in ("new", "paid")]
        if busy:
            self.ctx.err(f"Есть активные заказы: {len(busy)}. Сначала отмените мероприятие — заказы вернутся покупателям.",
                         title="Удаление невозможно")
            return

        def do():
            self.db.soft_delete(e["id"], self.s.user)
            if not self.ctx.queued("event", "DELETE", f"id={e['id']}"):
                self.ctx.ok(f"«{e['title']}» перемещено в корзину.",
                            action=("Отменить", lambda: (self.db.restore(e["id"], self.s.user), self.on_refresh())))
            self.on_refresh()
        ask(self, "Удалить мероприятие?", f"«{e['title']}» переместится в корзину. Восстановить можно в течение 30 дней.",
            ok="Удалить", danger=True, on_yes=do)


# ================================================================ F25 Редактор мероприятия
class TicketTypesEditor(QWidget):
    """Редактируемый список типов билетов: название, цена, всего; проданные билеты уменьшить нельзя."""

    def __init__(self, types, readonly=False, on_change=None):
        super().__init__()
        self.readonly, self.on_change = readonly, on_change
        self.rows = []
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(8)
        heads = [lbl("Цена, ₽", "small"), lbl("Всего", "small"), lbl("Продано", "small")]
        for h_, w_ in zip(heads, (110, 100, 60)):
            h_.setFixedWidth(w_)
        spacer = QWidget()
        spacer.setFixedWidth(34)
        head = row((lbl("Тип билета", "small"), 1), *heads, spacer, spacing=8)
        self.head = head
        self.lay.addWidget(head)
        self.holder = QVBoxLayout()
        self.holder.setSpacing(8)
        self.lay.addLayout(self.holder)
        self.err = lbl("", "error", wrap=True)
        self.err.setVisible(False)
        self.lay.addWidget(self.err)
        self.add_btn = btn("Добавить тип билета", "secondary", icon="add", on=lambda: self.add_row(None, user=True), enabled=not readonly)
        self.add_btn.setObjectName("btn_add_type")
        self.lay.addWidget(row(self.add_btn, STRETCH))
        for t in types:
            self.add_row(t)

    def add_row(self, t, user=False):
        if len(self.rows) >= 8:
            return
        name = line_edit("Например: Партер", text=t["name"] if t else "", max_len=40)
        price = QSpinBox()
        price.setRange(0, 1_000_000)
        price.setSingleStep(100)
        price.setValue(t["price"] if t else 1000)
        price.setFixedWidth(110)
        sold = t["sold"] if t else 0
        total = QSpinBox()
        total.setRange(max(1, sold), 200_000)
        total.setValue(t["total"] if t else 100)
        total.setFixedWidth(100)
        sold_lbl = lbl(str(sold), "h3")
        sold_lbl.setFixedWidth(60)
        rm = icon_btn("delete", "Удалить тип" if not sold else "Нельзя удалить: есть проданные билеты", color="error")
        rm.setEnabled(not sold and not self.readonly)
        w = row((name, 1), price, total, sold_lbl, rm, spacing=8)
        entry = dict(w=w, name=name, price=price, total=total, sold=sold, id=t["id"] if t else None)
        rm.clicked.connect(lambda _=False, en=entry: self.remove_row(en))
        for sig in (name.textChanged, price.valueChanged, total.valueChanged):
            sig.connect(lambda *_: self.changed())
        for x in (name, price, total):
            x.setEnabled(not self.readonly)
        self.rows.append(entry)
        self.holder.addWidget(w)
        if user:
            self.changed()

    def remove_row(self, en):
        self.rows.remove(en)
        self.holder.removeWidget(en["w"])
        en["w"].deleteLater()
        self.changed()

    def changed(self):
        if self.on_change:
            self.on_change()

    def values(self):
        return [dict(id=r["id"], name=r["name"].text().strip(), price=r["price"].value(), total=r["total"].value(), sold=r["sold"]) for r in self.rows]

    def total_capacity(self):
        return sum(r["total"].value() for r in self.rows)

    def validate(self):
        err = ""
        names = set()
        for r in self.rows:
            bad = False
            n = r["name"].text().strip()
            if not n:
                err, bad = err or "У каждого типа билета должно быть название", True
            elif n.lower() in names:
                err, bad = err or f"Название «{n}» повторяется", True
            names.add(n.lower())
            r["name"].setProperty("invalid", bad)
            r["name"].style().unpolish(r["name"])
            r["name"].style().polish(r["name"])
        if not self.rows:
            err = "Добавьте хотя бы один тип билета"
        self.err.setText(err)
        self.err.setVisible(bool(err))
        return err


@page("event_editor")
class EventEditorScreen(Screen):
    def build(self):
        db, u = self.db, self.s.user
        eid = self.params.get("event_id")
        if eid:
            e = db.event(eid)
            if e is None or e["deleted_at"]:
                raise Redirect("error_404")
            if not owns(self, e):
                raise Redirect("error_403", requested="event_editor")
        else:
            e = db.new_event_template(u)
        self.e, self.is_new = e, not eid
        self.readonly = e["status"] in ("finished", "cancelled")
        self.external = e["source"] == "KudaGo"
        self.dirty = False
        self.loading = True

        title_txt = "Новое мероприятие" if self.is_new else e["title"]
        self.status_lbl = status_badge("event", e["status"])
        self.dirty_lbl = lbl("● Есть несохранённые изменения", "small")
        self.dirty_lbl.setStyleSheet(f"color: {theme.c('warning')};")
        self.dirty_lbl.setVisible(False)
        self.header(title_txt, "Заполните основные данные, билеты и сохраните. Публикация открывает продажу покупателям.", self.dirty_lbl, self.status_lbl)

        # --- поля
        self.e_title = line_edit("Например: Джазовый вечер", text=e["title"], max_len=120)
        self.e_title.setObjectName("ed_title")
        self.e_desc = QTextEdit()
        self.e_desc.setObjectName("ed_desc")
        self.e_desc.setAcceptRichText(False)
        self.e_desc.setFixedHeight(110)
        self.e_desc.setPlainText(e["description"])
        self.c_cat = combo(mock.CATEGORIES, e["category_id"])
        self.c_venue = combo([(v["id"], f"{v['name']} · {db.city(v['city_id'])}") for v in db.venues.values()], e["venue_id"])
        self.c_venue.setObjectName("ed_venue")
        self.c_age = combo([(a, f"{a}+") for a in (0, 6, 12, 16, 18)], e["age"])
        self.dt_start, self.dt_end = QDateTimeEdit(qdt(e["starts_at"])), QDateTimeEdit(qdt(e["ends_at"]))
        for dt, name in ((self.dt_start, "ed_start"), (self.dt_end, "ed_end")):
            dt.setCalendarPopup(True)
            dt.setDisplayFormat("dd.MM.yyyy HH:mm")
            dt.setObjectName(name)
        self.interests = ChipGroup([(i, n) for i, n, _ in mock.INTERESTS], multi=True, selected=e["interests"])
        self.types = TicketTypesEditor(e["types"], readonly=self.readonly, on_change=self.on_types)

        self.f_title = Field("Название", self.e_title, required=True, rule=lambda: "" if 5 <= len(self.e_title.text().strip()) <= 120
                             else "Название — от 5 до 120 символов")
        self.f_desc = Field("Описание", self.e_desc, required=True, hint="Не короче 20 символов",
                            rule=lambda: "" if len(self.e_desc.toPlainText().strip()) >= 20 else "Опишите мероприятие подробнее (от 20 символов)")
        self.f_start = Field("Начало", self.dt_start, required=True, rule=self.rule_start)
        self.f_end = Field("Окончание", self.dt_end, required=True, rule=self.rule_end)
        self.f_venue = Field("Площадка", self.c_venue, required=True, rule=self.rule_capacity)

        main = card(lbl("Основное", "h3"), self.f_title, self.f_desc, row(Field("Категория", self.c_cat), self.f_venue, spacing=12),
                    row(self.f_start, self.f_end, Field("Возраст", self.c_age), spacing=12),
                    Field("Интересы (для рекомендаций)", self.interests), margins=18, spacing=12)
        tickets = card(row(lbl("Билеты", "h3"), STRETCH, lbl("Сумма билетов не должна превышать вместимость площадки", "small")), self.types,
                       margins=18, spacing=10)
        left_items = []
        if self.external:
            left_items.append(note("Мероприятие импортировано из KudaGo. Правки будут перезаписаны при следующей синхронизации с источником.",
                                   "warning", "Внешний источник"))
        if self.readonly:
            left_items.append(note("Завершённые и отменённые мероприятия не редактируются.", "info", "Только просмотр"))
        elif e["status"] == "published":
            left_items.append(note("Опубликованное мероприятие: изменения сразу видны покупателям. Проданные билеты уменьшить нельзя.", "info"))
        left = col(*left_items, main, tickets, spacing=14)

        # --- действия
        save = btn("Сохранить", icon="save", on=self.save, shortcut_hint="Ctrl+S", enabled=not self.readonly)
        save.setObjectName("btn_editor_save")
        self.bind("event_editor.save", save)
        pub = btn("Опубликовать", "accent", icon="check", on=self.publish)
        pub.setObjectName("btn_editor_publish")
        self.bind("event_editor.publish", pub)
        cancel_ev = btn("Отменить мероприятие", "danger", icon="cancel", on=self.cancel_event)
        cancel_ev.setObjectName("btn_editor_cancel_event")
        self.bind("event_editor.cancel_event", cancel_ev)
        sales = btn("Продажи", "secondary", icon="chart", on=lambda: self.go("event_sales", event_id=e["id"]), enabled=not self.is_new)
        sales.setObjectName("btn_editor_sales")
        self.bind("event_editor.sales", sales)
        close = btn("Закрыть", "secondary", on=lambda: self.go("org_events"))
        close.setObjectName("btn_editor_close")
        self.bind("event_editor.close", close)
        pub.setVisible(e["status"] == "draft")
        cancel_ev.setVisible(e["status"] == "published")
        flow = StateFlow(*self.flow(e), vertical=True)
        sold, cap, rev = stats(e)
        info = [lbl(f"Организатор: {db.organizer(e['organizer_id'])}", "small")]
        if not self.is_new:
            info.append(lbl(f"Изменено: {fmt.dt(e['updated_at'])}", "small"))
            info.append(lbl(f"Продано: {fmt.num(sold)} из {fmt.num(cap)} · {fmt.money(rev)}", "small"))
        if e["source"] == "KudaGo":
            info.append(lbl(f"Источник: KudaGo · данные от {fmt.dt(e['source_updated'])}", "small", wrap=True))
        side = card(lbl("Статус", "h3"), flow, hsep(), pub, save, sales, cancel_ev, close, hsep(), *info, margins=18, spacing=10)
        self.outer.addWidget(TwoCol(left, side, right_w=330))
        self.stretch()

        # --- отслеживание изменений: подключаем после заполнения
        for w in (self.e_title,):
            w.textChanged.connect(self.mark_dirty)
        self.e_desc.textChanged.connect(self.mark_dirty)
        for c in (self.c_cat, self.c_age):
            c.currentIndexChanged.connect(self.mark_dirty)
        self.c_venue.currentIndexChanged.connect(self.on_venue)
        self.dt_start.dateTimeChanged.connect(self.on_dates)
        self.dt_end.dateTimeChanged.connect(self.on_dates)
        self.interests.changed.connect(self.mark_dirty)
        if self.readonly:
            for w in (self.e_title, self.e_desc, self.c_cat, self.c_venue, self.c_age, self.dt_start, self.dt_end, self.interests):
                w.setEnabled(False)
        self.loading = False

    @staticmethod
    def flow(e):
        s = e["status"]
        if s == "draft":
            return [("draft", "Черновик", "neutral")], [("published", "Опубликовано")]
        if s == "published":
            return [("draft", "Черновик", "neutral"), ("published", "Опубликовано", "success")], [("finished", "Завершено"), ("cancelled", "Отменено")]
        if s == "finished":
            return [("draft", "Черновик", "neutral"), ("published", "Опубликовано", "success"), ("finished", "Завершено", "info")], []
        return [("draft", "Черновик", "neutral"), ("published", "Опубликовано", "success"), ("cancelled", "Отменено", "error")], []

    # ---- правила проверки (двусторонние: даты влияют друг на друга, площадка — на билеты)
    def rule_start(self):
        s = pydt(self.dt_start.dateTime())
        if self.e["status"] in ("draft",) and s <= mock.NOW:
            return "Начало должно быть в будущем"
        return ""

    def rule_end(self):
        s, en = pydt(self.dt_start.dateTime()), pydt(self.dt_end.dateTime())
        if en <= s:
            return "Окончание должно быть позже начала"
        if en - s > timedelta(days=14):
            return "Мероприятие не может длиться дольше 14 дней"
        return ""

    def rule_capacity(self):
        v = self.db.venue(self.c_venue.currentData())
        n = self.types.total_capacity()
        if n > v["capacity"]:
            return f"Билетов в продаже ({fmt.num(n)}) больше вместимости площадки ({fmt.num(v['capacity'])})"
        return ""

    def on_dates(self, *_):
        if self.loading:
            return
        self.f_start.check()
        self.f_end.check()
        self.mark_dirty()

    def on_venue(self, *_):
        if self.loading:
            return
        self.f_venue.check()
        self.mark_dirty()

    def on_types(self):
        if self.loading:
            return
        self.f_venue.check()
        self.types.validate()
        self.mark_dirty()

    def mark_dirty(self, *_):
        if self.loading:
            return
        self.dirty = True
        self.dirty_lbl.setVisible(True)

    # ---- проверка и сохранение
    def validate_all(self, for_publish=False):
        ok = all([self.f_title.check(), self.f_desc.check(), self.f_start.check(), self.f_end.check(), self.f_venue.check()])
        err = self.types.validate()
        if for_publish and pydt(self.dt_start.dateTime()) <= mock.NOW:
            self.f_start.set_error("Нельзя опубликовать: начало уже прошло")
            ok = False
        return ok and not err

    def collect(self):
        e = self.e
        data = dict(title=self.e_title.text().strip(), description=self.e_desc.toPlainText().strip(), category_id=self.c_cat.currentData(),
                    venue_id=self.c_venue.currentData(), starts_at=pydt(self.dt_start.dateTime()), ends_at=pydt(self.dt_end.dateTime()),
                    age=self.c_age.currentData(), interests=self.interests.selected, types=self.types.values())
        if self.is_new:
            data.update({k: v for k, v in e.items() if k not in data and k != "id"})
            data["id"] = None
        else:
            data["id"] = e["id"]
        return data

    def persist(self):
        """Сохраняет форму. Возвращает мероприятие или None, если есть ошибки."""
        if not self.validate_all():
            self.ctx.err("Исправьте отмеченные поля — данные не сохранены.", title="Форма заполнена с ошибками")
            return None
        saved = self.db.save_event(self.collect(), self.s.user)
        self.dirty = False
        self.dirty_lbl.setVisible(False)
        self.ctx.queued("event", "INSERT" if self.is_new else "UPDATE", f"title: «{saved['title']}»")
        return saved

    def save(self):
        if self.readonly:
            return True
        was_new = self.is_new
        saved = self.persist()
        if saved is None:
            return True
        if not self.s.offline:
            self.ctx.ok("Мероприятие создано как черновик." if was_new else "Изменения сохранены.", title=saved["title"])
        if was_new:
            self.r.rewrite_current("event_editor", event_id=saved["id"])
        else:
            self.on_refresh()
        return True

    def publish(self):
        if not self.validate_all(for_publish=True):
            self.ctx.err("Нельзя опубликовать: исправьте отмеченные поля.", title="Публикация отменена")
            return
        if not self.ctx.need_online("Публикация"):
            return
        saved = self.persist()
        if saved is None:
            return
        n = self.db.publish_event(saved["id"], self.s.user)
        self.ctx.ok(f"Мероприятие опубликовано. Уведомлений подписчикам: {n}.", title=saved["title"])
        self.s.touch()
        self.go("org_events")

    def cancel_event(self):
        e = self.e
        paid = [o for o in self.db.orders if o["event_id"] == e["id"] and o["status"] == "paid"]
        total = sum(o["total"] for o in paid)

        def do():
            if not self.ctx.need_online("Отмена мероприятия"):
                return
            n = self.db.cancel_event(e["id"], self.s.user)
            self.dirty = False
            self.ctx.warn(f"Мероприятие отменено. Заказов возвращено: {n}.", title=e["title"])
            self.s.touch()
            self.go("org_events")
        ask(self, "Отменить мероприятие?", f"Покупатели получат уведомление. Оплаченные заказы ({len(paid)}) на сумму {fmt.money(total)} "
            "будут возвращены автоматически. Действие необратимо.", ok="Отменить мероприятие", cancel="Не отменять", danger=True, on_yes=do)

    def guard_leave(self, proceed):
        if not self.dirty or self.readonly:
            return False

        def discard():
            self.dirty = False
            proceed()

        def save_then_go():
            if self.persist() is not None:
                proceed()
        ask3(self, "Сохранить изменения?", "В форме есть несохранённые изменения. Сохранить их перед выходом?",
             on_save=save_then_go, on_discard=discard)
        return True


# ================================================================ F26 Продажи
@page("event_sales")
class EventSalesScreen(Screen):
    def build(self):
        db = self.db
        e = db.event(self.params.get("event_id", 0)) if self.params.get("event_id") else None
        if e is None or e["deleted_at"]:
            raise Redirect("error_404")
        if not owns(self, e):
            raise Redirect("error_403", requested="event_sales")
        sold, cap, rev = stats(e)
        exp = btn("Экспорт отчёта", "secondary", icon="download", on=lambda: self.go("export_wizard", entity="sales", event_id=e["id"]))
        exp.setObjectName("btn_sales_export")
        back = btn("К мероприятию", "secondary", icon="edit", on=lambda: self.go("event_editor", event_id=e["id"]))
        back.setObjectName("btn_sales_event")
        self.bind("event_sales.export", exp)
        self.bind("event_sales.event", back)
        self.header(f"Продажи: {e['title']}", f"{fmt.long(e['starts_at'])} · {db.venue(e['venue_id'])['name']}", exp, back)
        avg = rev / sold if sold else 0
        fill = round(100 * sold / cap) if cap else 0
        kp = [kpi("Продано билетов", fmt.num(sold), f"из {fmt.num(cap)}", icon="ticket"), kpi("Выручка", fmt.money(rev), "без возвратов", icon="receipt"),
              kpi("Средний чек", fmt.money(avg), "за билет", icon="chart"), kpi("Заполняемость", f"{fill}%", "всех типов билетов", icon="group")]
        self.add(row(*[(k, 1) for k in kp], spacing=12))
        days = db.sales_by_day(e["id"], 14)
        self.add(card(lbl("Продажи по дням (последние 14 дней)", "h3"),
                      BarChart([(d.strftime("%d.%m"), v) for d, v in days], height=210), margins=18, spacing=8))
        t = DataTable([Col("name", "Тип билета", 0), Col("price", "Цена", 100, "r", fmt=fmt.money), Col("total", "Всего", 90, "r"),
                       Col("sold", "Продано", 150, widget=lambda r: progress_cell(r["sold"], r["total"]), sort=lambda v: v, export=False),
                       Col("left", "Осталось", 90, "r"), Col("rev", "Выручка", 120, "r", fmt=fmt.money)], multi_sort=True)
        t.set_rows([dict(name=x["name"], price=x["price"], total=x["total"], sold=x["sold"], left=x["total"] - x["sold"],
                         rev=x["price"] * x["sold"]) for x in e["types"]])
        self.add(card(lbl("По типам билетов", "h3"), t, margins=18, spacing=8))
        orders = [o for o in db.orders if o["event_id"] == e["id"]]
        orders.sort(key=lambda o: o["created_at"], reverse=True)
        if orders:
            ot = DataTable([Col("id", "№", 80, fmt=lambda v: f"№{v}"), Col("buyer", "Покупатель", 0),
                            Col("created_at", "Дата", 140, fmt=fmt.dt), Col("qty", "Билетов", 90, "r"),
                            Col("total", "Сумма", 110, "r", fmt=fmt.money),
                            Col("status", "Статус", 150, badge=lambda s: status_text("order", s))])
            ot.set_rows([dict(id=o["id"], buyer=db.user_name(o["user_id"]), created_at=o["created_at"], qty=sum(i["qty"] for i in o["items"]),
                              total=o["total"], status=o["status"]) for o in orders])
            self.add(card(lbl("Заказы по мероприятию", "h3"), ot, margins=18, spacing=8))
        else:
            self.add(card(lbl("Заказы по мероприятию", "h3"), lbl("Заказов пока нет.", "muted"), margins=18))
        self.stretch()


# ================================================================ F27 Корзина мероприятий
@page("event_trash")
class EventTrashScreen(Screen):
    RETENTION_DAYS = 30

    def build(self):
        db, u = self.db, self.s.user
        evs = db.org_events(u, deleted=True)
        self.header("Корзина мероприятий", f"Удалённые мероприятия хранятся {self.RETENTION_DAYS} дней, затем очищаются автоматически. "
                    "Окончательное удаление доступно только администратору.")
        if not evs:
            self.add(empty_state("Корзина пуста", "Удалённые мероприятия появятся здесь.", "delete"))
            self.stretch()
            return
        rows = []
        for e in evs:
            left = self.RETENTION_DAYS - (mock.NOW - e["deleted_at"]).days
            rows.append(dict(id=e["id"], title=e["title"], deleted_at=e["deleted_at"], left=max(0, left), e=e,
                             organizer=db.organizer(e["organizer_id"])))
        self.table = DataTable([Col("title", "Название", 0), Col("organizer", "Организатор", 160), Col("deleted_at", "Удалено", 140, fmt=fmt.dt),
                                Col("left", "До очистки", 120, badge=lambda d: (f"{d} дн.", "warning" if d < 7 else "neutral")),
                                Col("id", "", 250, widget=self.actions_cell, export=False)], multi_sort=False)
        self.table.set_rows(rows)
        self.add(self.table)
        self.stretch()

    def actions_cell(self, r):
        host = QWidget()
        lay = QHBoxLayout(host)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(6)
        res = btn("Восстановить", "secondary", icon="undo", icon_size=14, on=lambda: self.restore(r["e"]))
        res.setObjectName(f"restore_{r['id']}")
        self.bind("event_trash.restore", res)
        lay.addWidget(res)
        purge = btn("Удалить навсегда", "danger", on=lambda: self.purge(r["e"]), enabled=self.s.role == "admin")
        purge.setObjectName(f"purge_{r['id']}")
        if self.s.role != "admin":
            purge.setToolTip("Окончательное удаление доступно только администратору")
        self.bind("event_trash.purge", purge)
        lay.addWidget(purge)
        return host

    def restore(self, e):
        self.db.restore(e["id"], self.s.user)
        if not self.ctx.queued("event", "RESTORE", f"id={e['id']}"):
            self.ctx.ok(f"«{e['title']}» восстановлено в списке мероприятий.")
        self.go("org_events")

    def purge(self, e):
        def do():
            self.db.purge(e["id"], self.s.user)
            self.ctx.warn(f"«{e['title']}» удалено навсегда.", title="Без возможности восстановления")
            self.on_refresh()
        ask(self, "Удалить навсегда?", f"«{e['title']}» будет удалено безвозвратно вместе с типами билетов. Отменить это нельзя.",
            ok="Удалить навсегда", danger=True, on_yes=do)


# ================================================================ F30 Справочники
CATALOGS = [("categories", "Категории", "admin"), ("interests", "Интересы", "org"), ("venues", "Площадки", "org"), ("cities", "Города", "admin")]


def catalog_rows(db, kind):
    if kind == "categories":
        return [dict(id=i, name=n, extra="", e=(i, n)) for i, n in mock.CATEGORIES]
    if kind == "interests":
        return [dict(id=i, name=n, extra=db.category(c), e=(i, n, c)) for i, n, c in mock.INTERESTS]
    if kind == "venues":
        return [dict(id=v["id"], name=v["name"], extra=f"{db.city(v['city_id'])}, {v['address']} · {fmt.num(v['capacity'])} мест", e=v)
                for v in db.venues.values()]
    return [dict(id=i, name=n, extra="", e=(i, n)) for i, n in mock.CITIES]


def catalog_usage(db, kind, rid):
    """Сколько записей ссылается на строку справочника (ON DELETE RESTRICT)."""
    if kind == "categories":
        return {"мероприятий": sum(1 for e in db.events if e["category_id"] == rid), "интересов": sum(1 for i in mock.INTERESTS if i[2] == rid)}
    if kind == "interests":
        return {"мероприятий": sum(1 for e in db.events if rid in e["interests"]), "пользователей": sum(1 for u in db.users if rid in u["interests"]),
                "подписок": sum(1 for s in db.subscriptions if s["kind"] == "interest" and s["target_id"] == rid)}
    if kind == "venues":
        return {"мероприятий": sum(1 for e in db.events if e["venue_id"] == rid), "подписок": sum(1 for s in db.subscriptions if s["kind"] == "venue" and s["target_id"] == rid)}
    return {"площадок": sum(1 for v in db.venues.values() if v["city_id"] == rid), "пользователей": sum(1 for u in db.users if u["city_id"] == rid)}


@page("catalogs")
class CatalogsScreen(Screen):
    def build(self):
        self.header("Справочники", "Категории, интересы, площадки и города используются во всех формах. Строки, на которые есть ссылки, удалить нельзя.")
        self.tabs = Tabs()
        self.tables = {}
        for kind, title, perm in CATALOGS:
            self.tabs.add(kind, title, self.tab(kind, perm))
        self.add(self.tabs)
        self.bind("catalogs.crud", self.tabs)
        self.stretch()
        k = self.params.get("tab")
        if k in self.tabs.keys:
            self.tabs.select(k)
        self.tabs.stack.currentChanged.connect(lambda *_: self.fit_stack())
        self.fit_stack()

    def fit_stack(self):
        from PySide6.QtWidgets import QSizePolicy
        for i in range(self.tabs.stack.count()):
            self.tabs.stack.widget(i).setSizePolicy(QSizePolicy.Preferred,
                                                    QSizePolicy.Preferred if i == self.tabs.stack.currentIndex() else QSizePolicy.Ignored)
        self.tabs.stack.updateGeometry()

    def can_edit(self, perm):
        return self.s.role == "admin" or perm == "org"

    def tab(self, kind, perm):
        editable = self.can_edit(perm)
        add = btn("Добавить", icon="add", on=lambda: self.dlg("catalog_edit", kind=kind, on_saved=self.after_change), enabled=editable,
                  shortcut_hint="Ctrl+N")
        add.setObjectName(f"btn_add_{kind}")
        if not editable:
            add.setToolTip("Справочник редактирует только администратор")
        items = [row(lbl(dict((k, t) for k, t, _ in CATALOGS)[kind], "h3"), STRETCH, add)]
        if not editable:
            items.append(note("Этот справочник редактирует администратор. Вы можете просматривать значения.", "info"))
        cols = [Col("id", "ID", 70, "r"), Col("name", "Название", 0)]
        if kind != "categories" and kind != "cities":
            cols.append(Col("extra", "Категория" if kind == "interests" else "Город, адрес, вместимость", 0))
        cols.append(Col("id", "", 110, "c", widget=lambda r, k=kind, ed=editable: self.actions_cell(k, r, ed), export=False))
        t = DataTable(cols, multi_sort=True)
        t.set_rows(catalog_rows(self.db, kind))
        self.tables[kind] = t
        items.append(t)
        return col(*items, STRETCH, spacing=10)

    def actions_cell(self, kind, r, editable):
        host = QWidget()
        lay = QHBoxLayout(host)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(2)
        ed = icon_btn("edit", "Изменить", lambda: self.dlg("catalog_edit", kind=kind, rid=r["id"], on_saved=self.after_change))
        de = icon_btn("delete", "Удалить", lambda: self.delete(kind, r), color="error")
        ed.setEnabled(editable)
        de.setEnabled(editable)
        ed.setObjectName(f"cat_edit_{kind}_{r['id']}")
        de.setObjectName(f"cat_delete_{kind}_{r['id']}")
        lay.addWidget(ed)
        lay.addWidget(de)
        return host

    def create_new(self):
        kind = self.tabs.current
        perm = next(p for k, _, p in CATALOGS if k == kind)
        if not self.can_edit(perm):
            self.ctx.err("Этот справочник редактирует только администратор.", title="Нет доступа")
            return True
        self.dlg("catalog_edit", kind=kind, on_saved=self.after_change)
        return True

    def after_change(self):
        self.params["tab"] = self.tabs.current
        self.rebuild()

    def delete(self, kind, r):
        usage = {k: v for k, v in catalog_usage(self.db, kind, r["id"]).items() if v}
        if usage:
            self.ctx.err(f"Нельзя удалить «{r['name']}»: на запись ссылаются — " + ", ".join(f"{v} {k}" for k, v in usage.items())
                         + ". Сначала измените или удалите связанные записи.", title="Удаление запрещено (ON DELETE RESTRICT)")
            return

        def do():
            if kind == "categories":
                mock.CATEGORIES[:] = [x for x in mock.CATEGORIES if x[0] != r["id"]]
            elif kind == "interests":
                mock.INTERESTS[:] = [x for x in mock.INTERESTS if x[0] != r["id"]]
            elif kind == "cities":
                mock.CITIES[:] = [x for x in mock.CITIES if x[0] != r["id"]]
            else:
                self.db.venues.pop(r["id"], None)
            self.db.audit_add(self.s.user["login"], "DELETE", kind, r["id"], f"name='{r['name']}'", "—")
            self.ctx.ok(f"«{r['name']}» удалено из справочника.")
            self.after_change()
        ask(self, "Удалить из справочника?", f"«{r['name']}» будет удалено. Ссылок на эту запись нет.", ok="Удалить", danger=True, on_yes=do)


@dialog("catalog_edit")
def catalog_edit_dialog(ctx, params):
    db, kind = ctx.db, params["kind"]
    rid = params.get("rid")
    names = {"categories": "категории", "interests": "интереса", "venues": "площадки", "cities": "города"}
    cur = next((r for r in catalog_rows(db, kind) if r["id"] == rid), None) if rid else None
    d = Dialog(ctx.shell, ("Изменить " if rid else "Новая запись: ") + names[kind], "Поля со звёздочкой обязательны.", width=480, name="catalog_edit")
    base = cur["e"] if cur else None
    name_val = (base["name"] if kind == "venues" else base[1]) if base else ""
    e_name = line_edit("Название", text=name_val, max_len=60)
    e_name.setObjectName("cat_name")
    taken = {r["name"].lower() for r in catalog_rows(db, kind) if r["id"] != rid}
    f_name = Field("Название", e_name, required=True,
                   rule=lambda: "Введите название (от 2 символов)" if len(e_name.text().strip()) < 2 else
                   ("Такое название уже есть" if e_name.text().strip().lower() in taken else ""))
    fields = [f_name]
    extra = {}
    if kind == "interests":
        extra["cat"] = combo(mock.CATEGORIES, base[2] if base else None)
        fields.append(Field("Категория", extra["cat"], required=True))
    if kind == "venues":
        extra["city"] = combo(mock.CITIES, base["city_id"] if base else None)
        extra["addr"] = line_edit("Улица, дом", text=base["address"] if base else "", max_len=100)
        extra["cap"] = QSpinBox()
        extra["cap"].setRange(1, 200000)
        extra["cap"].setValue(base["capacity"] if base else 500)
        extra["lat"], extra["lon"] = QDoubleSpinBox(), QDoubleSpinBox()
        for s, lo, hi in ((extra["lat"], -90, 90), (extra["lon"], -180, 180)):
            s.setRange(lo, hi)
            s.setDecimals(4)
        extra["lat"].setValue(base["lat"] if base else 55.7558)
        extra["lon"].setValue(base["lon"] if base else 37.6173)
        f_addr = Field("Адрес", extra["addr"], required=True, rule=lambda: "" if len(extra["addr"].text().strip()) >= 5 else "Укажите адрес")
        geo = btn("Определить координаты (Nominatim)", "secondary", on=lambda: geocode())
        geo.setObjectName("btn_geocode")

        def geocode():
            if not ctx.need_online("Геокодирование"):
                return
            if not extra["addr"].text().strip():
                f_addr.set_error("Сначала укажите адрес")
                return
            extra["lat"].setValue(round(55.70 + (hash(extra["addr"].text()) % 1000) / 10000, 4))
            extra["lon"].setValue(round(37.50 + (hash(extra["addr"].text()[::-1]) % 1000) / 10000, 4))
            ctx.info("Координаты получены из OpenStreetMap Nominatim и сохранены в кеше (TTL 30 суток). © OpenStreetMap contributors",
                     title="Геокодирование")
        fields += [Field("Город", extra["city"], required=True), f_addr, Field("Вместимость", extra["cap"]),
                   row(Field("Широта", extra["lat"]), Field("Долгота", extra["lon"]), spacing=12), row(geo, STRETCH)]
    d.add(*fields)

    def save():
        if not f_name.check() or (kind == "venues" and not f_addr.check()):
            return
        name = e_name.text().strip()
        new_id = rid
        if kind == "categories":
            new_id = rid or max([x[0] for x in mock.CATEGORIES] + [0]) + 1
            mock.CATEGORIES[:] = [x for x in mock.CATEGORIES if x[0] != new_id] + [(new_id, name)]
            mock.CATEGORIES.sort()
        elif kind == "interests":
            new_id = rid or max([x[0] for x in mock.INTERESTS] + [0]) + 1
            mock.INTERESTS[:] = [x for x in mock.INTERESTS if x[0] != new_id] + [(new_id, name, extra["cat"].currentData())]
            mock.INTERESTS.sort()
        elif kind == "cities":
            new_id = rid or max([x[0] for x in mock.CITIES] + [0]) + 1
            mock.CITIES[:] = [x for x in mock.CITIES if x[0] != new_id] + [(new_id, name)]
            mock.CITIES.sort()
        else:
            new_id = rid or max(list(db.venues) + [0]) + 1
            db.venues[new_id] = dict(id=new_id, name=name, city_id=extra["city"].currentData(), address=extra["addr"].text().strip(),
                                     capacity=extra["cap"].value(), lat=extra["lat"].value(), lon=extra["lon"].value())
        db.audit_add(ctx.session.user["login"], "UPDATE" if rid else "INSERT", kind, new_id, "—", f"name='{name}'")
        d.accept()
        if not ctx.queued("catalog", "UPDATE" if rid else "INSERT", f"{kind}: {name}"):
            ctx.ok(f"«{name}» {'обновлено' if rid else 'добавлено'}.")
        if params.get("on_saved"):
            params["on_saved"]()
    ok = btn("Сохранить", on=save)
    ok.setObjectName("btn_dialog_save")
    d.buttons(btn("Отмена", "secondary", on=d.reject), ok)
    d.name_edit, d.save_fn = e_name, save
    return d
