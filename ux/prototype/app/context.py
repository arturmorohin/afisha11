# -*- coding: utf-8 -*-
"""Контекст приложения: всё, что нужно экранам (сессия, маршрутизатор, данные, toast, оболочка)."""
from datetime import datetime

from . import mock


class Ctx:
    def __init__(self, session, router):
        self.session = session
        self.router = router
        self.db = mock.db
        self.toasts = None          # ToastHost, создаётся оболочкой
        self.shell = None           # главное окно
        self.test_mode = False      # проверки навигации: подтверждения принимаются автоматически
        self.hotkeys = {}           # действие -> строка сочетания; редактируется в профиле
        self.router.ctx = self

    # ---- toast
    def toast(self, kind, text, **kw):
        if self.toasts:
            return self.toasts.show(kind, text, **kw)
        print(f"[toast:{kind}] {text}")

    def ok(self, text, **kw):
        return self.toast("success", text, **kw)

    def err(self, text, **kw):
        return self.toast("error", text, **kw)

    def warn(self, text, **kw):
        return self.toast("warning", text, **kw)

    def info(self, text, **kw):
        return self.toast("info", text, **kw)

    # ---- офлайн-режим: безопасные изменения уходят в очередь, покупки и оплата требуют сети
    def queued(self, entity, action, payload):
        """Если офлайн — положить изменение в очередь и вернуть True (вызывающий не пишет на «сервер»)."""
        if not self.session.offline:
            return False
        self.db.enqueue(entity, action, payload)
        self.session.touch()
        self.info("Нет связи с сервером. Изменение сохранено в очередь и будет отправлено при подключении.",
                  title="Сохранено локально")
        return True

    def need_online(self, what=None):
        """True, если сеть есть; иначе показывает ошибку и возвращает False.
        `what` — название действия существительным («Оплата», «Возврат билетов»): форма сообщения не зависит от рода слова."""
        if self.session.offline:
            if what:
                text = f"Без связи с сервером нельзя выполнить действие «{what}». Подключитесь к сети и повторите попытку."
            else:
                text = "Без связи с сервером это действие недоступно. Подключитесь к сети и повторите попытку."
            self.err(text, title="Офлайн-режим")
            return False
        return True

    def go_online(self):
        """Синхронизация очереди при появлении сети. Возвращает (применено, конфликтов, ошибок)."""
        self.session.set_offline(False)
        applied = conflicts = failed = 0
        for q in self.db.queue:
            if q["status"] == "pending":
                q["status"] = "applied"
                applied += 1
            elif q["status"] == "conflict":
                conflicts += 1
            elif q["status"] == "failed":
                failed += 1
        mock.LAST_SYNC = datetime.now().replace(microsecond=0)
        self.db.log("INFO", f"sync: восстановлена связь, применено {applied}")
        self.session.touch()
        return applied, conflicts, failed
