# -*- coding: utf-8 -*-
"""
Toast-уведомления (SRS 1.11, 3.4): всплывают в правом нижнем углу окна, автоскрытие через 5 секунд
(значение берётся из настроек ui.toast_autohide_sec), кнопка закрытия, необязательное действие («Отменить», «Открыть»).
Хост — не перекрывающий окно прозрачный слой: каждый toast — дочерний виджет окна, поэтому клики по остальному
интерфейсу не блокируются.
"""
from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .. import theme

ICON = {"success": ("check_circle", "success"), "error": ("error", "error"), "warning": ("warning", "warning"),
        "info": ("info", "info")}


class Toast(QFrame):
    def __init__(self, parent, kind, text, title=None, action=None, timeout_ms=5000, on_close=None):
        super().__init__(parent)
        self.setObjectName("toast")
        self.setProperty("kind", kind)
        self.on_close = on_close
        self.setFixedWidth(380)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 12, 8, 12)
        lay.setSpacing(10)
        ic = QLabel()
        name, colr = ICON[kind]
        ic.setPixmap(theme.pixmap(name, colr, 22))
        lay.addWidget(ic, 0, Qt.AlignTop)
        body = QVBoxLayout()
        body.setSpacing(2)
        if title:
            t = QLabel(title)
            t.setProperty("role", "h3")
            body.addWidget(t)
        self.text = QLabel(text)
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.PlainText)
        body.addWidget(self.text)
        if action:
            a = QPushButton(action[0])
            a.setProperty("variant", "link")
            a.setCursor(QCursor(Qt.PointingHandCursor))
            a.clicked.connect(lambda: (action[1](), self.dismiss()))
            body.addWidget(a, 0, Qt.AlignLeft)
            self.action_btn = a
        lay.addLayout(body, 1)
        x = QPushButton()
        x.setProperty("variant", "icon")
        x.setIcon(theme.icon("close", "text2", 14))
        x.setIconSize(QSize(14, 14))
        x.setToolTip("Закрыть")
        x.clicked.connect(self.dismiss)
        lay.addWidget(x, 0, Qt.AlignTop)
        self.adjustSize()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.dismiss)
        if timeout_ms:
            self.timer.start(timeout_ms)

    def enterEvent(self, e):          # пока курсор над toast — не скрываем
        self.timer.stop()
        super().enterEvent(e)

    def dismiss(self):
        if self.on_close:
            self.on_close(self)
        self.hide()
        self.deleteLater()


class ToastHost(QObject):
    """Менеджер: хранит стопку toast и раскладывает её в правом нижнем углу родителя."""

    def __init__(self, parent_widget, settings=None):
        super().__init__(parent_widget)
        self.host = parent_widget
        self.items = []
        self.settings = settings or {}
        self.history = []              # для журнала уведомлений
        self.inset = lambda: 0         # высота закреплённой панели действий (мастера): тосты не должны закрывать её кнопки
        parent_widget.installEventFilter(self)

    def show(self, kind, text, title=None, action=None, timeout=None):
        sec = self.settings.get("toast_sec", 5) if timeout is None else timeout
        t = Toast(self.host, kind, text, title, action, int(sec * 1000), self._closed)
        self.items.append(t)
        self.history.append((kind, text))
        t.show()
        t.raise_()
        self.layout_items()
        return t

    def success(self, text, **kw):
        return self.show("success", text, **kw)

    def error(self, text, **kw):
        return self.show("error", text, **kw)

    def warning(self, text, **kw):
        return self.show("warning", text, **kw)

    def info(self, text, **kw):
        return self.show("info", text, **kw)

    def clear(self):
        for t in list(self.items):
            t.timer.stop()
            t.hide()
            t.deleteLater()
        self.items.clear()

    def _closed(self, t):
        if t in self.items:
            self.items.remove(t)
        QTimer.singleShot(0, self.layout_items)

    def layout_items(self):
        y = self.host.height() - 44 - self.inset()          # над строкой состояния и панелью действий
        for t in reversed(self.items):
            t.adjustSize()
            y -= t.height() + 10
            t.move(self.host.width() - t.width() - 18, y)
            t.raise_()

    def eventFilter(self, obj, ev):
        if obj is self.host and ev.type() == QEvent.Resize:
            self.layout_items()
        return False
