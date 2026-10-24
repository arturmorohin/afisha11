# -*- coding: utf-8 -*-
"""F13 Оформление заказа · F14 Оплата · F15 Заказ оплачен · F16 Мои заказы · F17 Заказ · F18 Мои билеты · F19 Билет (диалог)"""
import re
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QSpinBox

from .. import fmt, mock, theme
from ..registry import dialog, page
from ..screen import Redirect, Screen, clear_layout
from ..widgets.basic import (STRETCH, ChipGroup, Countdown, Field, QrPlaceholder, StateFlow, btn, card, card_grid, col,
                             empty_state, hsep, lbl, line_edit, note, row, search_edit, status_badge, status_text)
from ..widgets.dialogs import Dialog, ask
from ..widgets.table import Col, DataTable
from .common import TwoCol, date_filter, date_value, event_or_404
from .social import cell

MAX_PER_ORDER = 10
TEST_OK_CARD, TEST_FAIL_CARD = "4242424242424242", "4000000000000002"


def order_or_404(screen, key="order_id"):
    o = screen.db.order(screen.params.get(key, 0)) if screen.params.get(key) else None
    if o is None or o["user_id"] != screen.s.uid:
        return None
    return o


def order_lines(db, o):
    """Позиции заказа в виде таблицы-карточки: тип × количество — сумма."""
    rows = []
    for it in o["items"]:
        rows.append(row(lbl(f"{it['type_name']} × {it['qty']}", None), STRETCH, lbl(fmt.money(it["qty"] * it["price"]), "h3"), spacing=8))
    rows.append(hsep())
    rows.append(row(lbl("Итого", "h3"), STRETCH, lbl(fmt.money(o["total"]), "price"), spacing=8))
    return col(*rows, spacing=6)


def event_brief(db, e):
    v = db.venue(e["venue_id"])
    return col(lbl(e["title"], "h3", wrap=True), lbl(fmt.long(e["starts_at"]), "small"),
               lbl(f"{v['name']}, {db.city(v['city_id'])}", "small", wrap=True), spacing=2)


def luhn_ok(num):
    digits = [int(c) for c in num][::-1]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d * 2 > 9 else d * 2) for i, d in enumerate(digits))
    return total % 10 == 0


# ================================================================ F13 Оформление заказа
@page("checkout")
class CheckoutScreen(Screen):
    def build(self):
        db = self.db
        e = event_or_404(self)
        if e is None:
            raise Redirect("error_404")
        self.e = e
        self.header("Оформление заказа", "Выберите типы и количество билетов. Билеты резервируются на "
                    f"{db.settings['reserve_minutes']} минут после перехода к оплате.")
        blocked = None
        if e["status"] != "published":
            blocked = "Мероприятие недоступно для покупки."
        elif e["starts_at"] < mock.NOW:
            blocked = "Мероприятие уже началось: продажа закрыта."
        elif db.stock(e) <= 0:
            blocked = "Все билеты проданы."
        self.spins, self.stock_lbls, self.line_err = {}, {}, {}
        self.err_note = col(spacing=0)
        rows = []
        for t in e["types"]:
            left = max(0, t["total"] - t["sold"])
            sp = QSpinBox()
            sp.setRange(0, min(left, MAX_PER_ORDER))
            sp.setObjectName(f"qty_{t['id']}")
            sp.setEnabled(left > 0 and not blocked)
            sp.setFixedWidth(100)
            sp.valueChanged.connect(lambda *_: self.recalc())
            self.spins[t["id"]] = sp
            st = lbl("Распродано" if left <= 0 else (f"Осталось {left}" if left <= 20 else "В наличии"), "small")
            if left <= 0:
                st.setProperty("role", "error")
            self.stock_lbls[t["id"]] = st
            rows.append(row(col(lbl(t["name"], "h3"), st, spacing=0), STRETCH, lbl(fmt.money(t["price"]), "price"), sp, spacing=16))
            rows.append(hsep())
        rows.pop()
        left_col = col(self.err_note, card(lbl("Билеты", "h3"), *rows, margins=18, spacing=12),
                       note("Возврат возможен не позднее чем за 24 часа до начала. Билеты появятся в разделе «Мои билеты», копия — на e-mail "
                            f"{self.s.user['email']}.", "info"), spacing=14)
        self.sum_lines = col(spacing=4)
        self.total_lbl = lbl("0 ₽", "big")
        self.limit_lbl = lbl("", "error", wrap=True)
        self.pay_btn = btn("Перейти к оплате", icon="ticket", on=self.pay, enabled=False)
        self.pay_btn.setMinimumHeight(40)
        self.pay_btn.setObjectName("btn_checkout_pay")
        cancel = btn("Отмена", "secondary", on=lambda: self.go("event_details", event_id=e["id"]))
        cancel.setObjectName("btn_checkout_cancel")
        self.bind("checkout.pay", self.pay_btn)
        self.bind("checkout.cancel", cancel)
        self.bind("checkout.no_stock", self.pay_btn)
        summary = card(lbl("Ваш заказ", "h3"), event_brief(db, e), hsep(), self.sum_lines, hsep(),
                       row(lbl("К оплате", "muted"), STRETCH, self.total_lbl), self.limit_lbl, self.pay_btn, cancel,
                       margins=18, spacing=10)
        if blocked:
            self.err_note.layout().addWidget(note(blocked, "warning", "Покупка недоступна"))
        self.add(TwoCol(left_col, summary, right_w=340))
        self.stretch()
        self.recalc()

    def recalc(self):
        clear_layout(self.sum_lines.layout())
        total = qty = 0
        for t in self.e["types"]:
            n = self.spins[t["id"]].value()
            if n:
                qty += n
                total += n * t["price"]
                self.sum_lines.layout().addWidget(row(lbl(f"{t['name']} × {n}", None), STRETCH, lbl(fmt.money(n * t["price"]), "h3")))
        if not qty:
            self.sum_lines.layout().addWidget(lbl("Пока ничего не выбрано", "muted"))
        self.total_lbl.setText(fmt.money(total))
        too_many = qty > MAX_PER_ORDER
        self.limit_lbl.setText(f"В одном заказе — не более {MAX_PER_ORDER} билетов." if too_many else "")
        self.limit_lbl.setVisible(too_many)
        self.pay_btn.setEnabled(qty > 0 and not too_many)
        self.pay_btn.setToolTip("" if qty else "Выберите хотя бы один билет")
        self.qty, self.total = qty, total

    def refresh_stock(self):
        for t in self.e["types"]:
            left = max(0, t["total"] - t["sold"])
            sp = self.spins[t["id"]]
            sp.setMaximum(min(left, MAX_PER_ORDER))
            self.stock_lbls[t["id"]].setText("Распродано" if left <= 0 else f"Осталось {left}")

    def pay(self):
        if not self.ctx.need_online("Оформление заказа"):
            return
        items = {tid: sp.value() for tid, sp in self.spins.items() if sp.value()}
        try:
            o = self.db.create_order(self.s.user, self.e["id"], items)
        except mock.MockError as ex:
            clear_layout(self.err_note.layout())
            self.err_note.layout().addWidget(note(str(ex) + ". Уменьшите количество или выберите другой тип билета.", "error",
                                                  "Не удалось зарезервировать билеты"))
            self.refresh_stock()
            self.recalc()
            self.db.log("WARNING", f"orders: {ex}")
            return
        self.db.log("INFO", f"orders: создан заказ №{o['id']}, резерв {self.db.settings['reserve_minutes']} мин")
        self.s.touch()
        self.go("payment", order_id=o["id"])


# ================================================================ F14 Оплата
@page("payment")
class PaymentScreen(Screen):
    METHODS = [("card", "Банковская карта"), ("sbp", "СБП (QR-код)"), ("wallet", "Электронный кошелёк")]

    def build(self):
        db = self.db
        o = order_or_404(self)
        if o is None:
            raise Redirect("error_404")
        if o["status"] == "paid":
            raise Redirect("order_details", order_id=o["id"])
        if o["status"] != "new":
            raise Redirect("order_details", order_id=o["id"])
        self.o = o
        e = db.event(o["event_id"])
        self.processing = False
        self.header("Оплата заказа №%d" % o["id"], "Это учебный прототип: платёж имитируется, реальные деньги не списываются.")
        left = max(1, int((o["reserve_until"] - datetime.now()).total_seconds())) if o["reserve_until"] else 1
        self.countdown = Countdown(left)
        self.countdown.setObjectName("countdown")
        self.countdown.expired.connect(self.on_expired)
        self.bind("payment.expired", self.countdown)

        self.method = ChipGroup(self.METHODS, multi=False, selected=["card"])
        self.method.changed.connect(self.on_method)
        self.e_num = line_edit("0000 0000 0000 0000", max_len=19)
        self.e_num.setObjectName("card_number")
        self.e_exp = line_edit("ММ/ГГ", max_len=5)
        self.e_exp.setObjectName("card_exp")
        self.e_cvc = line_edit("•••", password=False, max_len=3)
        self.e_cvc.setObjectName("card_cvc")
        self.e_cvc.setEchoMode(QLineEdit.Password)
        self.e_name = line_edit("IVAN PETROV", max_len=40)
        self.e_name.setObjectName("card_holder")
        self.e_num.textEdited.connect(self.format_number)
        self.e_exp.textEdited.connect(self.format_exp)
        self.f_num = Field("Номер карты", self.e_num, rule=self.rule_number)
        self.f_exp = Field("Срок действия", self.e_exp, rule=self.rule_exp)
        self.f_cvc = Field("CVC", self.e_cvc, rule=lambda: "" if re.fullmatch(r"\d{3}", self.e_cvc.text()) else "3 цифры")
        self.f_name = Field("Владелец карты", self.e_name, rule=lambda: "" if len(self.e_name.text().strip()) >= 3 else "Укажите имя как на карте")
        self.card_box = col(self.f_num, row(self.f_exp, self.f_cvc, spacing=12),  self.f_name,
                            lbl("Тестовые карты: 4242 4242 4242 4242 — успешно, 4000 0000 0000 0002 — отказ банка. Срок — любой будущий, CVC — любые 3 цифры.",
                                "small", wrap=True), spacing=10)
        self.other_box = col(note("В прототипе этот способ только имитируется: нажмите «Оплатить», и платёж пройдёт успешно.", "info"), spacing=8)
        self.other_box.setVisible(False)
        self.fail_note = col(spacing=0)
        form = card(lbl("Способ оплаты", "h3"), self.method, self.card_box, self.other_box, self.fail_note, margins=18, spacing=12)

        self.pay_btn = btn(f"Оплатить {fmt.money(o['total'])}", icon="check", on=self.pay)
        self.pay_btn.setMinimumHeight(42)
        self.pay_btn.setObjectName("btn_pay")
        cancel = btn("Отменить заказ", "danger", on=self.cancel)
        cancel.setObjectName("btn_payment_cancel")
        self.bind("payment.pay", self.pay_btn)
        self.bind("payment.fail", self.pay_btn)
        self.bind("payment.cancel", cancel)
        summary = card(lbl("Заказ", "h3"), event_brief(db, e), hsep(), order_lines(db, o), hsep(),
                       lbl("Резерв билетов истекает через", "small"), row(self.countdown, STRETCH),
                       lbl("После окончания резерва заказ отменяется, билеты возвращаются в продажу.", "small", wrap=True),
                       self.pay_btn, cancel, margins=18, spacing=10)
        self.add(TwoCol(form, summary, right_w=340))
        self.stretch()

    # ---- форматирование и проверка полей
    def format_number(self, text):
        digits = re.sub(r"\D", "", text)[:16]
        self.e_num.setText(" ".join(digits[i:i + 4] for i in range(0, len(digits), 4)))

    def format_exp(self, text):
        d = re.sub(r"\D", "", text)[:4]
        self.e_exp.setText(d if len(d) <= 2 else d[:2] + "/" + d[2:])

    def rule_number(self):
        d = re.sub(r"\D", "", self.e_num.text())
        if len(d) != 16:
            return "Введите 16 цифр номера карты"
        return "" if luhn_ok(d) else "Номер карты введён неверно"

    def rule_exp(self):
        m = re.fullmatch(r"(\d{2})/(\d{2})", self.e_exp.text())
        if not m:
            return "Формат ММ/ГГ"
        mm, yy = int(m.group(1)), 2000 + int(m.group(2))
        if not 1 <= mm <= 12:
            return "Месяц от 01 до 12"
        now = mock.NOW
        return "Срок действия карты истёк" if (yy, mm) < (now.year, now.month) else ""

    def on_method(self):
        m = (self.method.selected or ["card"])[0]
        self.card_box.setVisible(m == "card")
        self.other_box.setVisible(m != "card")

    # ---- действия
    def pay(self):
        if self.processing:
            return
        if not self.ctx.need_online("Оплата"):
            return
        method = (self.method.selected or ["card"])[0]
        if method == "card":
            if not all([self.f_num.check(), self.f_exp.check(), self.f_cvc.check(), self.f_name.check()]):
                return
        clear_layout(self.fail_note.layout())
        self.processing = True
        self.pay_btn.setEnabled(False)
        self.pay_btn.setText("Обработка платежа…")
        delay = 0 if self.ctx.test_mode else 900
        QTimer.singleShot(delay, lambda: self.finish(method))

    def finish(self, method):
        self.processing = False
        if self.o["status"] != "new":                       # резерв успел истечь
            return
        if method == "card" and re.sub(r"\D", "", self.e_num.text()) == TEST_FAIL_CARD:
            self.pay_btn.setEnabled(True)
            self.pay_btn.setText(f"Оплатить {fmt.money(self.o['total'])}")
            self.fail_note.layout().addWidget(note("Банк отклонил платёж (код 05). Проверьте данные карты или выберите другой способ оплаты.",
                                                   "error", "Платёж не прошёл"))
            self.db.log("WARNING", f"payment: отказ банка, заказ №{self.o['id']}")
            return
        try:
            self.db.pay_order(self.o["id"], method)
        except mock.MockError as ex:
            self.ctx.err(str(ex))
            return
        self.countdown.stop()
        self.db.log("INFO", f"payment: заказ №{self.o['id']} оплачен ({method}), выпущены билеты")
        self.s.touch()
        self.go("order_done", order_id=self.o["id"])

    def cancel(self):
        def do():
            self.countdown.stop()
            try:
                self.db.cancel_order(self.o["id"])
            except mock.MockError as ex:
                self.ctx.err(str(ex))
                return
            self.ctx.info(f"Заказ №{self.o['id']} отменён. Билеты возвращены в продажу.")
            self.s.touch()
            self.go("my_orders")
        ask(self, "Отменить заказ?", "Резерв будет снят, билеты вернутся в продажу.", ok="Отменить заказ", cancel="Вернуться",
            danger=True, on_yes=do)

    def on_expired(self):
        if self.o["status"] == "new":
            try:
                self.db.cancel_order(self.o["id"])
            except mock.MockError:
                pass
        self.db.log("WARNING", f"orders: резерв заказа №{self.o['id']} истёк")
        self.ctx.warn("Время резерва истекло. Заказ отменён, билеты возвращены в продажу.", title="Резерв истёк")
        self.s.touch()
        self.go("my_orders")


# ================================================================ F15 Заказ оплачен
@page("order_done")
class OrderDoneScreen(Screen):
    def build(self):
        db = self.db
        o = order_or_404(self)
        if o is None or o["status"] not in ("paid", "completed"):
            raise Redirect("error_404")
        e = db.event(o["event_id"])
        n = sum(i["qty"] for i in o["items"])
        mark = QLabel()
        mark.setPixmap(theme.pixmap("check_circle", "success", 64))
        mark.setAlignment(Qt.AlignCenter)
        tickets = btn("Показать билеты", icon="ticket", on=lambda: self.go("my_tickets"))
        tickets.setObjectName("btn_show_tickets")
        orders = btn("К моим заказам", "secondary", on=lambda: self.go("my_orders"))
        orders.setObjectName("btn_to_orders")
        self.bind("order_done.tickets", tickets)
        self.bind("order_done.orders", orders)
        box = card(mark, lbl(f"Заказ №{o['id']} оплачен", "h1", align=Qt.AlignCenter),
                   lbl(f"Мы выпустили {n} {fmt.plural(n, 'билет', 'билета', 'билетов')}. Копия отправлена на {self.s.user['email']}.",
                       "muted", wrap=True, align=Qt.AlignCenter),
                   hsep(), event_brief(db, e), order_lines(db, o), hsep(), row(STRETCH, tickets, orders, STRETCH, spacing=10),
                   margins=28, spacing=12)
        box.setMaximumWidth(560)
        self.add(row(STRETCH, box, STRETCH))
        self.stretch()


# ================================================================ F16 Мои заказы
ORDER_FILTERS = [("all", "Все"), ("new", "Ожидают оплаты"), ("paid", "Оплачены"), ("completed", "Завершены"),
                 ("cancelled", "Отменены"), ("refunded", "Возвращены")]


@page("my_orders")
class MyOrdersScreen(Screen):
    def build(self):
        db = self.db
        pref = self.s.prefs.get("orders_filter", {})
        self.header("Мои заказы", "Статусы: ожидает оплаты → оплачен → завершён; возможны отмена и возврат.")
        self.chips = ChipGroup(ORDER_FILTERS, multi=False, selected=[pref.get("status", "all")])
        self.chips.changed.connect(self.on_filter)
        self.d_from, self.d_to = date_filter("Заказы с"), date_filter("Заказы по")
        for w in (self.d_from, self.d_to):
            w.dateChanged.connect(lambda *_: self.on_filter())
        self.reset = btn("Сбросить", "ghost", on=self.reset_filters)
        self.reset.setObjectName("btn_orders_reset")
        self.bind("my_orders.filter", self.chips)
        self.add(card(self.chips, row(Field("Дата заказа с", self.d_from), Field("по", self.d_to), STRETCH, self.reset, spacing=10),
                      margins=14, spacing=10))
        self.info = lbl("", "muted")
        self.add(self.info)
        self.box = col(spacing=8)
        self.add(self.box)
        self.stretch()
        self.render()

    def filtered(self):
        sel = (self.chips.selected or ["all"])[0]
        d1, d2 = date_value(self.d_from), date_value(self.d_to)
        res = []
        for o in self.db.user_orders(self.s.uid):
            if sel != "all" and o["status"] != sel:
                continue
            if d1 and o["created_at"].date() < d1:
                continue
            if d2 and o["created_at"].date() > d2:
                continue
            res.append(o)
        return res

    def on_filter(self):
        self.s.prefs["orders_filter"] = {"status": (self.chips.selected or ["all"])[0]}
        self.render()

    def reset_filters(self):
        self.chips.set_selected(["all"])
        for w in (self.d_from, self.d_to):
            w.blockSignals(True)
            w.setDate(w.minimumDate())
            w.blockSignals(False)
        self.on_filter()

    def render(self):
        clear_layout(self.box.layout())
        res = self.filtered()
        total = len(self.db.user_orders(self.s.uid))
        self.info.setText(f"Показано заказов: {len(res)} из {total}")
        if not res:
            if total == 0:
                go = btn("К каталогу", on=lambda: self.go("events"))
                self.bind("my_orders.catalog", go)
                self.box.layout().addWidget(empty_state("Заказов пока нет", "Выберите мероприятие в каталоге и оформите первый заказ.", "receipt", go))
            else:
                self.box.layout().addWidget(empty_state("Нет заказов по выбранным условиям", "Измените фильтр или нажмите «Сбросить».", "search"))
            return
        rows = []
        for o in res:
            e = self.db.event(o["event_id"])
            rows.append(dict(id=o["id"], title=e["title"], created_at=o["created_at"], qty=sum(i["qty"] for i in o["items"]),
                             total=o["total"], status=o["status"]))
        t = DataTable([Col("id", "№", 80, fmt=lambda v: f"№{v}"), Col("title", "Мероприятие", 0, link=True),
                       Col("created_at", "Оформлен", 140, fmt=fmt.dt), Col("qty", "Билетов", 80, "r"),
                       Col("total", "Сумма", 110, "r", fmt=fmt.money),
                       Col("status", "Статус", 160, badge=lambda s: status_text("order", s)),
                       Col("pay", "", 130, widget=self.pay_cell, export=False)], activate="click")
        t.set_rows(rows)
        t.row_activated.connect(lambda r: self.go("order_details", order_id=r["id"]))
        self.bind("my_orders.open", t)
        self.table = t
        self.box.layout().addWidget(t)

    def pay_cell(self, r):
        if r["status"] != "new":
            return lbl("", None)
        b = btn("Оплатить", icon="check", on=lambda: self.go("payment", order_id=r["id"]))
        b.setObjectName(f"pay_{r['id']}")
        self.bind("my_orders.pay", b)
        return cell(b)


# ================================================================ F17 Заказ
@page("order_details")
class OrderDetailsScreen(Screen):
    def build(self):
        db = self.db
        o = order_or_404(self)
        if o is None:
            raise Redirect("error_404")
        self.o = o
        e = db.event(o["event_id"])
        ev_btn = btn(e["title"], "link", icon="open", icon_size=14, on=lambda: self.go("event_details", event_id=e["id"]))
        ev_btn.setObjectName("link_event")
        self.bind("order_details.event", ev_btn)
        self.header(f"Заказ №{o['id']}", f"Оформлен {fmt.dt(o['created_at'])}", status_badge("order", o["status"]))

        path, nxt = self.flow(o)
        flow = StateFlow(path, nxt)
        flow.setObjectName("state_flow")
        self.add(card(lbl("Статус заказа", "h3"), flow, margins=18, spacing=8))

        t = DataTable([Col("type_name", "Тип билета", 0), Col("price", "Цена", 110, "r", fmt=fmt.money), Col("qty", "Кол-во", 90, "r"),
                       Col(lambda r: r["price"] * r["qty"], "Сумма", 120, "r", fmt=fmt.money)], multi_sort=False)
        t.set_rows(o["items"])
        info = [("Мероприятие", ev_btn), ("Когда", lbl(fmt.long(e["starts_at"]), None)),
                ("Площадка", lbl(f"{db.venue(e['venue_id'])['name']}, {db.venue(e['venue_id'])['address']}", None, wrap=True)),
                ("Оплата", lbl(self.pay_text(o), None))]
        grid = col(*[row(lbl(k, "small"), (w, 1), spacing=12) for k, w in info], spacing=8)
        for i in range(grid.layout().count()):
            grid.layout().itemAt(i).widget().layout().itemAt(0).widget().setFixedWidth(100)
        left = col(card(lbl("Мероприятие", "h3"), grid, margins=18, spacing=10),
                   card(lbl("Состав заказа", "h3"), t, row(STRETCH, lbl("Итого", "h3"), lbl(fmt.money(o["total"]), "price")), margins=18, spacing=10),
                   spacing=14)
        self.add(TwoCol(left, self.actions(o, e), right_w=330))
        self.stretch()

    @staticmethod
    def pay_text(o):
        if not o["paid_at"]:
            return "не оплачен"
        names = {"card": "банковская карта", "sbp": "СБП", "wallet": "электронный кошелёк"}
        return f"{names.get(o['payment_method'], o['payment_method'])} · {fmt.dt(o['paid_at'])}"

    @staticmethod
    def flow(o):
        s = o["status"]
        if s == "new":
            return [("new", "Ожидает оплаты", "warning")], [("paid", "Оплачен"), ("cancelled", "Отменён")]
        if s == "paid":
            return [("new", "Создан", "neutral"), ("paid", "Оплачен", "success")], [("completed", "Завершён"), ("refunded", "Возвращён")]
        if s == "completed":
            return [("new", "Создан", "neutral"), ("paid", "Оплачен", "success"), ("completed", "Завершён", "info")], []
        if s == "refunded":
            return [("new", "Создан", "neutral"), ("paid", "Оплачен", "success"), ("refunded", "Возвращён", "accent")], []
        return [("new", "Создан", "neutral"), ("cancelled", "Отменён", "neutral")], []

    def actions(self, o, e):
        db = self.db
        items = [lbl("Действия", "h3")]
        if o["status"] == "new":
            left = max(0, int((o["reserve_until"] - datetime.now()).total_seconds() // 60)) if o["reserve_until"] else 0
            items.append(note(f"Резерв действует ещё около {left} мин. После этого заказ будет отменён.", "warning"))
            pay = btn("Оплатить", icon="check", on=lambda: self.go("payment", order_id=o["id"]))
            pay.setMinimumHeight(38)
            pay.setObjectName("btn_pay_order")
            self.bind("order_details.pay", pay)
            cancel = btn("Отменить заказ", "danger", on=self.cancel)
            cancel.setObjectName("btn_cancel_order")
            self.bind("order_details.cancel", cancel)
            items += [pay, cancel]
        if o["status"] in ("paid", "completed", "refunded"):
            tk = btn("Билеты", icon="ticket", on=lambda: self.go("my_tickets"), enabled=o["status"] != "refunded")
            tk.setObjectName("btn_order_tickets")
            self.bind("order_details.tickets", tk)
            items.append(tk)
        if o["status"] == "paid":
            ok, why = db.can_refund(o)
            rf = btn("Вернуть билеты", "danger", on=self.refund, enabled=ok)
            rf.setObjectName("btn_refund")
            if not ok:
                rf.setToolTip(why)
            self.bind("order_details.refund", rf)
            items.append(rf)
            items.append(note(f"Возврат возможен не позднее чем за {db.settings['refund_hours']} ч до начала." if ok else why,
                              "info" if ok else "warning"))
        if o["status"] == "refunded":
            items.append(note("Деньги возвращены на способ оплаты в течение 3–5 рабочих дней. Билеты недействительны.", "info"))
        if o["status"] == "cancelled":
            items.append(note("Заказ отменён: билеты возвращены в продажу, деньги не списывались.", "info"))
        return card(*items, margins=18, spacing=10)

    def cancel(self):
        def do():
            try:
                self.db.cancel_order(self.o["id"])
            except mock.MockError as ex:
                self.ctx.err(str(ex))
                return
            self.ctx.info(f"Заказ №{self.o['id']} отменён. Билеты возвращены в продажу.")
            self.s.touch()
            self.go("my_orders")
        ask(self, "Отменить заказ?", "Резерв будет снят, билеты вернутся в продажу.", ok="Отменить заказ", cancel="Вернуться", danger=True, on_yes=do)

    def refund(self):
        o = self.o

        def do():
            if not self.ctx.need_online("Возврат билетов"):
                return
            try:
                self.db.refund_order(o["id"])
            except mock.MockError as ex:
                self.ctx.err(str(ex), title="Возврат невозможен")
                return
            self.db.notify(self.s.uid, "order", f"Возврат по заказу №{o['id']} оформлен", f"Сумма {fmt.money(o['total'])} вернётся в течение 3–5 дней",
                           ("order_details", {"order_id": o["id"]}))
            self.ctx.ok(f"Возврат оформлен: {fmt.money(o['total'])}.", title=f"Заказ №{o['id']}")
            self.s.touch()
            self.go("my_orders")
        ask(self, "Вернуть билеты?", f"Заказ №{o['id']}: {fmt.money(o['total'])} будет возвращена на способ оплаты. "
            "Билеты станут недействительными, действие необратимо.", ok="Вернуть билеты", danger=True, on_yes=do)


# ================================================================ F18 Мои билеты
TICKET_FILTERS = [("valid", "Действующие"), ("used", "Использованные"), ("refunded", "Возвращённые"), ("all", "Все")]


@page("my_tickets")
class MyTicketsScreen(Screen):
    def build(self):
        self.header("Мои билеты", "Покажите код на входе. Билеты доступны и без интернета — они хранятся в локальной копии.")
        self.search = search_edit("Поиск по мероприятию или коду (Ctrl+F)")
        self.search.setObjectName("tickets_search")
        self.search.textChanged.connect(lambda *_: self.render())
        self.chips = ChipGroup(TICKET_FILTERS, multi=False, selected=["valid"])
        self.chips.changed.connect(self.render)
        self.add(card(row((self.search, 1), spacing=8), self.chips, margins=14, spacing=10))
        self.box = col(spacing=12)
        self.add(self.box)
        self.stretch()
        self.render()

    def render(self):
        clear_layout(self.box.layout())
        sel = (self.chips.selected or ["valid"])[0]
        q = self.search.text().strip().lower()
        tks = []
        for t in self.db.user_tickets(self.s.uid):
            e = self.db.event(t["event_id"])
            if sel != "all" and t["status"] != sel:
                continue
            if q and q not in e["title"].lower() and q not in t["code"].lower():
                continue
            tks.append((e, t))
        tks.sort(key=lambda x: (x[1]["status"] != "valid", x[0]["starts_at"]))
        if not tks:
            self.box.layout().addWidget(empty_state("Билетов не найдено", "Измените фильтр или поиск. Новые билеты появятся после оплаты заказа.", "ticket"))
            return
        self.box.layout().addWidget(card_grid([self.ticket_card(e, t) for e, t in tks], min_w=360, gap=14, max_cols=3))

    def ticket_card(self, e, t):
        db = self.db
        v = db.venue(e["venue_id"])
        show = btn("Показать код", icon="key", on=lambda: self.go("ticket_view", ticket_id=t["id"]), enabled=t["status"] == "valid")
        show.setObjectName(f"show_code_{t['id']}")
        self.bind("my_tickets.show_code", show)
        link = btn(e["title"], "link", on=lambda: self.go("event_details", event_id=e["id"]))
        link.setObjectName(f"ticket_event_{t['id']}")
        self.bind("my_tickets.event", link)
        c = card(row((link, 1), status_badge("ticket", t["status"]), spacing=8),
                 lbl(fmt.long(e["starts_at"]), "small"), lbl(f"{v['name']}, {db.city(v['city_id'])}", "small", wrap=True), hsep(),
                 row(lbl(t["type_name"], "h3"), STRETCH, lbl(fmt.money(t["price"]), "price")),
                 row(lbl("Код", "small"), lbl(t["code"], "mono", selectable=True), STRETCH, show, spacing=8), margins=16, spacing=8)
        c.setObjectName(f"ticket_{t['id']}")
        return c


# ================================================================ F19 Билет (диалог)
@dialog("ticket_view")
def ticket_dialog(ctx, params):
    db = ctx.db
    t = next((x for x in db.tickets if x["id"] == params["ticket_id"] and x["user_id"] == ctx.session.uid), None)
    if t is None:
        d = Dialog(ctx.shell, "Билет не найден", "", width=420, name="ticket_view")
        d.add(note("Такого билета нет или он принадлежит другому пользователю.", "error"))
        close = btn("Закрыть", "secondary", on=d.accept)
        d.bind("ticket_view.close", close)
        d.buttons(close)
        return d
    e = db.event(t["event_id"])
    v = db.venue(e["venue_id"])
    d = Dialog(ctx.shell, "Электронный билет", e["title"], width=460, name="ticket_view")
    qr = QrPlaceholder(t["code"], 220)
    qr.setObjectName("ticket_qr")
    d.add(row(STRETCH, qr, STRETCH))
    d.add(lbl(t["code"], "h2", align=Qt.AlignCenter, selectable=True))
    d.add(lbl(f"{fmt.long(e['starts_at'])}\n{v['name']}, {db.city(v['city_id'])}\n{t['type_name']} · {fmt.money(t['price'])}", "muted",
              align=Qt.AlignCenter, wrap=True))
    if t["status"] != "valid":
        d.add(note({"used": "Билет уже использован.", "refunded": "Билет возвращён и недействителен.",
                    "cancelled": "Билет отменён."}.get(t["status"], ""), "warning"))
    d.add(lbl("Покажите QR-код контролёру на входе. Скриншот не нужен: билет откроется и без интернета. "
              "В боевой версии вместо заглушки — настоящий QR-код.", "small", wrap=True, align=Qt.AlignCenter))
    copy = btn("Копировать код", "secondary", icon="save", on=lambda: (QApplication.clipboard().setText(t["code"]), ctx.info("Код скопирован.", timeout=2)))
    close = btn("Закрыть", on=d.accept)
    close.setObjectName("btn_ticket_close")
    d.bind("ticket_view.close", close)
    d.buttons(copy, close)
    return d
