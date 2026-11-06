# -*- coding: utf-8 -*-
"""
Состояние сессии: кто вошёл, какая роль, офлайн ли приложение, счётчики.
Единственный объект Session создаётся в main.py и передаётся роутеру, оболочке и экранам.
Подключая FastAPI, я буду хранить здесь access-токен и профиль из ответа /auth/login.
"""
from PySide6.QtCore import QObject, Signal

from . import mock


class Session(QObject):
    changed = Signal()          # изменилась роль / пользователь / офлайн / счётчики
    theme_changed = Signal(str)
    lang_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.role = "guest"
        self.user = None            # dict из mock.db.users
        self.offline = False
        self.theme = "light"
        self.lang = "ru"
        self.date_format = "DD.MM.YYYY"
        self.return_to = None       # (route_id, params) — куда вернуть после входа
        self.pending_user = None    # пользователь, ожидающий ввода кода 2FA
        self.failed_attempts = 0
        self.blocked_until = None   # время окончания блокировки входа
        self.token = None           # заглушка под JWT
        self.prefs = {}             # запоминаемые фильтры и т. п. (на сеанс)

    # ---- вход / выход
    def login(self, user):
        self.user = user
        self.role = user["role"]
        self.pending_user = None
        self.failed_attempts = 0
        self.token = "mock-token-" + user["login"]
        mock.db.add_session(user)
        mock.db.log("INFO", f"auth: вход {user['login']} ({user['role']})")
        self.changed.emit()

    def login_guest(self):
        self.user = None
        self.role = "guest"
        self.changed.emit()

    def logout(self):
        if self.user:
            mock.db.log("INFO", f"auth: выход {self.user['login']}")
        self.user = None
        self.role = "guest"
        self.token = None
        self.pending_user = None
        self.changed.emit()

    @property
    def is_auth(self):
        return self.user is not None

    @property
    def uid(self):
        return self.user["id"] if self.user else None

    # ---- флаги
    def set_offline(self, value):
        self.offline = bool(value)
        self.changed.emit()

    @property
    def queue_count(self):
        return mock.db.queue_pending()

    @property
    def unread(self):
        return mock.db.unread_count(self.uid) if self.user else 0

    def touch(self):
        """Оповестить подписчиков об изменении счётчиков (после действий в моках)."""
        self.changed.emit()
