# -*- coding: utf-8 -*-
"""F33 Дашборд · F34 Пользователи · F35 Карточка пользователя · F42 Настройки системы"""
from datetime import datetime, timedelta

from PySide6.QtWidgets import QApplication, QSpinBox

from .. import fmt, mock
from ..i18n import role_name
from ..registry import page
from ..screen import Redirect, Screen
from ..widgets.basic import (STRETCH, Avatar, ChipGroup, Field, PageBar, Switch, badge, btn, card, card_grid, col, empty_state, hsep, kpi,
                             lbl, note, paginate, row, search_edit, status_text)
from ..widgets.charts import LineChart
from ..widgets.dialogs import Dialog, ask, ask3
from ..widgets.table import Col, DataTable
from .common import TwoCol, combo
from .social import cell

ROLE_BADGE = {"user": "neutral", "organizer": "success", "moderator": "info", "admin": "accent"}
ACTION_BADGE = {"INSERT": "success", "UPDATE": "info", "DELETE": "error", "UPSERT": "info", "IMPORT": "accent", "EXPORT": "accent"}
ROLES_ORDER = ["user", "organizer", "moderator", "admin"]


def role_badge(role):
    return role_name(role), ROLE_BADGE.get(role, "neutral")


def audit_rows(db, limit=None):
    rows = [dict(a) for a in db.audit]
    return rows[:limit] if limit else rows


# ================================================================ F33 Дашборд
@page("admin_dashboard")
class DashboardScreen(Screen):
    def build(self):
        db = self.db
        d = db.dashboard()
        users = [u for u in db.users if u["status"] != "deleted"]
        blocked = len([u for u in users if u["status"] == "blocked"])
        total24 = len([x for x in db.api_log if x["ts"] >= mock.NOW - timedelta(days=1)])
        stale = len([c for c in db.cache if c["status"] in ("stale", "invalidated")])
        cerr = len([c for c in db.cache if c["status"] == "error"])
        audit24 = len([a for a in db.audit if a["ts"] >= mock.NOW - timedelta(days=1)])
        refresh = btn("Обновить", "secondary", icon="refresh", on=self.on_refresh, shortcut_hint="F5")
        refresh.setObjectName("btn_dash_refresh")
        self.header("Дашборд", f"Сводка за последние 24 часа · обновлено в {fmt.t(datetime.now())}", refresh)

        tiles = [kpi("Пользователи", len(users), f"заблокировано: {blocked}", clickable=True, icon="group"),
                 kpi("Ошибки API за 24 ч", d["api_errors"], f"из {total24} запросов", clickable=True, icon="cloud",
                     kind="error" if d["api_errors"] else None),
                 kpi("Отзывы на проверке", d["reviews_pending"], "ждут модератора", clickable=True, icon="shield",
                     kind="warning" if d["reviews_pending"] else None),
                 kpi("Кеш внешних API", d["cache_entries"], f"устарело: {stale}, ошибок: {cerr}", clickable=True, icon="database"),
                 kpi("Журнал аудита", audit24, "записей за 24 ч", clickable=True, icon="lock")]
        for t, (tid, rid) in zip(tiles, [("admin_dashboard.users", "admin_users"), ("admin_dashboard.api_errors", "admin_api"),
                                         ("admin_dashboard.reviews", "moderation"), ("admin_dashboard.cache", "admin_cache"),
                                         ("admin_dashboard.audit", "admin_audit")]):
            t.setObjectName("tile_" + tid.split(".")[1])
            self.link(tid, t, rid)
        self.add(card_grid(tiles, min_w=170, gap=12, max_cols=5))
        self.add(card_grid([kpi("Мероприятий в афише", d["events"], "опубликовано", icon="calendar"),
                            kpi("Заказов за сутки", d["orders_day"], "включая ожидающие оплаты", icon="receipt"),
                            kpi("Выручка", fmt.money(d["revenue"]), "оплаченные заказы", icon="chart"),
                            kpi("Ошибки импорта", d["import_failed"], "за 7 дней", icon="upload", kind="warning")], min_w=170, gap=12, max_cols=4))

        series = db.api_series()
        labels = [fmt.t(mock.NOW - timedelta(hours=2 * (11 - i))).split(":")[0] + ":00" for i in range(12)]
        chart = card(lbl("Запросы к внешним API", "h3"), lbl("Интервалы по 2 часа; ошибки — ответы 4xx/5xx и таймауты.", "small"),
                     LineChart([("Запросы", [r for r, _ in series], "button"), ("Ошибки", [e for _, e in series], "error")], labels, height=230),
                     margins=18, spacing=6)
        self.add(TwoCol(chart, self.services_card(), right_w=360))

        recent = DataTable([Col("ts", "Время", 140, fmt=fmt.dt), Col("user", "Пользователь", 130),
                            Col("action", "Действие", 120, badge=lambda a: (a, ACTION_BADGE.get(a, "neutral"))),
                            Col("entity", "Сущность", 150), Col("entity_id", "ID", 70, "r"), Col("after", "Изменение", 0)], multi_sort=False)
        recent.set_rows(audit_rows(db, 6))
        more = btn("Весь журнал аудита", "link", on=lambda: self.go("admin_audit"))
        more.setObjectName("btn_dash_audit")
        self.bind("admin_dashboard.audit", more)
        self.add(card(row(lbl("Последние действия", "h3"), STRETCH, more), recent, margins=18, spacing=8))
        self.stretch()

    def services_card(self):
        db = self.db
        rows = [row(lbl("PostgreSQL 16 · схема afisha", None), STRETCH, badge("Работает · 3 мс", "success"), spacing=8)]
        for s in db.api_sources:
            text, kind = {"ok": ("Работает", "success"), "error": ("Ошибка", "error"), "disabled": ("Отключён", "neutral")}.get(s["status"], (s["status"], "neutral"))
            rows.append(row(lbl(s["name"].split(" (")[0], None), STRETCH, badge(text, kind), spacing=8))
        q = db.queue
        pend, conf, fail = (len([x for x in q if x["status"] == k]) for k in ("pending", "conflict", "failed"))
        rows.append(hsep())
        rows.append(lbl("Очередь синхронизации", None))
        rows.append(row(badge(f"ожидает: {pend}", "warning") if pend else badge("пуста", "success"),
                        badge(f"конфликтов: {conf}", "error") if conf else None,
                        badge(f"ошибок: {fail}", "error") if fail else None, STRETCH, spacing=6))
        rows.append(row(lbl("Синхронизация", None), STRETCH, lbl(fmt.dt(mock.LAST_SYNC), "muted"), spacing=8))
        rows.append(row(lbl("Резервная копия", None), STRETCH, lbl(fmt.dt(mock.NOW.replace(hour=3, minute=0)), "muted"), spacing=8))
        return card(lbl("Состояние сервисов", "h3"), *rows, margins=18, spacing=10)


# ================================================================ F34 Пользователи
ROLE_FILTERS = [("all", "Все роли")] + [(r, role_name(r)) for r in ROLES_ORDER]
STATUS_FILTERS = [("all", "Любой статус"), ("active", "Активные"), ("blocked", "Заблокированные"), ("deleted", "Удалённые")]


@page("admin_users")
class UsersScreen(Screen):
    def build(self):
        self.role_f = getattr(self, "role_f", "all")
        self.status_f = getattr(self, "status_f", "all")
        self.header("Пользователи", "Учётные записи, роли и статусы. Откройте карточку, чтобы сбросить пароль, завершить сессии или заблокировать доступ.")
        self.search = search_edit("Поиск по логину, имени или e-mail…")
        self.search.setObjectName("users_search")
        self.search.setFixedWidth(340)
        self.search.setText(getattr(self, "_q", ""))
        self.roles = ChipGroup(ROLE_FILTERS, multi=False, selected=[self.role_f])
        self.stats = ChipGroup(STATUS_FILTERS, multi=False, selected=[self.status_f])
        self.add(row((col(self.roles, self.stats, spacing=8), 1), self.search, spacing=12))
        self.table_host = col(spacing=8)
        self.add(self.table_host)
        self.pager = PageBar(0, self.db.settings["page_size"])
        self.pager.page_changed.connect(lambda _: self.fill())
        self.add(self.pager)
        self.search.textChanged.connect(lambda *_: self.reset_page())
        self.roles.changed.connect(lambda: self.reset_page())
        self.stats.changed.connect(lambda: self.reset_page())
        self.fill()
        self.stretch()

    def reset_page(self):
        self.pager.page = 1
        self.fill()

    def filtered(self):
        q = self.search.text().strip().lower()
        self.role_f = (self.roles.selected or ["all"])[0]
        self.status_f = (self.stats.selected or ["all"])[0]
        res = []
        for u in self.db.users:
            if self.role_f != "all" and u["role"] != self.role_f:
                continue
            if self.status_f != "all" and u["status"] != self.status_f:
                continue
            if self.status_f == "all" and u["status"] == "deleted":
                continue
            if q and q not in (u["login"] + u["full_name"] + u["email"]).lower():
                continue
            res.append(u)
        return res

    def fill(self):
        lay = self.table_host.layout()
        while lay.count():
            w = lay.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        rows = self.filtered()
        self.pager.set_total(len(rows))
        if not rows:
            lay.addWidget(empty_state("Пользователи не найдены", "Измените фильтры или строку поиска.", "search"))
            return
        t = DataTable([Col("id", "ID", 50, "r"), Col("login", "Логин", 100), Col("full_name", "ФИО", 0), Col("email", "E-mail", 0),
                       Col("role", "Роль", 160, badge=role_badge, sort=lambda v: ROLES_ORDER.index(v) if v in ROLES_ORDER else 9),
                       Col("status", "Статус", 144, badge=lambda s: status_text("user", s)),
                       Col("last_login", "Последний вход", 140, fmt=fmt.dt), Col("twofa", "2FA", 52, "c", fmt=lambda v: "да" if v else "—")],
                      activate="double", multi_sort=True, min_stretch=150)
        t.set_rows(paginate(rows, self.pager.page, self.pager.size))
        t.row_activated.connect(lambda r: self.go("admin_user_card", user_id=r["id"]))
        self.bind("admin_users.open", t)
        self.table = t
        lay.addWidget(t)
        lay.addWidget(lbl("Двойной щелчок по строке открывает карточку. Правая кнопка мыши — экспорт выделенных строк в CSV.", "small"))

    def on_refresh(self):
        self._q = self.search.text()
        self.rebuild()


# ================================================================ F35 Карточка пользователя
@page("admin_user_card")
class UserCardScreen(Screen):
    def build(self):
        db = self.db
        u = db.user(self.params.get("user_id", 0)) if self.params.get("user_id") else None
        if u is None:
            raise Redirect("error_404")
        self.u = u
        me = u["id"] == self.s.uid
        st = db.user_stats(u["id"])
        self.header(u["full_name"], f"Управление учётной записью и доступом · ID {u['id']}")
        # --- профиль
        city = db.city(u["city_id"])
        sess = db.user_sessions(u["id"])
        facts = [("Город", city), ("Регистрация", fmt.d(u["created_at"])), ("Последний вход", fmt.dt(u["last_login"])),
                 ("Заказов", f"{st['orders']} (оплачено на {fmt.money(st['spent'])})"), ("Отзывов", str(st["reviews"])),
                 ("Подписок / избранного", f"{st['subs']} / {st['favs']}")]
        if u["organizer_id"]:
            facts.append(("Мероприятий организатора", f"{st['events']} ({db.organizer(u['organizer_id'])})"))
        grid = col(*[row((lbl(k, "small"), 1), (lbl(v), 2), spacing=8) for k, v in facts], spacing=6)
        badges = row(badge(*role_badge(u["role"])), badge(*status_text("user", u["status"])),
                     badge("2FA включена", "success") if u["twofa"] else badge("2FA выключена", "neutral"),
                     badge("Нужно сменить пароль", "warning") if u["must_change_password"] else None, STRETCH, spacing=8)
        profile = card(row(Avatar(u["full_name"], 56), (col(lbl(u["login"], "h2"), lbl(u["email"], "muted"), spacing=2), 1), spacing=14),
                       badges, hsep(), grid, margins=18, spacing=12)
        # --- сессии и действия
        t = DataTable([Col("device", "Устройство", 0), Col("ip", "IP-адрес", 120), Col("started", "Начало", 140, fmt=fmt.dt),
                       Col("current", "Статус", 150, badge=lambda c: ("Это устройство", "success") if c and me else ("Активна", "neutral"))],
                      multi_sort=False, min_stretch=130)
        t.set_rows(sess)
        sessions = card(row(lbl("Активные сессии", "h3"), STRETCH, lbl(str(len(sess)), "muted")),
                        t if sess else lbl("Активных сессий нет.", "muted"), margins=18, spacing=8)
        log = DataTable([Col("ts", "Время", 140, fmt=fmt.dt), Col("action", "Действие", 110, badge=lambda a: (a, ACTION_BADGE.get(a, "neutral"))),
                         Col("entity", "Сущность", 130), Col("after", "Изменение", 0)], multi_sort=False, min_stretch=130)
        rows = db.user_log(u["id"])
        log.set_rows(rows)
        actions = card(lbl("Последние действия пользователя", "h3"), log if rows else lbl("Действий пока нет.", "muted"), margins=18, spacing=8)
        left = col(profile, sessions, actions, spacing=14)
        self.add(TwoCol(left, self.admin_panel(u, me, sess), right_w=340))
        self.stretch()

    def admin_panel(self, u, me, sess):
        reset = btn("Сбросить пароль", "secondary", icon="key", on=self.reset_password, enabled=not me)
        reset.setObjectName("btn_reset_password")
        end = btn("Завершить сессии", "secondary", icon="logout", on=self.end_sessions, enabled=any(not (s["current"] and me) for s in sess))
        end.setObjectName("btn_end_sessions")
        blocked = u["status"] == "blocked"
        block = btn("Разблокировать" if blocked else "Заблокировать", "secondary", icon="block", on=self.toggle_block, enabled=not me and u["status"] != "deleted")
        block.setObjectName("btn_block")
        delete = btn("Удалить учётную запись", "danger", icon="delete", on=self.delete_user, enabled=not me and u["status"] != "deleted")
        delete.setObjectName("btn_delete_user")
        self.bind("admin_user_card.reset_password", reset)
        self.bind("admin_user_card.end_sessions", end)
        self.bind("admin_user_card.block", block)
        self.bind("admin_user_card.delete", delete)
        self.role_cb = combo([(r, role_name(r)) for r in ROLES_ORDER], u["role"])
        self.role_cb.setObjectName("role_select")
        self.role_cb.setEnabled(not me and u["status"] != "deleted")
        set_role = btn("Сменить роль", "secondary", on=self.change_role, enabled=not me and u["status"] != "deleted")
        set_role.setObjectName("btn_set_role")
        self.bind("admin_user_card.role", set_role)
        items = [lbl("Действия администратора", "h3"), reset, end, block, hsep(), Field("Роль", self.role_cb), set_role, hsep(), delete]
        if me:
            items.append(note("Это ваша учётная запись: блокировка, удаление, смена роли и сброс пароля недоступны. Пароль меняется в профиле.", "info"))
        items.append(lbl("Каждое действие записывается в неизменяемый журнал аудита.", "small", wrap=True))
        return card(*items, margins=18, spacing=10)

    # ---- действия
    def reset_password(self):
        u = self.u

        def do():
            if not self.ctx.need_online("Сброс пароля"):
                return
            tmp = self.db.reset_password(u["id"], self.s.user)
            self.show_temp_password(tmp)
            self.on_refresh()
        ask(self, "Сбросить пароль?", f"Пользователь «{u['login']}» будет разлогинен на всех устройствах. При следующем входе он обязан задать новый пароль. "
                                       "Временный пароль будет показан один раз.", ok="Сбросить пароль", danger=True, on_yes=do)

    def show_temp_password(self, tmp):
        d = Dialog(self.ctx.shell, "Временный пароль", f"Передайте его пользователю «{self.u['login']}» безопасным способом.", width=480, name="temp_password")
        pw = lbl(tmp, "mono", selectable=True)
        pw.setObjectName("temp_password_value")
        pw.setStyleSheet("font-size: 20px; padding: 12px;")
        copy = btn("Скопировать", "secondary", icon="save", on=lambda: (QApplication.clipboard().setText(tmp), self.ctx.info("Пароль скопирован в буфер обмена.", timeout=2)))
        copy.setObjectName("btn_copy_password")
        d.add(card(pw, margins=4), note("Пароль показывается один раз и нигде не сохраняется в открытом виде (в БД — только хэш Argon2id).", "warning"))
        done = btn("Готово", on=d.accept)
        done.setObjectName("btn_temp_done")
        d.buttons(copy, done)
        d.show_modal()
        return d

    def end_sessions(self):
        n = self.db.end_sessions(self.u["id"], keep_current=self.u["id"] == self.s.uid)
        self.ctx.ok(f"Завершено сессий: {n}. Пользователю потребуется войти заново.", timeout=4)
        self.db.audit_add(self.s.user["login"], "UPDATE", "user_session", self.u["id"], "revoked_at=NULL", f"revoked_at=now() ({n})")
        self.on_refresh()

    def toggle_block(self):
        u = self.u
        blocking = u["status"] != "blocked"

        def do():
            if not self.ctx.need_online("Изменение статуса"):
                return
            self.db.set_user_status(u["id"], "blocked" if blocking else "active", self.s.user)
            (self.ctx.warn if blocking else self.ctx.ok)(f"Пользователь «{u['login']}» " + ("заблокирован: вход невозможен, сессии завершены." if blocking else "разблокирован."))
            self.on_refresh()
        if blocking:
            ask(self, "Заблокировать пользователя?", f"«{u['login']}» не сможет войти, активные сессии завершатся. Данные сохраняются.",
                ok="Заблокировать", danger=True, on_yes=do)
        else:
            ask(self, "Разблокировать пользователя?", f"«{u['login']}» снова сможет входить в приложение.", ok="Разблокировать", on_yes=do)

    def change_role(self):
        u, role = self.u, self.role_cb.currentData()
        if role == u["role"]:
            self.ctx.info("Роль не изменилась.", timeout=2)
            return

        def do():
            if not self.ctx.need_online("Смена роли"):
                return
            self.db.set_role(u["id"], role, self.s.user)
            self.ctx.ok(f"Роль пользователя «{u['login']}»: {role_name(role)}.")
            self.on_refresh()
        ask(self, "Сменить роль?", f"«{u['login']}»: {role_name(u['role'])} → {role_name(role)}. Права изменятся при следующем входе.", ok="Сменить", on_yes=do)

    def delete_user(self):
        u = self.u

        def do():
            if not self.ctx.need_online("Удаление"):
                return
            self.db.set_user_status(u["id"], "deleted", self.s.user)
            self.ctx.ok(f"Учётная запись «{u['login']}» удалена (мягкое удаление: заказы и отзывы сохраняются).")
            self.go("admin_users")
        ask(self, "Удалить учётную запись?", f"«{u['login']}» не сможет войти. Заказы, билеты и отзывы сохраняются для отчётности, "
                                              "а персональные данные скрываются.", ok="Удалить", danger=True, on_yes=do)


# ================================================================ F42 Настройки системы
SPEC = [
    ("Заказы и возвраты", [
        ("reserve_minutes", "Резерв билетов при оформлении, мин", 5, 60, "Через это время неоплаченный заказ отменяется, билеты возвращаются в продажу."),
        ("refund_hours", "Возврат возможен не позднее чем за, ч", 0, 168, "Часов до начала мероприятия. 0 — возврат до начала.")]),
    ("Рекомендации и кеш внешних API", [
        ("reco_ttl_min", "Срок жизни рекомендаций, мин", 5, 1440, "Подборка пересчитывается по истечении срока или при изменении интересов."),
        ("cache_ttl_min", "Срок жизни кеша API по умолчанию, мин", 5, 43200, "Используется, если у источника не задан собственный TTL.")]),
    ("Безопасность входа", [
        ("max_attempts", "Неудачных попыток входа до блокировки", 3, 10, "Счётчик сбрасывается после успешного входа."),
        ("lockout_min", "Длительность блокировки входа, мин", 5, 120, "Блокируется вход для логина с неудачными попытками.")]),
    ("Журналы и интерфейс", [
        ("audit_keep_days", "Хранить журнал аудита, дней", 30, 3650, "Записи старше срока удаляются фоновой задачей; журнал можно заранее выгрузить в файл."),
        ("page_size", "Строк в списках на странице", 6, 50, "Каталог, пользователи, журналы.")]),
]
SWITCHES = [("notify_new_event", "Новые мероприятия", "Включено по умолчанию у новых пользователей"),
            ("notify_orders", "Заказы и билеты", "Оплата, истечение резерва, возврат"),
            ("notify_reviews", "Отзывы", "Решения модератора"),
            ("notify_system", "Системные сообщения", "Технические работы, изменения правил")]


@page("admin_settings")
class SettingsScreen(Screen):
    def build(self):
        self.dirty = False
        self.spins, self.sws = {}, {}
        self.b_save = btn("Сохранить", icon="save", on=self.save, shortcut_hint="Ctrl+S", enabled=False)
        self.b_save.setObjectName("btn_settings_save")
        self.bind("admin_settings.save", self.b_save)
        self.b_reset = btn("Значения по умолчанию", "secondary", icon="undo", on=self.reset_defaults)
        self.b_reset.setObjectName("btn_settings_reset")
        self.header("Настройки системы", "Параметры действуют для всех пользователей. Изменения записываются в журнал аудита.", self.b_reset, self.b_save)
        self.flag = note("Есть несохранённые изменения. Нажмите «Сохранить» (Ctrl+S) или откажитесь от них при выходе.", "warning")
        self.flag.setVisible(False)
        self.add(self.flag)
        cards = []
        for title, items in SPEC:
            rows = []
            for key, name, lo, hi, hint in items:
                sp = QSpinBox()
                sp.setRange(lo, hi)
                sp.setValue(int(self.db.settings[key]))
                sp.setFixedWidth(120)
                sp.setObjectName("set_" + key)
                sp.valueChanged.connect(lambda *_: self.mark_dirty())
                self.spins[key] = sp
                rows.append(row((col(lbl(name, "h3", wrap=True), lbl(f"{hint} Допустимо: {lo}–{hi}.", "small", wrap=True), spacing=0), 1), sp, spacing=16))
                rows.append(hsep())
            rows.pop()
            cards.append(card(lbl(title, "h3"), *rows, margins=18, spacing=12))
        sw_rows = []
        for key, name, desc in SWITCHES:
            sw = Switch(bool(self.db.settings[key]), on_change=lambda *_: self.mark_dirty())
            sw.setObjectName("set_" + key)
            self.sws[key] = sw
            sw_rows += [row((col(lbl(name, "h3"), lbl(desc, "small"), spacing=0), 1), sw, spacing=12), hsep()]
        sw_rows.pop()
        cards.append(card(lbl("Уведомления по умолчанию для новых пользователей", "h3"), *sw_rows, margins=18, spacing=12))
        cards.append(card(lbl("Безопасность администратора", "h3"),
                          lbl("Двухфакторная проверка обязательна для роли «Администратор» и отключить её нельзя. Пароли хранятся только как хэши Argon2id.", "muted", wrap=True),
                          lbl("Ключи внешних API шифруются в БД (pgcrypto) и показываются в интерфейсе в маскированном виде.", "muted", wrap=True), margins=18, spacing=8))
        self.add(card_grid(cards, min_w=460, gap=14, max_cols=2))
        self.stretch()

    def values(self):
        v = {k: sp.value() for k, sp in self.spins.items()}
        v.update({k: sw.isChecked() for k, sw in self.sws.items()})
        return v

    def mark_dirty(self):
        cur = self.values()
        self.dirty = any(self.db.settings.get(k) != v for k, v in cur.items())
        self.b_save.setEnabled(self.dirty)
        self.flag.setVisible(self.dirty)

    def reset_defaults(self):
        for k, sp in self.spins.items():
            sp.setValue(int(mock.SETTINGS_DEFAULT[k]))
        for k, sw in self.sws.items():
            sw.setChecked(bool(mock.SETTINGS_DEFAULT[k]))
        self.ctx.info("Подставлены значения по умолчанию. Чтобы применить их, нажмите «Сохранить».", timeout=4)

    def save(self):
        if not self.dirty:
            self.ctx.info("Изменений нет.", timeout=2)
            return True
        if not self.ctx.need_online("Сохранение настроек"):
            return True
        changed = self.db.save_settings(self.values(), self.s.user)
        self.dirty = False
        self.b_save.setEnabled(False)
        self.flag.setVisible(False)
        self.ctx.ok(f"Настройки сохранены. Изменено параметров: {len(changed)}.")
        return True

    def guard_leave(self, proceed):
        if not self.dirty:
            return False

        def discard():
            self.dirty = False
            proceed()

        def save_then_go():
            self.save()
            if not self.dirty:
                proceed()
        ask3(self, "Сохранить изменения?", "В настройках есть несохранённые изменения. Сохранить их перед выходом?", on_save=save_then_go, on_discard=discard)
        return True
