# -*- coding: utf-8 -*-
"""
Оболочка приложения (главное окно): боковое меню по ролям, шапка с поиском/уведомлениями/пользователем,
хлебные крошки и кнопки истории, баннер офлайн-режима, строка состояния, горячие клавиши, темы и язык.
Экраны подставляются в центральную область маршрутизатором.
"""
from PySide6.QtCore import QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu, QScrollArea,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from . import navmap, theme
from .i18n import role_name, set_lang, tr
from .screen import Redirect, clear_layout
from .widgets.basic import STRETCH, Avatar, btn, col, hsep, icon_btn, lbl, row, search_edit
from .widgets.dialogs import Dialog
from .widgets.table import Col, DataTable
from .widgets.toast import ToastHost

# действие -> (подпись, сочетание по умолчанию, настраиваемое)
HOTKEY_DEFS = {
    "search": ("Поиск: фокус в строку поиска", "Ctrl+F", True),
    "save": ("Сохранить форму", "Ctrl+S", True),
    "new": ("Создать запись", "Ctrl+N", True),
    "import": ("Открыть мастер импорта", "Ctrl+I", True),
    "export": ("Открыть мастер экспорта", "Ctrl+E", True),
    "refresh": ("Обновить данные экрана", "F5", True),
    "cache": ("Обновить / инвалидировать кеш API", "Ctrl+Shift+R", True),
    "sync": ("Запустить синхронизацию с API", "Ctrl+Shift+S", True),
    "back": ("Назад по истории", "Alt+Left", False),
    "forward": ("Вперёд по истории", "Alt+Right", False),
    "profile": ("Профиль и настройки", "Ctrl+,", False),
    "help": ("Справка по горячим клавишам", "F1", False),
}

ROUTE_ICON = {
    "home": "home", "events": "calendar", "venues": "place", "recommendations": "star_rate", "favorites": "favorite",
    "subscriptions": "tag", "my_orders": "receipt", "my_tickets": "ticket", "my_reviews": "edit", "notifications": "bell",
    "org_events": "calendar", "event_trash": "delete", "import_wizard": "upload", "export_wizard": "download",
    "catalogs": "list", "templates": "save", "moderation": "shield", "admin_dashboard": "dashboard", "admin_users": "group",
    "admin_api": "cloud", "admin_cache": "database", "admin_sync": "sync", "admin_audit": "lock", "admin_logs": "list",
    "admin_settings": "settings", "profile": "person",
}


class MainWindow(QMainWindow):
    def __init__(self, ctx, persist=False):
        super().__init__()
        self.ctx = ctx
        ctx.shell = self
        self.s, self.r = ctx.session, ctx.router
        self.persist = persist
        self.collapsed = set()
        self._menu_role = None
        self.screen_widget = None
        self.setWindowTitle("Афиша 11")
        self.setMinimumSize(*theme.MIN_WINDOW)
        self.resize(1280, 800)
        ctx.hotkeys = {k: v[1] for k, v in HOTKEY_DEFS.items()}

        central = QWidget()
        central.setObjectName("screenHost")
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.toasts = ToastHost(central, {"toast_sec": ctx.db.settings.get("toast_sec", 5)})
        ctx.toasts = self.toasts
        self.toasts.inset = lambda: (lambda fb: fb.height() if fb is not None and fb.isVisible() else 0)(getattr(self, "footer_bar", None))

        # --- страница для форм входа
        self.auth_scroll = QScrollArea()
        self.auth_scroll.setWidgetResizable(True)
        self.auth_scroll.setFrameShape(QFrame.NoFrame)
        self.stack.addWidget(self.auth_scroll)

        # --- рабочая страница: боковое меню + (шапка, крошки, баннер, контент, статус)
        app_page = QWidget()
        h = QHBoxLayout(app_page)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(theme.SIDEBAR_W)
        self.side_lay = QVBoxLayout(self.sidebar)
        self.side_lay.setContentsMargins(10, 12, 10, 10)
        self.side_lay.setSpacing(0)
        h.addWidget(self.sidebar)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        self.topbar = QFrame()
        self.topbar.setObjectName("topbar")
        self.topbar.setFixedHeight(58)
        self.top_lay = QHBoxLayout(self.topbar)
        self.top_lay.setContentsMargins(14, 8, 18, 8)
        self.top_lay.setSpacing(8)
        rl.addWidget(self.topbar)
        self.banner = QFrame()
        self.banner.setObjectName("banner")
        self.banner_lay = QHBoxLayout(self.banner)
        self.banner_lay.setContentsMargins(20, 8, 20, 8)
        rl.addWidget(self.banner)
        self.crumb_bar = QWidget()
        self.crumb_lay = QHBoxLayout(self.crumb_bar)
        self.crumb_lay.setContentsMargins(24, 10, 24, 0)
        self.crumb_lay.setSpacing(4)
        rl.addWidget(self.crumb_bar)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        rl.addWidget(self.scroll, 1)
        self.footer_bar = QFrame()          # закреплённая панель действий (мастера): кнопки «Назад / Далее» всегда на виду
        self.footer_bar.setObjectName("footerbar")
        fl = QHBoxLayout(self.footer_bar)
        fl.setContentsMargins(0, 10, 0, 10)
        fl.addStretch(1)
        self.footer_holder = QWidget()
        self.footer_holder.setMaximumWidth(1320)
        self.footer_lay = QHBoxLayout(self.footer_holder)
        self.footer_lay.setContentsMargins(28, 0, 28, 0)
        fl.addWidget(self.footer_holder, 1000)
        fl.addStretch(1)
        self.footer_bar.setVisible(False)
        rl.addWidget(self.footer_bar)
        self.status = QFrame()
        self.status.setObjectName("statusbar")
        self.status.setFixedHeight(30)
        self.status_lay = QHBoxLayout(self.status)
        self.status_lay.setContentsMargins(16, 0, 16, 0)
        self.status_lay.setSpacing(14)
        rl.addWidget(self.status)
        h.addWidget(right, 1)
        self.stack.addWidget(app_page)

        # --- подписки
        self.r.navigated.connect(self.on_navigated)
        self.s.changed.connect(self.refresh_chrome)
        self.bind_hotkeys()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        if not getattr(ctx, "live", False):
            self.timer.start(5000)
        self.refresh_chrome()
        if persist:
            st = QSettings("Afisha11", "Prototype")
            if st.value("geometry"):
                self.restoreGeometry(st.value("geometry"))

    # ================================================================ навигация
    def on_navigated(self, rid, params):
        route = navmap.route(rid)
        factory = self.r.pages[rid]
        try:
            screen = factory(self.ctx, params)
        except Redirect as rd:
            self.r.drop_current()
            self.r.go(rd.rid, **rd.params)
            return
        self.setWindowTitle(f"Афиша 11 — {tr(route['title'])}")
        self.screen_widget = screen
        self.sync_footer()
        wrapper = QWidget()
        hl = QHBoxLayout(wrapper)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)
        hl.addStretch(1)
        screen.setMaximumWidth(1320 if route["kind"] != "auth" else 560)
        hl.addWidget(screen, 1000)
        hl.addStretch(1)
        holder = QWidget()
        holder.setObjectName("screenHost")
        vl = QVBoxLayout(holder)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(wrapper)
        vl.addStretch(1)
        if route["kind"] == "auth":
            self._swap(self.auth_scroll, holder)
            self.stack.setCurrentIndex(0)
        else:
            self._swap(self.scroll, holder)
            self.stack.setCurrentIndex(1)
        self.refresh_chrome()
        self.toasts.layout_items()

    def sync_footer(self):
        """Показать закреплённую панель действий текущего экрана (screen.footer) или скрыть её."""
        clear_layout(self.footer_lay)
        f = getattr(self.screen_widget, "footer", None)
        if f is not None:
            self.footer_lay.addWidget(f)
        self.footer_bar.setVisible(f is not None)
        self.toasts.layout_items()

    @staticmethod
    def _swap(area, widget):
        old = area.takeWidget()
        area.setWidget(widget)
        if old is not None:
            old.deleteLater()

    # ================================================================ оболочка
    def refresh_chrome(self):
        self.build_sidebar()
        self.build_topbar()
        self.build_banner()
        self.build_crumbs()
        self.build_status()

    # ---- боковое меню
    def active_route(self):
        rid = self.r.current[0]
        seen = set()
        while rid and rid not in seen:
            seen.add(rid)
            if navmap.route(rid)["menu"]:
                return rid
            rid = navmap.route(rid)["parent"]
        return None

    def build_sidebar(self):
        clear_layout(self.side_lay)
        brand = lbl("АФИША 11", "brand")
        self.side_lay.addWidget(brand)
        self.side_lay.addWidget(lbl("Мероприятия и билеты" if getattr(self.ctx, "live", False) else tr("Прототип") + " · UX", "small"))
        self.side_lay.addSpacing(10)
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(1)
        active = self.active_route()
        role = self.s.role
        if self._menu_role != role:                      # при смене роли меню возвращается к виду по умолчанию
            self._menu_role = role
            self.collapsed = {"Мои билеты"} if role == "admin" else set()
        groups = {}
        for r in navmap.ROUTES:
            if (r["menu"] and r["menu"] != "__bottom__" and role in r["roles"]
                    and (not getattr(self.ctx, "live", False) or r["id"] == "events")):
                groups.setdefault(r["menu"], []).append(r)
        for g in navmap.MENU_ORDER:
            items = groups.get(g)
            if not items:
                continue
            has_active = any(i["id"] == active for i in items)
            closed = g in self.collapsed and not has_active
            head = btn(tr(g).upper(), "group", icon="chevron_right" if closed else "chevron_down", icon_size=14)
            head.clicked.connect(lambda _=False, g=g: self.toggle_group(g))
            il.addWidget(head)
            if not closed:
                for r in items:
                    il.addWidget(self.nav_button(r, r["id"] == active))
        il.addStretch(1)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setWidget(inner)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sc.setStyleSheet("background: transparent;")
        inner.setStyleSheet("background: transparent;")
        self.side_lay.addWidget(sc, 1)
        self.side_lay.addWidget(hsep())
        self.side_lay.addSpacing(6)
        if self.s.is_auth:
            prof = navmap.route("profile")
            if not getattr(self.ctx, "live", False):
                self.side_lay.addWidget(self.nav_button(prof, active == "profile"))
            lo = btn(tr("Выйти"), "nav", icon="logout")
            lo.clicked.connect(lambda: self.logout())
            self.side_lay.addWidget(lo)
        else:
            li = btn(tr("Войти"), "nav", icon="person")
            li.clicked.connect(lambda: self.r.go("login"))
            self.side_lay.addWidget(li)

    def nav_button(self, route, active):
        b = btn(tr(route.get("short", route["title"])), "nav", icon=ROUTE_ICON.get(route["id"]), icon_size=18)
        b.setProperty("active", "true" if active else "false")
        b.clicked.connect(lambda _=False, rid=route["id"]: self.r.go(rid))
        b.setToolTip(route["code"])
        b.setObjectName("nav_" + route["id"])
        return b

    def toggle_group(self, g):
        if g in self.collapsed:
            self.collapsed.discard(g)
        else:
            self.collapsed.add(g)
        self.build_sidebar()

    def logout(self):
        if getattr(self.ctx, "live", False):
            return self.ctx.controller.logout()
        self.s.logout()
        self.r.replace("login")
        self.ctx.info("Вы вышли из аккаунта.")

    # ---- шапка
    def build_topbar(self):
        clear_layout(self.top_lay)
        self.back_btn = icon_btn("chevron_left", "Назад (Alt+←)", self.r.back)
        self.back_btn.setEnabled(self.r.can_back())
        self.fwd_btn = icon_btn("chevron_right", "Вперёд (Alt+→)", self.r.forward)
        self.fwd_btn.setEnabled(self.r.can_forward())
        self.top_lay.addWidget(self.back_btn)
        self.top_lay.addWidget(self.fwd_btn)
        self.global_search = search_edit(tr("Поиск мероприятий…"))
        self.global_search.setMaximumWidth(460)
        self.global_search.setMinimumWidth(240)
        self.global_search.setObjectName("global_search")
        self.global_search.returnPressed.connect(self.run_global_search)
        cur = self.r.current[0]
        self.global_search.setVisible(cur not in ("home", "events"))
        self.top_lay.addWidget(self.global_search, 1)
        self.top_lay.addStretch(1)
        if self.s.offline:
            pill = lbl(tr("Офлайн"), None)
            pill.setProperty("badge", "warning")
            self.top_lay.addWidget(pill)
        if self.s.is_auth and not getattr(self.ctx, "live", False):
            bell = icon_btn("bell", tr("Уведомления"), lambda: self.r.go("notifications"))
            bell.setObjectName("bell")
            self.top_lay.addWidget(bell)
            n = self.s.unread
            if n:
                dot = lbl(str(n if n < 10 else "9+"))
                dot.setStyleSheet(f"background: {theme.c('accent')}; color: {theme.c('on_accent')}; border-radius: 9px; font-size: 11px; "
                                  f"font-weight: bold; padding: 0 6px; min-width: 6px;")
                dot.setAlignment(Qt.AlignCenter)
                dot.setFixedHeight(18)
                dot.setToolTip(f"Непрочитанных: {n}")
                self.top_lay.addWidget(dot)
        self.top_lay.addWidget(icon_btn("sun" if theme.is_dark() else "moon", tr("Тема"), self.toggle_theme))
        self.lang_btn = btn("EN" if self.s.lang == "ru" else "RU", "ghost", on=self.toggle_lang, tip="Language / Язык")
        if not getattr(self.ctx, "live", False):
            self.top_lay.addWidget(self.lang_btn)
        else:
            self.lang_btn.deleteLater()
            self.top_lay.addWidget(icon_btn("settings", "Настройка подключения", self.ctx.controller.show_configuration))
        if self.s.is_auth:
            self.top_lay.addWidget(self.user_chip())
        else:
            self.top_lay.addWidget(btn(tr("Войти"), on=lambda: self.r.go("login")))

    def user_chip(self):
        u = self.s.user
        tb = QToolButton()
        tb.setObjectName("user_chip")
        tb.setPopupMode(QToolButton.InstantPopup)
        tb.setText("  " + u["full_name"].split()[0] + "  ")
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        from PySide6.QtGui import QIcon
        tb.setIcon(QIcon(Avatar(u["full_name"], 28).grab()))
        tb.setIconSize(QSize(28, 28))
        m = QMenu(tb)
        if getattr(self.ctx, "live", False):
            head = m.addAction(u.get("full_name") or u.get("login") or "Пользователь")
            head.setEnabled(False)
            m.addAction(tr("Выйти")).triggered.connect(self.logout)
            tb.setMenu(m)
            return tb
        head = m.addAction(f"{u['full_name']} · {role_name(self.s.role)}")
        head.setEnabled(False)
        m.addSeparator()
        m.addAction(tr("Профиль и настройки") + "\tCtrl+,").triggered.connect(lambda: self.r.go("profile"))
        m.addAction(tr("Горячие клавиши") + "\tF1").triggered.connect(self.show_hotkeys)
        m.addSeparator()
        off = QAction(tr("Симулировать офлайн"), m)
        off.setCheckable(True)
        off.setChecked(self.s.offline)
        off.toggled.connect(self.set_offline)
        m.addAction(off)
        m.addAction("Сбросить демо-данные").triggered.connect(self.reset_demo)
        m.addSeparator()
        m.addAction(tr("Выйти")).triggered.connect(self.logout)
        tb.setMenu(m)
        return tb

    def run_global_search(self):
        q = self.global_search.text().strip()
        self.r.go("events", q=q)

    # ---- хлебные крошки
    def build_crumbs(self):
        clear_layout(self.crumb_lay)
        crumbs = self.r.breadcrumbs()
        for i, (title, rid, params) in enumerate(crumbs):
            last = i == len(crumbs) - 1
            if last:
                self.crumb_lay.addWidget(lbl(tr(title), "h3"))
            else:
                b = btn(tr(title), "linkblue", on=lambda rid=rid, p=params: self.r.go(rid, **p))
                if getattr(self.ctx, "live", False) and rid not in ("events", "event_details"):
                    b.setEnabled(False)
                b.setObjectName("crumb_" + rid)
                self.crumb_lay.addWidget(b)
                self.crumb_lay.addWidget(lbl("›", "muted"))
        self.crumb_lay.addStretch(1)
        self.crumb_lay.addWidget(lbl(navmap.route(self.r.current[0])["code"], "small"))

    # ---- баннер офлайн-режима
    def build_banner(self):
        clear_layout(self.banner_lay)
        self.banner.setVisible(self.s.offline)
        if not self.s.offline:
            return
        self.banner_lay.addWidget(lbl("⚠", None))
        self.banner_lay.addWidget(lbl(tr("Нет связи с сервером. Изменения сохраняются в очередь") +
                                      f" ({self.s.queue_count}). Показаны данные из локальной копии.", None, wrap=True), 1)
        self.banner_lay.addWidget(btn("Повторить подключение", "secondary", on=self.go_online))

    # ---- строка состояния
    def build_status(self):
        clear_layout(self.status_lay)
        if getattr(self.ctx, "live", False):
            self.status_lay.addWidget(lbl("Подключение настроено" if self.ctx.controller.api else "Сервер не выбран", "small"))
            self.status_lay.addStretch(1)
            self.status_lay.addWidget(lbl(role_name(self.s.role), "small"))
            return
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {theme.c('warning' if self.s.offline else 'success')};")
        self.status_lay.addWidget(dot)
        self.status_lay.addWidget(lbl(tr("Офлайн") if self.s.offline else tr("Онлайн"), "small"))
        from . import mock
        self.status_lay.addWidget(lbl(f"{tr('синхронизация')}: {mock.LAST_SYNC.strftime('%H:%M')}", "small"))
        q = self.s.queue_count
        link = btn(f"{tr('в очереди')}: {q}", "linkblue" if q else "ghost", on=self.queue_click)
        link.setObjectName("queue_link")
        self.status_lay.addWidget(link)
        self.status_lay.addStretch(1)
        self.status_lay.addWidget(lbl(f"{role_name(self.s.role)} · v0.1 · данные демонстрационные", "small"))

    def queue_click(self):
        if self.s.role == "admin":
            self.r.go("admin_sync")
        else:
            self.ctx.info(f"Изменений в очереди: {self.s.queue_count}. Они отправятся при появлении связи.")

    # ================================================================ состояние
    def toggle_theme(self):
        name = "dark" if not theme.is_dark() else "light"
        self.s.theme = name
        theme.apply(QApplication.instance(), name)
        if getattr(self.ctx, "live", False):
            self.refresh_chrome()
        else:
            self.rebuild_all()

    def toggle_lang(self):
        self.s.lang = "en" if self.s.lang == "ru" else "ru"
        set_lang(self.s.lang)
        self.rebuild_all()

    def rebuild_all(self):
        self.r.refresh()

    def set_offline(self, value):
        self.s.set_offline(value)
        if value:
            self.ctx.warn("Режим офлайн: данные берутся из локальной копии, изменения сохраняются в очередь.",
                          title="Нет связи с сервером")
        else:
            self.go_online()

    def go_online(self):
        applied, conflicts, failed = self.ctx.go_online()
        msg = f"Синхронизировано изменений: {applied}"
        if conflicts or failed:
            # разбирает конфликты администратор (экран «Синхронизация» открыт только ему)
            tail = " — см. «Синхронизация»" if self.s.role == "admin" else " — их разберёт администратор"
            msg += f"; конфликтов: {conflicts}, ошибок: {failed}{tail}"
            self.ctx.warn(msg, title="Связь восстановлена")
        else:
            self.ctx.ok(msg, title="Связь восстановлена")
        self.r.refresh()

    def reset_demo(self):
        from . import mock
        mock.reset()
        self.ctx.db = mock.db
        self.s.offline = False
        self.s.logout()
        self.r.replace("login")
        self.ctx.ok("Демонстрационные данные восстановлены.")

    def tick(self):
        """Раз в 5 секунд: снятие просроченных резервов заказов."""
        expired = self.ctx.db.expire_orders()
        if expired and self.s.is_auth:
            for oid in expired:
                o = self.ctx.db.order(oid)
                if o["user_id"] == self.s.uid:
                    self.ctx.warn(f"Время резерва заказа №{oid} истекло. Заказ отменён, билеты возвращены в продажу.")
        if expired:
            self.s.touch()

    # ================================================================ горячие клавиши
    def bind_hotkeys(self):
        for sc in getattr(self, "_shortcuts", []):
            sc.setEnabled(False)
            sc.deleteLater()
        self._shortcuts = []
        if getattr(self.ctx, "live", False):
            handlers = {"search": self.ctx.controller.focus_search, "refresh": self.ctx.controller.refresh_current,
                        "back": self.r.back, "forward": self.r.forward}
        else:
            handlers = {"search": self.hk_search, "save": self.hk_save, "new": self.hk_new, "import": lambda: self.hk_go("import_wizard"),
                    "export": lambda: self.hk_go("export_wizard"), "refresh": self.hk_refresh, "cache": self.hk_cache,
                    "sync": self.hk_sync, "back": self.r.back, "forward": self.r.forward,
                    "profile": lambda: self.r.go("profile" if self.s.is_auth else "login"), "help": self.show_hotkeys}
        for key, fn in handlers.items():
            seq = self.ctx.hotkeys.get(key) or HOTKEY_DEFS[key][1]
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(fn)
            self._shortcuts.append(sc)

    def hk_search(self):
        if self.screen_widget is not None and self.screen_widget.focus_search():
            return
        if self.global_search.isVisible():
            self.global_search.setFocus()
            self.global_search.selectAll()

    def hk_save(self):
        if self.screen_widget is not None:
            self.screen_widget.save()

    def hk_new(self):
        if self.screen_widget is not None:
            self.screen_widget.create_new()

    def hk_go(self, rid):
        if not self.s.is_auth:
            self.r.go("login")
        elif self.s.role in navmap.route(rid)["roles"]:
            self.r.go(rid)
        else:
            self.ctx.err("У вашей роли нет доступа к этому разделу.", title="Нет доступа")

    def hk_refresh(self):
        if self.screen_widget is not None:
            self.screen_widget.on_refresh()
            self.ctx.info("Данные обновлены.", timeout=2)

    def hk_cache(self):
        if self.s.role != "admin":
            self.ctx.err("Обновление кеша доступно администратору.", title="Нет доступа")
        elif hasattr(self.screen_widget, "cache_refresh"):
            self.screen_widget.cache_refresh()
        else:
            self.r.go("admin_cache")

    def hk_sync(self):
        if self.s.role != "admin":
            self.ctx.err("Синхронизация доступна администратору.", title="Нет доступа")
        elif hasattr(self.screen_widget, "run_sync"):
            self.screen_widget.run_sync()
        else:
            self.r.go("admin_sync")

    def show_hotkeys(self):
        d = Dialog(self, "Горячие клавиши", "Сочетания настраиваются в «Профиль и настройки → Горячие клавиши».", width=640,
                   name="hotkeys")
        rows = []
        for key, (label, default, conf) in HOTKEY_DEFS.items():
            rows.append(dict(seq=self.ctx.hotkeys.get(key, default).replace("Left", "←").replace("Right", "→"),
                             action=label, conf="да" if conf else "нет"))
        rows.append(dict(seq="Esc", action="Закрыть диалог / отменить действие", conf="нет"))
        t = DataTable([Col("seq", "Сочетание", 150), Col("action", "Действие", 0), Col("conf", "Настраивается", 130, "c")])
        t.set_rows(rows)
        t.setFixedHeight(min(420, 36 + 40 * len(rows)))
        t.verticalHeader().setDefaultSectionSize(34)
        d.add(t)
        d.buttons(btn("Закрыть", "secondary", on=d.accept))
        d.show_modal()
        self.hotkeys_dialog = d
        return d

    # ================================================================ окно
    def closeEvent(self, e):
        if self.persist:
            QSettings("Afisha11", "Prototype").setValue("geometry", self.saveGeometry())
        super().closeEvent(e)
