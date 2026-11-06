# -*- coding: utf-8 -*-
"""Модальные окна: базовый Dialog, подтверждение ask(), кастомный диалог ошибки (SRS 5.7), справка по клавишам."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .. import navmap, theme
from .basic import STRETCH, btn, col, hsep, lbl, note, row

TEST = {"auto_confirm": False}      # режим проверок навигации: подтверждения принимаются без показа окна
OPEN = []                           # открытые диалоги (для тестов и скриншотов)


class Dialog(QDialog):
    def __init__(self, parent, title, subtitle="", width=480, name=""):
        super().__init__(parent)
        self.name = name
        self.binds = {}             # id перехода -> кнопка (для проверки навигации)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(width)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 18)
        lay.setSpacing(12)
        lay.addWidget(lbl(title, "dlg_title"))
        if subtitle:
            lay.addWidget(lbl(subtitle, "muted", wrap=True))
        self.body = QVBoxLayout()
        self.body.setSpacing(10)
        lay.addLayout(self.body)
        lay.addSpacing(4)
        self.footer = QHBoxLayout()
        self.footer.setSpacing(8)
        self.footer.addStretch(1)
        lay.addLayout(self.footer)
        self.finished.connect(self._gone)
        OPEN.append(self)

    def _gone(self, *_):
        if self in OPEN:
            OPEN.remove(self)
        self.deleteLater()

    def add(self, *widgets):
        for w in widgets:
            self.body.addWidget(w)

    def bind(self, tid, trigger):
        assert tid in navmap.TRANSITION_IDS, f"неизвестный переход {tid}"
        self.binds.setdefault(tid, trigger)
        return trigger

    def buttons(self, *btns):
        for b in btns:
            self.footer.addWidget(b)
        return self

    def show_modal(self):
        self.open()
        self.fit()
        return self

    def fit(self):
        """Подогнать высоту под переносимые подписи и «фишки»: Qt сам не пересчитывает height-for-width у окна."""
        lay = self.layout()
        lay.activate()
        w = max(self.minimumWidth(), self.sizeHint().width())
        h = lay.totalHeightForWidth(w)
        if h > 0:
            self.resize(w, max(h, self.sizeHint().height()))


def ask(parent, title, text, ok="Да", cancel="Отмена", danger=False, on_yes=None, on_no=None, extra=None):
    """Окно подтверждения. Не блокирует цикл событий: результат — через on_yes / on_no."""
    if TEST["auto_confirm"]:
        if on_yes:
            on_yes()
        return None
    d = Dialog(parent, title, width=440, name="confirm")
    d.add(lbl(text, wrap=True))
    if extra is not None:
        d.add(extra)
    b_cancel = btn(cancel, "secondary", on=d.reject)
    b_ok = btn(ok, "dangerfill" if danger else None)

    def yes():
        d.accept()
        if on_yes:
            on_yes()
    b_ok.clicked.connect(lambda _=False: yes())
    if on_no:
        d.rejected.connect(on_no)
    d.buttons(b_cancel, b_ok)
    b_ok.setDefault(True)
    d.show_modal()
    return d


def ask3(parent, title, text, save_text="Сохранить", discard_text="Не сохранять", cancel_text="Отмена",
         on_save=None, on_discard=None, on_cancel=None):
    """Диалог «Сохранить изменения?»: сохранить / не сохранять / остаться. Не автоподтверждается в тестах."""
    d = Dialog(parent, title, width=470, name="confirm_unsaved")
    d.add(lbl(text, wrap=True))
    b_cancel = btn(cancel_text, "secondary", on=d.reject)
    b_discard = btn(discard_text, "danger", on=lambda: (d.accept(), on_discard() if on_discard else None))
    b_save = btn(save_text, on=lambda: (d.accept(), on_save() if on_save else None))
    b_cancel.setObjectName("btn_unsaved_cancel")
    b_discard.setObjectName("btn_unsaved_discard")
    b_save.setObjectName("btn_unsaved_save")
    if on_cancel:
        d.rejected.connect(on_cancel)
    d.buttons(b_discard, b_cancel, b_save)
    d.b_save, d.b_discard, d.b_cancel = b_save, b_discard, b_cancel
    b_save.setDefault(True)
    d.show_modal()
    return d


def error_dialog(parent, title, text, details="", on_retry=None, on_support=None, retry_text="Повторить"):
    """Кастомный диалог ошибки (SRS 5.7): что случилось, что можно сделать, технические подробности, контакт поддержки."""
    d = Dialog(parent, title, width=500, name="error")
    d.add(note(text, "error"))
    if details:
        det = lbl(details, "mono", wrap=True, selectable=True)
        det_card = col(lbl("Технические подробности", "small"), det, spacing=4)
        det_card.setVisible(False)
        toggle = btn("Показать подробности", "link")

        def flip():
            det_card.setVisible(not det_card.isVisible())
            toggle.setText("Скрыть подробности" if det_card.isVisible() else "Показать подробности")
        toggle.clicked.connect(lambda _=False: flip())
        d.add(toggle, det_card)
    d.add(lbl("Если ошибка повторяется, напишите в поддержку: support@afisha11.example", "small", wrap=True))
    bs = [btn("Закрыть", "secondary", on=d.reject)]
    if on_support:
        bs.insert(0, btn("Сообщить в поддержку", "ghost", on=lambda: (d.accept(), on_support())))
    if on_retry:
        bs.append(btn(retry_text, on=lambda: (d.accept(), on_retry())))
    d.buttons(*bs)
    d.show_modal()
    return d


def close_all():
    for d in list(OPEN):
        d.close()
