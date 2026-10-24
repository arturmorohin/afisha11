# -*- coding: utf-8 -*-
"""
Маршрутизатор: единственное место, где решается «куда перейти».
  • проверка ролей (guard): гость → вход с возвратом, остальные → 403;
  • история переходов (Alt+←/→), хлебные крошки по цепочке parent из navmap;
  • страницы заменяют содержимое окна, диалоги (kind=dialog и DIALOG:*) открываются поверх текущей страницы;
  • журнал переходов (trace) — для проверок навигации.
"""
from PySide6.QtCore import QObject, Signal

from . import navmap


class Router(QObject):
    navigated = Signal(str, dict)          # страница открыта (id, параметры)
    dialog_opened = Signal(str, dict)

    def __init__(self, session):
        super().__init__()
        self.session = session
        self.ctx = None
        self.pages = {}                    # id маршрута -> фабрика экрана  f(ctx, params) -> QWidget
        self.dialogs = {}                  # имя диалога -> фабрика  f(ctx, params) -> QDialog
        self.history, self.pos = [], -1
        self.current = ("login", {})
        self.trace = []                    # [(откуда, куда, вид)]
        self.last_dialog = None

    # ---- регистрация
    def page(self, rid):
        def deco(cls):
            self.pages[rid] = cls
            return cls
        return deco

    # ---- переходы
    def _guard(self, rid, params):
        r = navmap.route(rid)
        role = self.session.role
        if role in r["roles"]:
            return rid, params
        if role == "guest":
            self.session.return_to = (rid, params)
            if self.ctx:
                self.ctx.info("Войдите в аккаунт, чтобы продолжить.", title="Нужна авторизация")
            return "login", {"reason": "need_login"}
        return "error_403", {"requested": rid}

    def _leave_blocked(self, proceed):
        """Текущий экран может задержать уход (несохранённая форма): он покажет диалог и сам вызовет proceed()."""
        shell = getattr(self.ctx, "shell", None) if self.ctx else None
        scr = getattr(shell, "screen_widget", None)
        if scr is not None and hasattr(scr, "guard_leave"):
            return bool(scr.guard_leave(proceed))
        return False

    def go(self, rid, **params):
        """Перейти на экран. Возвращает фактический id (после проверки прав)."""
        if navmap.route(rid)["kind"] != "dialog" and self._leave_blocked(lambda: self._go(rid, params)):
            return None
        return self._go(rid, params)

    def _go(self, rid, params):
        kind = navmap.route(rid)["kind"]
        rid2, params2 = self._guard(rid, params)
        if rid2 != rid:
            self.trace.append((self.current[0], rid2, "guard"))
            rid, params = rid2, params2
            kind = navmap.route(rid)["kind"]
        if kind == "dialog":
            return self.open_dialog(rid, **params)
        prev = self.current
        self.trace.append((prev[0], rid, "go"))
        if (rid, params) != self.current or self.pos < 0:
            # переход «вперёд» обрезает хвост истории
            self.history = self.history[: self.pos + 1] + [(rid, params)]
            self.pos = len(self.history) - 1
        self.current = (rid, params)
        self.navigated.emit(rid, params)
        return rid

    def replace(self, rid, **params):
        """Открыть экран без записи в историю (например, после выхода)."""
        self.history, self.pos = [], -1
        return self._go(rid, params)

    def refresh(self):
        self.navigated.emit(*self.current)

    def rewrite_current(self, rid, **params):
        """Подменить текущую запись истории (после создания записи: «новая» → «созданная»)."""
        if 0 <= self.pos < len(self.history):
            self.history[self.pos] = (rid, params)
        self.current = (rid, params)
        self.navigated.emit(rid, params)

    def drop_current(self):
        """Убрать из истории неудавшийся переход (экран перенаправил на 404/403)."""
        if 0 <= self.pos < len(self.history):
            self.history.pop(self.pos)
            self.pos -= 1
            if self.pos >= 0:
                self.current = self.history[self.pos]

    def can_back(self):
        return self.pos > 0

    def can_forward(self):
        return self.pos < len(self.history) - 1

    def back(self):
        if not self.can_back():
            return False
        if self._leave_blocked(self._back):
            return True
        return self._back()

    def _back(self):
        self.pos -= 1
        rid, params = self.history[self.pos]
        r2, p2 = self._guard(rid, params)
        self.trace.append((self.current[0], r2, "back"))
        self.current = (r2, p2)
        self.navigated.emit(r2, p2)
        return True

    def forward(self):
        if not self.can_forward():
            return False
        if self._leave_blocked(self._forward):
            return True
        return self._forward()

    def _forward(self):
        self.pos += 1
        rid, params = self.history[self.pos]
        r2, p2 = self._guard(rid, params)
        self.trace.append((self.current[0], r2, "forward"))
        self.current = (r2, p2)
        self.navigated.emit(r2, p2)
        return True

    # ---- диалоги
    def open_dialog(self, name, **params):
        if name in navmap.ROUTE_IDS:
            rid, p = self._guard(name, params)
            if rid != name:
                return self.go(rid, **p)
        self.trace.append((self.current[0], "DIALOG:" + name, "dialog"))
        fac = self.dialogs.get(name)
        if fac is None:
            raise KeyError(f"диалог {name} не зарегистрирован")
        dlg = fac(self.ctx, params)
        self.last_dialog = dlg
        dlg.show_modal() if hasattr(dlg, "show_modal") else dlg.open()
        self.dialog_opened.emit(name, params)
        return "DIALOG:" + name

    # ---- хлебные крошки
    def breadcrumbs(self):
        """[(заголовок, id, параметры)] от корня к текущему экрану."""
        rid, params = self.current
        chain = []
        cur = rid
        seen = set()
        while cur and cur not in seen:
            seen.add(cur)
            r = navmap.route(cur)
            p = params if cur == rid else self._last_params(cur)
            chain.append((r["title"], cur, p))
            cur = r["parent"]
        return list(reversed(chain))

    def _last_params(self, rid):
        for r, p in reversed(self.history):
            if r == rid:
                return p
        return {}
