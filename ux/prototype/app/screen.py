# -*- coding: utf-8 -*-
"""Базовый класс страницы. Каждая страница регистрирует свои переходы (id из navmap) — по ним проверяется,
что интерфейс реализует все переходы, описанные в документации (tools/check_navigation.py)."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLayout, QVBoxLayout, QWidget

from . import navmap
from .widgets.basic import STRETCH, ClickableFrame, col, lbl, row


class Redirect(Exception):
    """Экран решил, что показывать его нельзя (например, 404): оболочка откроет другой маршрут вместо него."""

    def __init__(self, rid, **params):
        super().__init__(rid)
        self.rid, self.params = rid, params


def clear_layout(layout):
    while layout.count():
        it = layout.takeAt(0)
        w = it.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif it.layout() is not None:
            clear_layout(it.layout())


class Screen(QWidget):
    route_id = ""
    auth_screen = False          # полноэкранная форма без меню
    footer = None                # виджет закреплённой панели действий (оболочка показывает его под прокруткой)

    def __init__(self, ctx, params=None):
        super().__init__()
        self.ctx, self.params = ctx, dict(params or {})
        self.s, self.db, self.r = ctx.session, ctx.db, ctx.router
        self.binds = {}          # id перехода -> триггер (виджет, таблица или функция)
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(0, 0, 0, 0) if self.auth_screen else self.outer.setContentsMargins(28, 22, 28, 28)
        self.outer.setSpacing(16)
        self.build()

    # ---- переопределяется в экранах
    def build(self):
        raise NotImplementedError

    def rebuild(self):
        clear_layout(self.outer)
        self.binds.clear()
        self.footer = None
        self.build()
        shell = getattr(self.ctx, "shell", None)
        if shell is not None and getattr(shell, "screen_widget", None) is self:
            shell.sync_footer()

    def on_refresh(self):          # F5
        self.rebuild()

    # ---- навигация и регистрация переходов
    def go(self, rid, **params):
        return self.r.go(rid, **params)

    def bind(self, tid, trigger):
        """Зарегистрировать элемент, реализующий переход tid (обработчик подключён отдельно)."""
        assert tid in navmap.TRANSITION_IDS, f"неизвестный переход {tid}"
        self.binds.setdefault(tid, trigger)
        return trigger

    def link(self, tid, widget, rid, **params):
        """Подключить клик к переходу на экран rid и зарегистрировать его."""
        widget.clicked.connect(lambda _=False: self.go(rid, **params))
        return self.bind(tid, widget)

    def dlg(self, name, **params):
        return self.r.open_dialog(name, **params)

    # ---- вёрстка
    def header(self, title, subtitle="", *actions):
        t = lbl(title, "h1", elide=True)
        self.title_label = t
        top = row((t, 1), *actions, spacing=8)
        w = col(top, lbl(subtitle, "muted", wrap=True) if subtitle else None, spacing=2)
        self.outer.addWidget(w)
        return w

    def add(self, *widgets):
        for w in widgets:
            self.outer.addWidget(w)

    def stretch(self):
        self.outer.addStretch(1)

    # ---- события клавиатуры (вызываются оболочкой)
    def focus_search(self):
        e = getattr(self, "search", None)
        if e is not None:
            e.setFocus()
            e.selectAll()
            return True
        return False

    def save(self):
        return False

    def guard_leave(self, proceed):
        """Вызывается маршрутизатором перед уходом с экрана. Вернуть True, чтобы задержать уход
        (экран показывает диалог и сам вызывает proceed(), если пользователь подтвердил)."""
        return False

    def create_new(self):
        return False
