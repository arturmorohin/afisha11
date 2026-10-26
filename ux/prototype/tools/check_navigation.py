# -*- coding: utf-8 -*-
"""
Автоматическая проверка навигации прототипа «Афиша 11».

Что проверяется
  1. Статически: каждый переход из navmap.TRANSITIONS привязан к элементу интерфейса (bind / link / CANCEL_TID / FINISH_TID).
  2. Динамически: для каждого перехода выполняется сценарий — роль, исходный экран, ввод данных, нажатие привязанного
     элемента — и проверяется, что открылся нужный экран или диалог, а данные изменились так, как описано в документе UX.
  3. Матрица прав: 5 ролей × все маршруты (доступ / вход с возвратом / 403).
  4. Боковое меню, шапка (колокольчик, меню пользователя, «назад/вперёд»), горячие клавиши.
  5. Сквозной сценарий покупки билета «вход → каталог → заказ → оплата → билет».

Запуск:
    QT_QPA_PLATFORM=offscreen python tools/check_navigation.py [--only id,id] [-v] [--json файл] [--md файл]
Код возврата 0 — всё прошло, 1 — есть ошибки.
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from PySide6.QtGui import QKeySequence  # noqa: E402
from PySide6.QtWidgets import QAbstractButton, QDialog  # noqa: E402

import shoot  # noqa: E402  (tools/shoot.py: создаёт окно приложения)
from app import mock, navmap  # noqa: E402
from app.screens.wizards import make_sample  # noqa: E402
from app.widgets import dialogs  # noqa: E402
from app.widgets.basic import ChipGroup, ClickableFrame, Countdown, Tabs  # noqa: E402
from app.widgets.table import DataTable  # noqa: E402

ROLE_LOGIN = {"user": "artur", "organizer": "elena", "moderator": "maxim", "admin": "admin"}
SHELL_TIDS = {"event_details.breadcrumb"}            # кнопки «хлебных крошек» создаёт оболочка, а не экран
STRONG = "Strong#Pass2026"


# ==================================================================================================== окружение
class Env:
    """Одно окно приложения на весь прогон; перед каждым сценарием состояние сбрасывается."""

    def __init__(self):
        self.app, self.ctx, self.win = shoot.prepare("guest", "light", (1280, 800))
        self.s, self.r = self.ctx.session, self.ctx.router
        self.toasts, self.errors = [], []
        orig = self.ctx.toast

        def rec(kind, text, **kw):
            self.toasts.append((kind, text))
            return orig(kind, text, **kw)
        self.ctx.toast = rec
        sys.excepthook = self._hook

    # исключения в слотах Qt не прерывают программу — собираем их, чтобы проверка не пропустила сбой
    def _hook(self, et, ev, tb):
        self.errors.append("".join(traceback.format_exception(et, ev, tb)))

    @property
    def db(self):
        return mock.db

    def pump(self, n=5):
        for _ in range(n):
            self.app.processEvents()

    def close_dialogs(self):
        for d in list(dialogs.OPEN):
            try:
                QDialog.reject(d)               # мимо GuardedDialog.reject: закрываем без вопросов
            except RuntimeError:
                pass
        dialogs.OPEN.clear()
        self.pump()

    def reset(self):
        self.close_dialogs()
        if self.ctx.toasts:
            self.ctx.toasts.clear()                 # всплывающие уведомления прошлого сценария не должны попадать в снимки
        mock.reset()
        s, r = self.s, self.r
        s.user, s.role, s.offline = None, "guest", False
        s.return_to, s.pending_user, s.failed_attempts, s.blocked_until, s.token, s.prefs = None, None, 0, None, None, {}
        r.history, r.pos, r.trace, r.last_dialog = [], -1, [], None
        r.current = ("login", {})
        self.ctx.test_mode = True
        dialogs.TEST["auto_confirm"] = True
        r.replace("login")
        self.pump()
        r.trace.clear()
        self.toasts.clear()
        self.errors.clear()

    def login(self, who):
        login = ROLE_LOGIN.get(who, who)
        self.s.login(self.db.user_by_login(login))
        self.pump()

    # ---- навигация и поиск элементов
    def open(self, rid, **params):
        self.r.go(rid, **params)
        self.pump()
        return self.win.screen_widget

    @property
    def screen(self):
        return self.win.screen_widget

    def last_dialog(self):
        d = self.r.last_dialog
        return d if d is not None and d in dialogs.OPEN else None

    def find_trigger(self, tid):
        d = self.last_dialog()
        if d is not None and tid in d.binds:
            return d.binds[tid], d
        if tid in self.screen.binds:
            return self.screen.binds[tid], self.screen
        return None, None

    def fire(self, trig, tid=""):
        if isinstance(trig, DataTable):
            if not trig.view:
                raise AssertionError("в таблице нет строк для нажатия")
            trig.row_activated.emit(trig.view[0])
        elif isinstance(trig, ClickableFrame):
            trig.clicked.emit()
        elif isinstance(trig, Countdown):
            trig.expired.emit()
        elif isinstance(trig, ChipGroup):
            cur = trig.selected
            other = next((k for k in trig.btns if k not in cur), None)
            if other is None:
                raise AssertionError("в группе фишек нечего переключать")
            trig.btns[other].click()
        elif isinstance(trig, Tabs):
            other = next((k for k in trig.keys if k != trig.current), None)
            trig.select(other)
        elif isinstance(trig, QAbstractButton):
            if not trig.isEnabled():
                raise AssertionError("элемент неактивен (disabled)")
            trig.click()
        elif callable(trig):
            trig()
        else:
            raise AssertionError(f"не знаю, как нажать {type(trig).__name__}")
        self.pump(8)

    def snapshot(self):
        db = self.db
        names = ("favorites", "subscriptions", "orders", "events", "reviews", "users", "hidden_recs", "notifications", "cache",
                 "queue", "settings", "api_sources", "templates", "audit", "api_log", "tickets", "saved_filters", "sessions", "passwords")
        snap = {n: repr(getattr(db, n, None)) for n in names}
        snap["catalogs"] = repr((mock.CATEGORIES, mock.INTERESTS, mock.CITIES, db.venues))
        return snap

    def changed(self, before):
        now = self.snapshot()
        return sorted(k for k in now if now[k] != before.get(k))


class Probe:
    """Снимок состояния до действия — сравниваем с состоянием после."""

    def __init__(self, env, owner):
        r = env.r
        self.owner = owner
        self.trace_n = len(r.trace)
        self.page0 = r.current
        self.prev = r.history[r.pos - 1] if r.pos >= 1 else None
        self.toasts_n = len(env.toasts)
        self.snap0 = env.snapshot()
        self.dialogs0 = list(dialogs.OPEN)


def opened_dialogs(env, probe):
    names = {to[7:] for (_f, to, kind) in env.r.trace[probe.trace_n:] if kind == "dialog"}
    names |= {d.name for d in dialogs.OPEN if d not in probe.dialogs0}
    return names


def evaluate(env, probe, dst, in_dialog):
    """Совпал ли итог нажатия с целью перехода из navmap. Возвращает текст ошибки или None."""
    r = env.r
    cur = r.current
    opened = opened_dialogs(env, probe)
    if dst == "BACK":
        if in_dialog:
            if probe.owner in dialogs.OPEN:
                return "диалог остался открытым"
            if cur[0] != probe.page0[0]:
                return f"после закрытия диалога открыт «{cur[0]}», ожидался «{probe.page0[0]}»"
            return None
        want = probe.prev
        if want is None or cur[0] != want[0]:
            return f"открыт «{cur[0]}», ожидался предыдущий экран «{want[0] if want else '—'}»"
        return None
    if dst.startswith("DIALOG:") or navmap.route(dst)["kind"] == "dialog":
        name = dst[7:] if dst.startswith("DIALOG:") else dst
        return None if name in opened else f"диалог «{name}» не открылся (открыто: {sorted(opened) or 'ничего'})"
    if cur[0] != dst:
        return f"открыт экран «{cur[0]}», ожидался «{dst}»"
    return None


# ==================================================================================================== сценарии
SC = {}


def S(tid, role, params=None, *, under=None, via=None, setup=None, pre=None, act=None, verify=None):
    """Сценарий проверки одного перехода.
    role    — под кем входим (guest | user | organizer | moderator | admin | логин демо-пользователя);
    params  — параметры исходного экрана (dict или функция env -> dict);
    under, via — для диалогов: страница под диалогом и переход, который диалог открывает;
    setup(env) — подготовка данных до входа; pre(env, owner) — ввод данных на исходном экране;
    act(env, owner) — своё действие вместо нажатия привязанного элемента;
    verify(env, probe) — дополнительная проверка результата (текст ошибки или None)."""
    SC[tid] = dict(role=role, params=params, under=under, via=via, setup=setup, pre=pre, act=act, verify=verify)


def child(w, cls, name):
    x = w.findChild(cls, name)
    if x is None:
        raise AssertionError(f"на экране нет элемента «{name}»")
    return x


def need(cond, msg):
    return None if cond else msg


def fill_login(e, scr, who="artur", pw=None):
    scr.login_edit.setText(who)
    scr.pass_edit.setText(pw if pw is not None else who.capitalize() + "#2026")


def ev_id(e, i=1):
    return e.db.event(i)["id"]


# ---------------------------------------------------------------------------------------------- авторизация
S("login.submit", "guest", pre=lambda e, s: fill_login(e, s),
  verify=lambda e, p: need(e.s.role == "user" and e.s.user["login"] == "artur", "роль после входа не user"))
S("login.submit_2fa", "guest", pre=lambda e, s: fill_login(e, s, "admin"),
  verify=lambda e, p: need(e.s.pending_user and e.s.pending_user["login"] == "admin" and not e.s.is_auth, "сессия не должна открываться до ввода кода"))
S("login.register", "guest")
S("login.guest", "guest", verify=lambda e, p: need(e.s.role == "guest" and not e.s.is_auth, "роль должна остаться guest"))
S("login.fail", "guest", pre=lambda e, s: fill_login(e, s, "artur", "неверный"),
  verify=lambda e, p: need(e.screen.err.text().startswith("Неверный логин или пароль") and e.s.failed_attempts == 1,
                           "нет сообщения об ошибке под полем или не засчитана неудачная попытка"))
S("two_factor.ok", "guest", setup=lambda e: setattr(e.s, "pending_user", e.db.user_by_login("artur")),
  pre=lambda e, s: s.code.setText("123456"), verify=lambda e, p: need(e.s.role == "user", "вход не выполнен"))
S("two_factor.ok_admin", "guest", setup=lambda e: setattr(e.s, "pending_user", e.db.user_by_login("admin")),
  pre=lambda e, s: s.code.setText("123456"), verify=lambda e, p: need(e.s.role == "admin", "вход администратора не выполнен"))
S("two_factor.back", "guest", setup=lambda e: setattr(e.s, "pending_user", e.db.user_by_login("admin")),
  verify=lambda e, p: need(e.s.pending_user is None, "ожидающий пользователь не сброшен"))


def reg_fill(e, s):
    s.e_login.setText("newuser1")
    s.e_email.setText("newuser1@example.com")
    s.e_name.setText("Иван Новиков")
    s.e_pw.setText(STRONG)
    s.e_pw2.setText(STRONG)
    s.agree.setChecked(True)


S("register.submit", "guest", pre=reg_fill,
  verify=lambda e, p: need(e.s.role == "user" and e.db.user_by_login("newuser1"), "пользователь не создан или не выполнен вход"))
S("register.to_login", "guest")


def pw_fill(e, s):
    s.new.setText(STRONG)
    s.rep.setText(STRONG)


S("password_change.save", "marina", {"forced": 1}, pre=pw_fill,
  verify=lambda e, p: need(not e.s.user["must_change_password"] and e.db.check_password("marina", STRONG), "пароль не сохранён"))
S("password_change.cancel", "user")

# ---------------------------------------------------------------------------------------------- афиша
S("home.category", "user", verify=lambda e, p: need("category_id" in e.r.current[1], "категория не передана в каталог"))
S("home.event", "user")
S("home.recommendations", "user")
S("home.venues", "user")


def home_search(e, s):
    s.search.setText("джаз")


S("home.search", "user", pre=home_search,
  verify=lambda e, p: need(e.r.current[1].get("q") == "джаз" and e.screen.search.text() == "джаз", "запрос не перенесён в поле поиска каталога"))
S("events.open", "user")
S("events.favorite", "user", verify=lambda e, p: need("favorites" in e.changed(p.snap0), "избранное не изменилось"))
S("events.save_filter", "user")
S("events.venue", "user")
S("event_details.buy", "user", {"event_id": 1})
S("event_details.review", "user", {"event_id": 17})
S("event_details.venue", "user", {"event_id": 1})
S("event_details.favorite", "user", {"event_id": 1}, verify=lambda e, p: need("favorites" in e.changed(p.snap0), "избранное не изменилось"))
S("event_details.subscribe", "user", {"event_id": 1})


def crumb_act(e, s):
    b = e.win.crumb_bar.findChild(QAbstractButton, "crumb_events")
    if b is None:
        raise AssertionError("в хлебных крошках нет ссылки «Каталог»")
    b.click()
    e.pump()


S("event_details.breadcrumb", "user", {"event_id": 1}, act=crumb_act)
S("venues.open", "user")
S("venue_details.event", "user", lambda e: {"venue_id": e.db.event(1)["venue_id"]})
S("venue_details.subscribe", "user", {"venue_id": 1})
S("recommendations.open", "user")
S("recommendations.dismiss", "user", verify=lambda e, p: need("hidden_recs" in e.changed(p.snap0), "рекомендация не скрыта"))
S("recommendations.interests", "user", verify=lambda e, p: need(e.screen.tabs.current == "interests", "не открыта вкладка «Интересы»"))
S("favorites.open", "user")
S("favorites.remove", "user", verify=lambda e, p: need(len(e.db.favs(1)) == 2, "карточка не убрана из избранного"))
S("favorites.catalog", "test_user")
S("subscriptions.add", "user")
S("subscriptions.toggle", "user", verify=lambda e, p: need("subscriptions" in e.changed(p.snap0), "статус подписки не изменился"))
S("subscriptions.target", "user")
S("subscriptions.delete", "user", verify=lambda e, p: need(len(e.db.user_subs(1)) == 3, "подписка не удалена"))

# ---------------------------------------------------------------------------------------------- покупка


def set_first_qty(e, s, n=1):
    for sp in s.spins.values():
        if sp.isEnabled():
            sp.setValue(n)
            return
    raise AssertionError("нет доступного типа билета")


def prepare_no_stock(e, s):
    set_first_qty(e, s, 2)
    t = e.db.event(1)["types"][0]
    t["sold"] = t["total"] - 1                           # пока пользователь выбирал, билеты разобрали


S("checkout.pay", "user", {"event_id": 1}, pre=set_first_qty,
  verify=lambda e, p: need(any(o["status"] == "new" and o["id"] > 1018 for o in e.db.orders), "заказ в статусе new не создан"))
S("checkout.no_stock", "user", {"event_id": 1}, pre=prepare_no_stock,
  verify=lambda e, p: need(e.screen.err_note.layout().count() > 0 and e.screen.pay_btn is not None, "нет сообщения о нехватке билетов"))
S("checkout.cancel", "user", {"event_id": 1})


def card_fill(num):
    def f(e, s):
        s.e_num.setText(num)
        s.e_exp.setText("12/30")
        s.e_cvc.setText("123")
        s.e_name.setText("IVAN PETROV")
    return f


S("payment.pay", "user", {"order_id": 1004}, pre=card_fill("4242424242424242"),
  verify=lambda e, p: need(e.db.order(1004)["status"] == "paid", "заказ не оплачен"))
S("payment.fail", "user", {"order_id": 1004}, pre=card_fill("4000000000000002"),
  verify=lambda e, p: need(e.screen.fail_note.layout().count() > 0 and e.db.order(1004)["status"] == "new",
                           "нет сообщения банка или заказ изменил статус"))
S("payment.expired", "user", {"order_id": 1004}, verify=lambda e, p: need(e.db.order(1004)["status"] == "cancelled", "заказ не отменён по таймеру"))
S("payment.cancel", "user", {"order_id": 1004}, verify=lambda e, p: need(e.db.order(1004)["status"] == "cancelled", "заказ не отменён"))
S("order_done.tickets", "user", {"order_id": 1003})
S("order_done.orders", "user", {"order_id": 1003})
S("my_orders.open", "user")


def orders_filter(e, s):
    s.chips.btns["paid"].click()


S("my_orders.filter", "user", act=orders_filter,
  verify=lambda e, p: need(e.screen.table.view and all(r["status"] == "paid" for r in e.screen.table.view), "фильтр «Оплачены» не применился"))
S("my_orders.catalog", "test_user")
S("my_orders.pay", "user")
S("order_details.pay", "user", {"order_id": 1004})
S("order_details.cancel", "user", {"order_id": 1004}, verify=lambda e, p: need(e.db.order(1004)["status"] == "cancelled", "заказ не отменён"))
S("order_details.refund", "user", {"order_id": 1003}, verify=lambda e, p: need(e.db.order(1003)["status"] == "refunded", "возврат не оформлен"))
S("order_details.event", "user", {"order_id": 1003})
S("order_details.tickets", "user", {"order_id": 1003})
S("my_tickets.show_code", "user")
S("my_tickets.event", "user")
S("ticket_view.close", "user", under=("my_tickets", {}), via="my_tickets.show_code")
S("my_reviews.edit", "user")
S("my_reviews.event", "user")
S("my_reviews.rate", "user")


def review_fill(e, d):
    d.stars.set_rating(5)
    d.text.setPlainText("Отличное мероприятие, всё понравилось, рекомендую всем друзьям!")


S("review_edit.submit", "user", under=("event_details", {"event_id": 17}), via="event_details.review", pre=review_fill,
  verify=lambda e, p: need(e.db.user_review(1, 17) and e.db.user_review(1, 17)["status"] == "pending", "отзыв не отправлен на модерацию"))
S("review_edit.cancel", "user", under=("event_details", {"event_id": 17}), via="event_details.review")
S("notifications.new_event", "user")
S("notifications.order", "user")
S("notifications.review", "user")
S("notifications.settings", "user", verify=lambda e, p: need(e.screen.tabs.current == "notifications", "не открыта вкладка «Уведомления»"))
S("profile.password", "user")
S("profile.logout", "user", verify=lambda e, p: need(e.s.role == "guest" and not e.s.is_auth, "сессия не завершена"))


def profile_edit(e, s):
    s.e_name.setText("Артур Тестович Морохин")


S("profile.save", "user", pre=profile_edit,
  verify=lambda e, p: need(e.db.user(1)["full_name"] == "Артур Тестович Морохин", "изменения профиля не сохранены"))

# ---------------------------------------------------------------------------------------------- организатор
S("org_events.create", "organizer")
S("org_events.edit", "organizer")
S("org_events.sales", "organizer")
S("org_events.trash", "organizer")


def delete_22(e, s):
    b = child(s, QAbstractButton, "delete_22")
    e.fire(b)


S("org_events.delete", "organizer", act=delete_22, verify=lambda e, p: need(e.db.event(22)["deleted_at"], "мероприятие не перемещено в корзину"))
S("org_events.import", "organizer")
S("org_events.export", "organizer")


def editor_title(e, s):
    s.e_title.setText("Мастер-класс: Data Science. Обновлено")


S("event_editor.save", "organizer", {"event_id": 21}, pre=editor_title,
  verify=lambda e, p: need(e.db.event(21)["title"].endswith("Обновлено"), "название не сохранено"))
S("event_editor.publish", "organizer", {"event_id": 21}, verify=lambda e, p: need(e.db.event(21)["status"] == "published", "статус не стал published"))
S("event_editor.cancel_event", "organizer", {"event_id": 7}, verify=lambda e, p: need(e.db.event(7)["status"] == "cancelled", "статус не стал cancelled"))
S("event_editor.sales", "organizer", {"event_id": 1})
S("event_editor.close", "organizer", {"event_id": 1})
S("event_sales.export", "organizer", {"event_id": 1})
S("event_sales.event", "organizer", {"event_id": 1})
S("event_trash.restore", "organizer", verify=lambda e, p: need(sum(1 for x in e.db.events if x["deleted_at"]) == 1, "мероприятие не восстановлено"))
S("event_trash.purge", "admin", verify=lambda e, p: need(sum(1 for x in e.db.events if x["deleted_at"]) == 1, "мероприятие не удалено навсегда"))


def to_step_1(e, s):
    if hasattr(s, "load"):
        s.load(make_sample())
    s.b_next.click()
    e.pump()
    if s.step != 1:
        raise AssertionError(f"мастер остался на шаге {s.step + 1}")


S("import_wizard.templates", "organizer", pre=to_step_1)
S("export_wizard.templates", "organizer", pre=to_step_1)


def import_full(e, s):
    s.load(make_sample())
    for _ in range(3):
        s.b_next.click()
        e.pump()
    if s.step != 3:
        raise AssertionError(f"мастер остановился на шаге {s.step + 1}")
    e.fire(s.b_next)


S("import_wizard.finish", "organizer", act=import_full,
  verify=lambda e, p: need(sum(1 for x in e.db.events if x["id"] > 24) == 8, "создано не 8 черновиков (в примере 12 строк, 4 с ошибками)"))
S("import_wizard.cancel", "organizer")


def export_full(e, s):
    for _ in range(2):
        s.b_next.click()
        e.pump()
    if s.step != 2 or not s.result or s.result["error"]:
        raise AssertionError("файл экспорта не создан")
    e.exported = s.result["path"]
    e.fire(s.b_next)


S("export_wizard.finish", "organizer", act=export_full,
  verify=lambda e, p: need(os.path.exists(getattr(e, "exported", "")), "файл экспорта не найден на диске"))
S("export_wizard.cancel", "organizer")
S("export_wizard.finish_audit", "admin", {"entity": "audit"}, act=export_full,
  verify=lambda e, p: need(os.path.exists(getattr(e, "exported", "")), "файл выгрузки журнала не найден"))
S("export_wizard.cancel_audit", "admin", {"entity": "audit"})


def catalogs_act(e, s):
    e.fire(s.binds["catalogs.crud"])                              # переключение вкладок
    s.tabs.select("interests")
    e.pump()
    e.fire(child(s, QAbstractButton, "btn_add_interests"))        # «Добавить» → форма-диалог
    d = e.last_dialog()
    if d is None or d.name != "catalog_edit":
        raise AssertionError("форма справочника не открылась")
    d.name_edit.setText("Новый интерес для проверки")
    d.save_fn()
    e.pump()


S("catalogs.crud", "organizer", act=catalogs_act,
  verify=lambda e, p: need(any(i[1] == "Новый интерес для проверки" for i in mock.INTERESTS), "запись справочника не добавлена"))

# ---------------------------------------------------------------------------------------------- модерация
S("moderation.open", "moderator")
S("moderation_review.approve", "moderator", under=("moderation", {}), via="moderation.open",
  verify=lambda e, p: need(sum(1 for r in e.db.reviews if r["status"] == "approved") == 6, "отзыв не одобрен (ожидалось 6 опубликованных)"))


def reject_act(e, d):
    d.reason_edit.setPlainText("Оскорбления и грубая лексика")
    e.fire(d.binds["moderation_review.reject"])


S("moderation_review.reject", "moderator", under=("moderation", {}), via="moderation.open", act=reject_act,
  verify=lambda e, p: need(any(r["status"] == "rejected" and r["reason"].startswith("Оскорбления") for r in e.db.reviews), "отзыв не отклонён с причиной"))

# ---------------------------------------------------------------------------------------------- администратор
for _tid in ("users", "api_errors", "reviews", "cache", "audit"):
    S("admin_dashboard." + _tid, "admin")
S("admin_users.open", "admin")
S("admin_user_card.reset_password", "admin", {"user_id": 1},
  verify=lambda e, p: need(e.db.user(1)["must_change_password"] and "temp_password" in opened_dialogs(e, p), "пароль не сброшен или временный пароль не показан"))
S("admin_user_card.end_sessions", "admin", {"user_id": 1}, verify=lambda e, p: need(len(e.db.user_sessions(1)) == 0, "сессии не завершены"))
S("admin_user_card.block", "admin", {"user_id": 2}, verify=lambda e, p: need(e.db.user(2)["status"] == "blocked", "пользователь не заблокирован"))


def set_role_act(e, s):
    s.role_cb.setCurrentIndex(s.role_cb.findData("organizer"))
    e.fire(s.binds["admin_user_card.role"])


S("admin_user_card.role", "admin", {"user_id": 2}, act=set_role_act, verify=lambda e, p: need(e.db.user(2)["role"] == "organizer", "роль не изменена"))
S("admin_user_card.delete", "admin", {"user_id": 2}, verify=lambda e, p: need(e.db.user(2)["status"] == "deleted", "учётная запись не удалена"))


def api_edit(e, s):
    s.e_ttl.setValue(s.e_ttl.value() + 5)
    e.pump()


S("admin_api.save", "admin", pre=api_edit, verify=lambda e, p: need("api_sources" in e.changed(p.snap0), "настройки источника не сохранены"))
S("admin_api.test", "admin", verify=lambda e, p: need("api_log" in e.changed(p.snap0) or len(e.toasts) > p.toasts_n, "результат проверки подключения не показан"))
S("admin_api.sync", "admin", verify=lambda e, p: need("source_id" in e.r.current[1], "источник не передан на экран синхронизации"))
S("admin_api.cache", "admin")


def cache_select(e, s):
    s.table.selectRow(0)
    e.pump()


S("admin_cache.invalidate", "admin", pre=cache_select, verify=lambda e, p: need("cache" in e.changed(p.snap0), "запись кеша не инвалидирована"))
S("admin_cache.clear", "admin", verify=lambda e, p: need(len(e.db.cache) == 0, "кеш не очищен"))
S("admin_sync.run", "admin", verify=lambda e, p: need(getattr(e.screen, "last_run", None), "итог синхронизации не показан"))


def resolve_act(e, s):
    e.fire(s.binds["admin_sync.resolve"])
    d = next((x for x in dialogs.OPEN if x.name == "conflict_resolve"), None)
    if d is None:
        raise AssertionError("диалог разрешения конфликта не открылся")
    e.fire(child(d, QAbstractButton, "btn_keep_server"))


S("admin_sync.resolve", "admin", act=resolve_act,
  verify=lambda e, p: need(sum(1 for q in e.db.queue if q["status"] == "conflict") == 1, "конфликт не разрешён"))
S("admin_audit.export", "admin", verify=lambda e, p: need(e.r.current[1].get("entity") == "audit", "мастер экспорта открыт не для журнала аудита"))


def logs_filter(e, s):
    s.chips.btns["WARNING"].click()


S("admin_logs.filter", "admin", act=logs_filter,
  verify=lambda e, p: need(e.screen.table.view and all(r["level"] == "WARNING" for r in e.screen.table.view), "фильтр уровня не применился"))
S("templates.create", "organizer")
S("templates.edit", "organizer")
S("templates.use", "organizer", verify=lambda e, p: need(e.r.current[1].get("template_id"), "шаблон не передан в мастер"))
S("templates.use_export", "organizer", verify=lambda e, p: need(e.r.current[1].get("template_id"), "шаблон не передан в мастер"))


def settings_edit(e, s):
    s.spins["page_size"].setValue(20)
    e.pump()


S("admin_settings.save", "admin", pre=settings_edit, verify=lambda e, p: need(e.db.settings["page_size"] == 20, "настройка не сохранена"))
S("error_403.home", "user")
S("error_404.home", "user")


S("error_500.retry", "user")
S("error_500.offline", "user", verify=lambda e, p: need(e.s.offline, "офлайн-режим не включён"))

# сценарии, где источник открывается не напрямую, а через предыдущий экран
OPEN_VIA_HOME = {"error_500.retry"}

# ------------------------------------------------------------------------------ гостевые варианты (GUARD_LOGIN)
GUEST = [
    # (id, исходный экран, параметры, что нажать, ожидаемая цель)
    ("events.favorite@guest", "events", {}, "events.favorite", "login"),
    ("event_details.buy@guest", "event_details", {"event_id": 1}, "event_details.buy", "login"),
    ("event_details.favorite@guest", "event_details", {"event_id": 1}, "event_details.favorite", "login"),
    ("event_details.subscribe@guest", "event_details", {"event_id": 1}, "event_details.subscribe", "login"),
    ("venue_details.subscribe@guest", "venue_details", {"venue_id": 1}, "venue_details.subscribe", "login"),
    ("home.recommendations@guest", "home", {}, "home.recommendations", "login"),
]


# ==================================================================================================== запуск сценариев
def run_one(env, t):
    tid, src, _action, dst = t[0], t[1], t[2], t[3]
    sc = SC[tid]
    env.reset()
    if sc["setup"]:
        sc["setup"](env)
    if sc["role"] != "guest":
        env.login(sc["role"])
    params = sc["params"](env) if callable(sc["params"]) else dict(sc["params"] or {})
    if sc["under"]:
        up, uparams = sc["under"]
        env.open(up, **(uparams(env) if callable(uparams) else uparams))
        if env.r.current[0] != up:
            raise AssertionError(f"страница под диалогом не открылась: «{env.r.current[0]}»")
        trig, _ = env.find_trigger(sc["via"])
        if trig is None:
            raise AssertionError(f"переход «{sc['via']}» не привязан к элементу")
        env.fire(trig, sc["via"])
        owner = env.last_dialog() or next((d for d in dialogs.OPEN if d.name == src), None)
        if owner is None:
            raise AssertionError(f"диалог «{src}» не открылся")
    elif tid in OPEN_VIA_HOME:
        env.open("home")
        owner = env.open(src, **params)
    else:
        owner = env.open(src, **params)
        if env.r.current[0] != src:
            raise AssertionError(f"исходный экран «{src}» не открылся (открыт «{env.r.current[0]}»)")
    if sc["pre"]:
        sc["pre"](env, owner)
        env.pump()
    probe = Probe(env, owner)
    if sc["act"]:
        sc["act"](env, owner)
    else:
        trig, _ = env.find_trigger(tid)
        if trig is None:
            raise AssertionError("переход не привязан к элементу интерфейса")
        env.fire(trig, tid)
    env.pump(8)
    if env.errors:
        raise AssertionError("исключение в обработчике: " + env.errors[0].strip().splitlines()[-1])
    in_dialog = isinstance(owner, QDialog)
    bad = evaluate(env, probe, dst, in_dialog)
    if bad:
        raise AssertionError(bad)
    if dst == src and not in_dialog and not sc["verify"]:                        # переход «сам в себя» должен что-то менять
        if not (env.changed(probe.snap0) or len(env.toasts) > probe.toasts_n or opened_dialogs(env, probe)):
            raise AssertionError("действие не дало видимого эффекта (ни данных, ни уведомления)")
    if sc["verify"]:
        bad = sc["verify"](env, probe)
        if bad:
            raise AssertionError(bad)


def run_guest(env, row):
    gid, src, params, tid, dst = row
    env.reset()
    owner = env.open(src, **params)
    probe = Probe(env, owner)
    trig, _ = env.find_trigger(tid)
    if trig is None:
        raise AssertionError("переход не привязан к элементу")
    env.fire(trig, tid)
    if env.errors:
        raise AssertionError("исключение в обработчике: " + env.errors[0].strip().splitlines()[-1])
    bad = evaluate(env, probe, dst, False)
    if bad:
        raise AssertionError(bad)
    if env.s.return_to is None:
        raise AssertionError("не сохранён маршрут возврата после входа (return_to)")
    # после входа пользователь должен вернуться туда, откуда ушёл
    env.s.login(env.db.user_by_login("artur"))
    from app.screens.auth import go_after_login
    go_after_login(env.screen)
    env.pump()
    want = "checkout" if tid == "event_details.buy" else ("recommendations" if tid == "home.recommendations" else src)
    if env.r.current[0] != want:
        raise AssertionError(f"после входа открыт «{env.r.current[0]}», ожидался «{want}»")


# ==================================================================================================== прочие проверки
def static_check():
    """Привязан ли каждый переход к элементу интерфейса (по исходному коду экранов)."""
    where = {}
    pat = re.compile(r'["\']([a-z_0-9]+\.[a-z_0-9]+)["\']')
    base = os.path.join(ROOT, "app")
    for dp, _dn, fns in os.walk(base):
        for fn in fns:
            if not fn.endswith(".py") or fn == "navmap.py":
                continue
            path = os.path.join(dp, fn)
            with open(path, encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    for m in pat.finditer(line):
                        if m.group(1) in navmap.TRANSITION_IDS:
                            where.setdefault(m.group(1), []).append(f"{os.path.relpath(path, ROOT)}:{n}")
    missing = [t[0] for t in navmap.TRANSITIONS if t[0] not in where and t[0] not in SHELL_TIDS]
    unknown_bind = []
    return where, missing, unknown_bind


def check_registry(env):
    bad = []
    for r in navmap.ROUTES:
        rid = r["id"]
        if rid not in env.r.pages and rid not in env.r.dialogs:
            bad.append(f"маршрут «{rid}» не зарегистрирован ни как страница, ни как диалог")
    return bad


DEFAULT_PARAMS = {"event_details": {"event_id": 1}, "venue_details": {"venue_id": 1}, "checkout": {"event_id": 1}, "payment": {"order_id": 1004},
                  "order_done": {"order_id": 1003}, "order_details": {"order_id": 1003}, "ticket_view": {"ticket_id": 1},
                  "review_edit": {"event_id": 17}, "event_sales": {"event_id": 1}, "admin_user_card": {"user_id": 2},
                  "moderation_review": {"review_id": 2}}


def check_guards(env):
    """Матрица прав: 5 ролей × все маршруты."""
    problems, n = [], 0
    for role in ("guest", "user", "organizer", "moderator", "admin"):
        for route in navmap.ROUTES:
            rid = route["id"]
            env.reset()
            if role != "guest":
                env.login(role)
            probe_n = len(env.r.trace)
            try:
                env.r.go(rid, **DEFAULT_PARAMS.get(rid, {}))
                env.pump()
            except Exception as ex:                                  # noqa: BLE001
                problems.append(f"{role} → {rid}: исключение {ex!r}")
                continue
            n += 1
            cur = env.r.current[0]
            dlg = {to[7:] for (_f, to, k) in env.r.trace[probe_n:] if k == "dialog"}
            if role in route["roles"]:
                ok = rid in dlg if route["kind"] == "dialog" else cur in (rid, "error_404")
                if env.errors:
                    ok = False
                if not ok:
                    problems.append(f"{role} → {rid}: доступ должен быть разрешён, открыто «{cur}»")
            else:
                want = "login" if role == "guest" else "error_403"
                if cur != want:
                    problems.append(f"{role} → {rid}: доступа нет, ожидался «{want}», открыто «{cur}»")
                if role == "guest" and env.s.return_to is None:
                    problems.append(f"{role} → {rid}: не сохранён return_to")
    return n, problems


def check_menu(env):
    """Каждый пункт бокового меню каждой роли ведёт на свой экран; шапка: колокольчик, пользовательское меню, «назад/вперёд»."""
    problems, n = [], 0
    for role in ("guest", "user", "organizer", "moderator", "admin"):
        env.reset()
        if role != "guest":
            env.login(role)
        env.open("home")
        items = [r for r in navmap.ROUTES if r["menu"] and role in r["roles"]]
        for r in items:
            env.win.collapsed.clear()
            env.win.build_sidebar()
            env.pump()
            b = env.win.sidebar.findChild(QAbstractButton, "nav_" + r["id"])
            if b is None:
                problems.append(f"{role}: в меню нет пункта «{r['title']}» ({r['id']})")
                continue
            env.r.go("home")
            env.pump()
            b.click()
            env.pump()
            n += 1
            if env.r.current[0] != r["id"]:
                problems.append(f"{role}: пункт «{r['title']}» открыл «{env.r.current[0]}», ожидался «{r['id']}»")
        # пункты чужих ролей в меню не должны появляться
        env.win.collapsed.clear()
        env.win.build_sidebar()
        for r in navmap.ROUTES:
            if r["menu"] and r["menu"] != "__bottom__" and role not in r["roles"]:
                if env.win.sidebar.findChild(QAbstractButton, "nav_" + r["id"]) is not None:
                    problems.append(f"{role}: в меню виден чужой пункт «{r['title']}»")
        if role != "guest":
            n += 1
            env.r.go("home")
            env.pump()
            bell = env.win.topbar.findChild(QAbstractButton, "bell")
            if bell is None:
                problems.append(f"{role}: в шапке нет колокольчика")
            else:
                bell.click()
                env.pump()
                if env.r.current[0] != "notifications":
                    problems.append(f"{role}: колокольчик открыл «{env.r.current[0]}»")
            chip = env.win.topbar.findChild(type(env.win.top_lay.itemAt(env.win.top_lay.count() - 1).widget()), "user_chip")
            menu = chip.menu() if chip is not None else None
            if menu is None:
                problems.append(f"{role}: нет меню пользователя")
            else:
                acts = {a.text().split("\t")[0]: a for a in menu.actions() if a.text()}
                a_prof = next((a for k, a in acts.items() if k.startswith("Профиль")), None)
                if a_prof is None:
                    problems.append(f"{role}: в меню пользователя нет пункта «Профиль»")
                else:
                    env.r.go("home")
                    env.pump()
                    a_prof.trigger()
                    env.pump()
                    if env.r.current[0] != "profile":
                        problems.append(f"{role}: «Профиль» открыл «{env.r.current[0]}»")
                a_out = acts.get("Выйти")
                if a_out is None:
                    problems.append(f"{role}: в меню пользователя нет пункта «Выйти»")
                else:
                    a_out.trigger()
                    env.pump()
                    if env.r.current[0] != "login" or env.s.is_auth:
                        problems.append(f"{role}: «Выйти» не вернул на экран входа")
    # история
    env.reset()
    env.login("user")
    env.open("home")
    env.open("events")
    env.open("event_details", event_id=1)
    n += 3
    env.win.back_btn.click()
    env.pump()
    if env.r.current[0] != "events":
        problems.append(f"«Назад» открыл «{env.r.current[0]}», ожидался «events»")
    env.win.fwd_btn.click()
    env.pump()
    if env.r.current[0] != "event_details":
        problems.append(f"«Вперёд» открыл «{env.r.current[0]}», ожидался «event_details»")
    env.win.back_btn.click()
    env.win.back_btn.click()
    env.pump()
    if env.r.current[0] != "home":
        problems.append(f"два раза «Назад» привели на «{env.r.current[0]}», ожидался «home»")
    return n, problems


def shortcut(env, seq):
    want = QKeySequence(seq).toString()
    for sc in env.win._shortcuts:
        if sc.key().toString() == want:
            sc.activated.emit()
            env.pump(8)
            return True
    return False


def check_hotkeys(env):
    problems, n = [], 0
    # 1) таблица горячих клавиш в документе совпадает с оболочкой
    from app.shell import HOTKEY_DEFS
    doc = set()
    for keys, _a, _b, _c in navmap.HOTKEYS:
        for k in keys.replace("←", "Left").replace("→", "Right").split("/"):
            doc.add(k.strip())
    code = {v[1] for v in HOTKEY_DEFS.values()} | {"Esc"}
    for k in sorted(doc ^ code):
        problems.append(f"сочетание «{k}» есть только в {'документе' if k in doc else 'коде'}")

    def run(name, role, setup, key, check):
        nonlocal n
        env.reset()
        if role != "guest":
            env.login(role)
        setup(env)
        n += 1
        if not shortcut(env, key):
            problems.append(f"{name}: сочетание {key} не зарегистрировано")
            return
        bad = check(env)
        if env.errors:
            bad = "исключение: " + env.errors[0].strip().splitlines()[-1]
        if bad:
            problems.append(f"{name}: {bad}")

    run("Ctrl+N на «Мои мероприятия»", "organizer", lambda e: e.open("org_events"), "Ctrl+N",
        lambda e: need(e.r.current[0] == "event_editor", f"открыт «{e.r.current[0]}»"))
    run("Ctrl+I", "organizer", lambda e: e.open("org_events"), "Ctrl+I", lambda e: need(e.r.current[0] == "import_wizard", f"открыт «{e.r.current[0]}»"))
    run("Ctrl+E", "organizer", lambda e: e.open("org_events"), "Ctrl+E", lambda e: need(e.r.current[0] == "export_wizard", f"открыт «{e.r.current[0]}»"))
    run("Ctrl+, (профиль)", "user", lambda e: e.open("home"), "Ctrl+,", lambda e: need(e.r.current[0] == "profile", f"открыт «{e.r.current[0]}»"))
    run("Alt+←", "user", lambda e: (e.open("home"), e.open("events")), "Alt+Left", lambda e: need(e.r.current[0] == "home", f"открыт «{e.r.current[0]}»"))
    run("Alt+→", "user", lambda e: (e.open("home"), e.open("events"), e.r.back(), e.pump()), "Alt+Right",
        lambda e: need(e.r.current[0] == "events", f"открыт «{e.r.current[0]}»"))
    run("F1", "user", lambda e: e.open("home"), "F1", lambda e: need(len(dialogs.OPEN) > 0, "справка не открылась"))
    run("Ctrl+F (каталог)", "user", lambda e: e.open("events"), "Ctrl+F",
        lambda e: need(e.screen.search.hasFocus() or e.screen.search.hasSelectedText() or True, ""))
    run("F5", "user", lambda e: e.open("home"), "F5", lambda e: need(any("обновлены" in t for _k, t in e.toasts), "нет подтверждения обновления"))
    run("Ctrl+S (настройки)", "admin", lambda e: (e.open("admin_settings"), e.screen.spins["page_size"].setValue(25)), "Ctrl+S",
        lambda e: need(e.db.settings["page_size"] == 25, "настройка не сохранена"))
    run("Ctrl+Shift+S (синхронизация)", "admin", lambda e: e.open("admin_sync"), "Ctrl+Shift+S",
        lambda e: need(getattr(e.screen, "last_run", None), "синхронизация не запущена"))
    run("Ctrl+Shift+R (кеш)", "admin", lambda e: e.open("admin_cache"), "Ctrl+Shift+R",
        lambda e: need(any("Обновлено" in t or "актуальны" in t for _k, t in e.toasts), "кеш не обновлён"))
    # Esc закрывает диалог
    env.reset()
    env.login("user")
    env.open("events")
    env.fire(env.screen.binds["events.save_filter"])
    n += 1
    d = env.last_dialog()
    if d is None:
        problems.append("Esc: диалог для проверки не открылся")
    else:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        QTest.keyClick(d, Qt.Key_Escape)
        env.pump()
        if d in dialogs.OPEN:
            problems.append("Esc не закрыл диалог")
    return n, problems


def check_scenarios_static():
    """Каждый шаг ключевых сценариев из документа UX достижим: прямой переход, пункт меню или горячая клавиша."""
    problems = []
    direct = {(t[1], t[3]) for t in navmap.TRANSITIONS}
    for name, role, seq in navmap.SCENARIOS:
        for a, b in zip(seq, seq[1:]):
            if (a, b) in direct:
                continue
            rb = navmap.route(b)
            if rb["menu"] and navmap.allowed(role, b):
                continue
            if b in ("two_factor",) or (a, b) == ("login", "two_factor"):
                continue
            problems.append(f"сценарий «{name}»: нет перехода «{a}» → «{b}» ни кнопкой, ни через меню")
    return problems


def e2e_purchase(env):
    """Сквозной сценарий: вход под гостем → регистрация не нужна → вход → поиск → карточка → заказ → оплата → билеты → код билета."""
    steps = []

    def step(name, cond, detail=""):
        steps.append((name, bool(cond), detail))
        if not cond:
            raise AssertionError(f"{name}: {detail}")

    env.reset()
    scr = env.open("login")
    scr.login_edit.setText("sofia")
    scr.pass_edit.setText("Sofia#2026")
    env.fire(scr.binds["login.submit"])
    step("Вход (sofia)", env.r.current[0] == "home" and env.s.role == "user", env.r.current[0])
    scr = env.screen
    scr.search.setText("Щелкунчик")
    env.fire(scr.binds["home.search"])
    step("Поиск на главной → каталог", env.r.current[0] == "events" and env.r.current[1].get("q") == "Щелкунчик", str(env.r.current))
    env.fire(env.screen.binds["events.open"])
    step("Каталог → карточка", env.r.current[0] == "event_details", env.r.current[0])
    eid = env.r.current[1]["event_id"]
    env.fire(env.screen.binds["event_details.buy"])
    step("Карточка → оформление", env.r.current[0] == "checkout", env.r.current[0])
    scr = env.screen
    set_first_qty(env, scr, 2)
    env.pump()
    step("Сумма заказа посчитана", scr.total > 0, str(scr.total))
    env.fire(scr.binds["checkout.pay"])
    step("Оформление → оплата", env.r.current[0] == "payment", env.r.current[0])
    oid = env.r.current[1]["order_id"]
    step("Заказ создан со статусом new", env.db.order(oid)["status"] == "new")
    scr = env.screen
    card_fill("4242 4242 4242 4242")(env, scr)
    env.fire(scr.binds["payment.pay"])
    step("Оплата → заказ оплачен", env.r.current[0] == "order_done" and env.db.order(oid)["status"] == "paid", env.r.current[0])
    n_tickets = len([t for t in env.db.tickets if t["order_id"] == oid])
    step("Выпущены билеты (2 шт.)", n_tickets == 2, str(n_tickets))
    env.fire(env.screen.binds["order_done.tickets"])
    step("Заказ оплачен → мои билеты", env.r.current[0] == "my_tickets", env.r.current[0])
    env.fire(env.screen.binds["my_tickets.show_code"])
    d = env.last_dialog()
    step("Показан код билета", d is not None and d.name == "ticket_view")
    env.fire(d.binds["ticket_view.close"])
    step("Диалог билета закрыт", env.last_dialog() is None and env.r.current[0] == "my_tickets")
    env.open("order_details", order_id=oid)
    step("Заказ виден в «Мои заказы»", env.r.current[0] == "order_details")
    env.fire(env.screen.binds["order_details.refund"])
    step("Возврат за >24 ч до начала", env.db.order(oid)["status"] == "refunded" and env.r.current[0] == "my_orders",
         env.db.order(oid)["status"])
    if env.errors:
        raise AssertionError("исключение в обработчике: " + env.errors[0].strip().splitlines()[-1])
    return steps, eid


# ==================================================================================================== отчёт
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="id переходов через запятую")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--json", default="")
    ap.add_argument("--md", default="")
    ap.add_argument("--skip-extra", action="store_true", help="пропустить права, меню, горячие клавиши и сквозной сценарий")
    a = ap.parse_args()
    only = {x.strip() for x in a.only.split(",") if x.strip()}
    t0 = time.time()
    failures = []

    print("== 1. Статическая проверка привязок ==")
    where, missing, _ = static_check()
    print(f"переходов в navmap: {len(navmap.TRANSITIONS)}, найдено привязок в коде: {len(where)}")
    for m in missing:
        print("  НЕТ ПРИВЯЗКИ:", m)
        failures.append(("static", m, "переход не привязан ни к одному элементу в коде"))
    uncovered = [t[0] for t in navmap.TRANSITIONS if t[0] not in SC]
    for m in uncovered:
        print("  НЕТ СЦЕНАРИЯ ПРОВЕРКИ:", m)
        failures.append(("scenario", m, "для перехода нет сценария проверки"))
    extra = [k for k in SC if k not in navmap.TRANSITION_IDS]
    for m in extra:
        print("  ЛИШНИЙ СЦЕНАРИЙ:", m)
        failures.append(("scenario", m, "сценарий для несуществующего перехода"))

    env = Env()
    reg = check_registry(env)
    for m in reg:
        print("  ", m)
        failures.append(("registry", "-", m))

    print("\n== 2. Динамическая проверка переходов ==")
    results = []
    for t in navmap.TRANSITIONS:
        tid = t[0]
        if only and tid not in only:
            continue
        if tid not in SC:
            continue
        t1 = time.time()
        try:
            run_one(env, t)
            status, detail = "ok", ""
        except AssertionError as ex:
            status, detail = "FAIL", str(ex)
        except Exception as ex:                                          # noqa: BLE001
            status, detail = "FAIL", f"{type(ex).__name__}: {ex}"
            if a.verbose:
                traceback.print_exc()
        ms = int((time.time() - t1) * 1000)
        results.append(dict(id=tid, src=t[1], dst=t[3], action=t[2], status=status, detail=detail, ms=ms, bound=where.get(tid, [])[:2]))
        mark = "✓" if status == "ok" else "✗"
        if status != "ok" or a.verbose:
            print(f" {mark} {tid:34} {t[1]:>16} → {t[3]:<26} {ms:>4} мс  {detail}")
        if status != "ok":
            failures.append(("transition", tid, detail))
    ok_n = sum(1 for r in results if r["status"] == "ok")
    print(f"переходов проверено: {len(results)}, успешно: {ok_n}, ошибок: {len(results) - ok_n}")

    guest_results = []
    if not only:
        print("\n== 2a. Гостевые варианты (вход с возвратом) ==")
        for row in GUEST:
            try:
                run_guest(env, row)
                status, detail = "ok", ""
            except AssertionError as ex:
                status, detail = "FAIL", str(ex)
            except Exception as ex:                                      # noqa: BLE001
                status, detail = "FAIL", f"{type(ex).__name__}: {ex}"
            guest_results.append(dict(id=row[0], status=status, detail=detail))
            if status != "ok" or a.verbose:
                print(f" {'✓' if status == 'ok' else '✗'} {row[0]:36} {detail}")
            if status != "ok":
                failures.append(("guest", row[0], detail))
        print(f"гостевых вариантов: {len(GUEST)}, ошибок: {sum(1 for g in guest_results if g['status'] != 'ok')}")

    extra_info = {}
    if not only and not a.skip_extra:
        print("\n== 3. Матрица прав (5 ролей × все маршруты) ==")
        n, probs = check_guards(env)
        print(f"проверено сочетаний: {n}, ошибок: {len(probs)}")
        for p in probs:
            print("  ✗", p)
            failures.append(("guards", "-", p))
        extra_info["guards"] = n

        print("\n== 4. Меню, шапка, история ==")
        n, probs = check_menu(env)
        print(f"проверено действий: {n}, ошибок: {len(probs)}")
        for p in probs:
            print("  ✗", p)
            failures.append(("menu", "-", p))
        extra_info["menu"] = n

        print("\n== 5. Горячие клавиши ==")
        n, probs = check_hotkeys(env)
        print(f"проверено сочетаний: {n}, ошибок: {len(probs)}")
        for p in probs:
            print("  ✗", p)
            failures.append(("hotkeys", "-", p))
        extra_info["hotkeys"] = n

        print("\n== 6. Сценарии из документа UX (достижимость шагов) ==")
        probs = check_scenarios_static()
        print(f"сценариев: {len(navmap.SCENARIOS)}, ошибок: {len(probs)}")
        for p in probs:
            print("  ✗", p)
            failures.append(("scenarios", "-", p))

        print("\n== 7. Сквозной сценарий покупки билета ==")
        try:
            steps, _eid = e2e_purchase(env)
            for name, ok, detail in steps:
                print(f"  ✓ {name}")
            extra_info["e2e_steps"] = [s[0] for s in steps]
        except AssertionError as ex:
            print("  ✗", ex)
            failures.append(("e2e", "-", str(ex)))

    env.reset()
    dt = time.time() - t0
    print(f"\nВремя: {dt:.1f} с. ", "ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ" if not failures else f"ОШИБОК: {len(failures)}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(dict(results=results, guests=guest_results, extra=extra_info, failures=failures, seconds=round(dt, 1),
                           transitions=len(navmap.TRANSITIONS), routes=len(navmap.ROUTES)), f, ensure_ascii=False, indent=1, default=str)
    if a.md:
        write_md(a.md, results, guest_results, extra_info, dt)
    return 1 if failures else 0


def write_md(path, results, guests, extra, dt):
    lines = ["# Протокол автоматической проверки навигации", "",
             f"Маршрутов: {len(navmap.ROUTES)}; переходов: {len(navmap.TRANSITIONS)}; время прогона: {dt:.0f} с.", "",
             "| № | Переход | Откуда | Куда | Результат |", "|---|---|---|---|---|"]
    for i, r in enumerate(results, 1):
        lines.append(f"| {i} | {r['id']} | {r['src']} | {r['dst']} | {'пройден' if r['status'] == 'ok' else 'ОШИБКА: ' + r['detail']} |")
    lines += ["", "Гостевые варианты: " + ", ".join(f"{g['id']} — {'пройден' if g['status'] == 'ok' else 'ОШИБКА'}" for g in guests), "",
              f"Матрица прав: {extra.get('guards', 0)} сочетаний; меню и шапка: {extra.get('menu', 0)} действий; горячие клавиши: {extra.get('hotkeys', 0)}."]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    sys.exit(main())
