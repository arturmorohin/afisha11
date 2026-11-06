# -*- coding: utf-8 -*-
"""E403 Нет доступа · E404 Не найдено · E500 Ошибка сервера (SRS 5.7: свои диалоги, предложение восстановления, контакт поддержки)"""
from PySide6.QtCore import Qt

from ..registry import page
from ..screen import Screen
from ..widgets.basic import STRETCH, btn, card, lbl, row


class _ErrorBase(Screen):
    code, headline, text, hint = "", "", "", ""

    def big(self):
        w = lbl(self.code, "big", align=Qt.AlignCenter)
        w.setStyleSheet("font-size: 72px; font-weight: bold; color: %s;" % __import__("app.theme", fromlist=["c"]).c("accent"))
        return w

    def body_items(self):
        return []

    def build(self):
        items = [self.big(), lbl(self.headline, "h2", align=Qt.AlignCenter), lbl(self.text, "muted", wrap=True, align=Qt.AlignCenter)]
        items += self.body_items()
        items.append(lbl("Поддержка: support@afisha11.example · код обращения при необходимости: "
                         f"{self.code}-{abs(hash(str(self.params))) % 10000:04d}", "small", wrap=True, align=Qt.AlignCenter))
        self.outer.addSpacing(30)
        self.outer.addWidget(card(*items, spacing=12, margins=(32, 28)))
        self.outer.addStretch(1)


@page("error_403")
class Error403(_ErrorBase):
    code, headline = "403", "Нет доступа"
    text = "У вашей роли нет прав на этот раздел. Если доступ нужен, обратитесь к администратору."

    def body_items(self):
        req = self.params.get("requested")
        b = btn("На главную", on=lambda: self.go("home"))
        b.setObjectName("btn_home")
        self.bind("error_403.home", b)
        return ([lbl(f"Запрошенный раздел: {req}", "small", align=Qt.AlignCenter)] if req else []) + [row(STRETCH, b, STRETCH)]


@page("error_404")
class Error404(_ErrorBase):
    code, headline = "404", "Не найдено"
    text = "Запись удалена, перенесена или ссылка введена неверно. Проверьте адрес или вернитесь на главную."

    def body_items(self):
        b = btn("На главную", on=lambda: self.go("home"))
        b.setObjectName("btn_home")
        self.bind("error_404.home", b)
        return [row(STRETCH, b, STRETCH)]


@page("error_500")
class Error500(_ErrorBase):
    code, headline = "500", "Ошибка сервера"
    text = ("Сервер временно недоступен или вернул ошибку. Данные не потеряны. "
            "Повторите запрос или продолжите работу офлайн с локальной копией.")

    def body_items(self):
        retry = btn("Повторить", on=self.retry)
        retry.setObjectName("btn_retry")
        off = btn("Работать офлайн", "secondary", on=self.work_offline)
        off.setObjectName("btn_offline")
        self.bind("error_500.retry", retry)
        self.bind("error_500.offline", off)
        return [row(STRETCH, retry, off, STRETCH)]

    def retry(self):
        if self.r.can_back():
            self.r.back()
        else:
            self.go("home")

    def work_offline(self):
        self.s.set_offline(True)
        self.ctx.warn("Включён офлайн-режим: показаны данные из локальной копии.", title="Нет связи с сервером")
        self.go("home")
