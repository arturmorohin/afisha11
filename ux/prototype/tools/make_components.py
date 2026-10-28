# -*- coding: utf-8 -*-
"""
Витрина компонентов дизайн-системы «Афиша 11» (для главы «Дизайн-система» документа UX).

    QT_QPA_PLATFORM=offscreen python tools/make_components.py [--out DIR]

Рисует настоящие виджеты прототипа (а не макет) в светлой и тёмной теме: кнопки, поля, метки статусов, плашки,
всплывающие уведомления, таблицу, плитки показателей, шаги мастера, звёзды рейтинга. Результат: components_light.png и
components_dark.png.
"""
import argparse
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from PySide6.QtCore import QDate, Qt  # noqa: E402
from PySide6.QtWidgets import QCheckBox, QComboBox, QDateEdit, QProgressBar, QSpinBox, QWidget, QVBoxLayout  # noqa: E402

import main as app_main  # noqa: E402
from app import theme  # noqa: E402
from app.widgets.basic import (STATUS, STRETCH, ChipGroup, Field, StepBar, Stars, StrengthBar, Switch, Tabs, btn, card, col,  # noqa: E402
                               icon_btn, kpi, lbl, line_edit, note, row, status_badge)
from app.widgets.table import Col, DataTable  # noqa: E402
from app.widgets.toast import Toast  # noqa: E402

W = 1120


def section(title, *items, hint=""):
    head = [lbl(title, "h3")]
    if hint:
        head.append(lbl(hint, "small", wrap=True))
    return card(*head, *items, spacing=10, margins=18)


def build_gallery():
    # --- кнопки
    b1 = row(btn("Сохранить"), btn("Отмена", "secondary"), btn("Сбросить", "ghost"), btn("Удалить", "danger"),
             btn("Отклонить", "dangerfill"), btn("Регистрация", "accent"), btn("Все мероприятия", "link"),
             btn("Театр на Таганке", "linkblue"), STRETCH, spacing=10)
    b2 = row(btn("Недоступно", enabled=False), btn("Недоступно", "secondary", enabled=False), btn("Недоступно", "danger", enabled=False),
             icon_btn("favorite", "В избранное"), icon_btn("favorite_fill", "Убрать из избранного", color="error"),
             icon_btn("edit", "Изменить"), icon_btn("delete", "Удалить", color="error"), STRETCH, spacing=10)
    chips = ChipGroup([("all", "Все"), ("draft", "Черновики"), ("pub", "Опубликованные"), ("fin", "Завершённые")], multi=False, selected=["all"])
    tabs = Tabs()
    for k, t in (("a", "Профиль"), ("b", "Интересы"), ("c", "Безопасность")):
        tabs.add(k, t, QWidget())
    tabs.stack.setVisible(False)
    buttons = section("Кнопки, фишки и вкладки", b1, b2, chips, tabs,
                      hint="Основная кнопка — одна на экран; вторичные и «призрачные» — для остальных действий; опасные подтверждаются в диалоге.")

    # --- поля
    f_ok = Field("Логин", line_edit("Латиница, цифры, подчёркивание"), "3–20 символов", required=True)
    f_bad = Field("E-mail", line_edit("name@example.com", text="bad@"), required=True)
    f_bad.set_error("Введите e-mail в формате name@example.com")
    pw = line_edit("Пароль", text="Artur#2026", password=True)
    strength = StrengthBar()
    strength.set_password("Artur#2026")
    cb = QComboBox()
    cb.addItems(["Москва", "Санкт-Петербург", "Казань"])
    de = QDateEdit(QDate(2026, 10, 31))
    de.setCalendarPopup(True)
    de.setDisplayFormat("dd.MM.yyyy")
    sp = QSpinBox()
    sp.setRange(0, 10)
    sp.setValue(2)
    dis = line_edit("Только чтение", text="artur", read_only=True)
    dis.setEnabled(False)
    fields = section("Поля ввода",
                     row((f_ok, 1), (f_bad, 1), (col(Field("Пароль", pw), strength, spacing=4), 1), spacing=14),
                     row((Field("Город", cb), 1), (Field("Дата", de), 1), (Field("Количество", sp), 1), (Field("Недоступное поле", dis), 1), spacing=14),
                     row(QCheckBox("Только с билетами"), row(lbl("Уведомления", None), Switch(True), spacing=6), row(lbl("Тёмная тема", None), Switch(False), spacing=6), STRETCH, spacing=28),
                     hint="Ошибка подсвечивает рамку красным и показывает причину под полем; проверка идёт сразу после первой правки.")

    # --- статусы (из настоящего словаря STATUS прототипа)
    names = [("Мероприятие", "event"), ("Заказ", "order"), ("Билет", "ticket"), ("Отзыв", "review"), ("Пользователь", "user"),
             ("Кеш API", "cache"), ("Очередь синхронизации", "sync"), ("Уровень журнала", "level")]
    lines = [row((lbl(n, "muted"), 0), *[status_badge(dom, k) for k in STATUS[dom]], STRETCH, spacing=8) for n, dom in names]
    for ln in lines:
        ln.layout().itemAt(0).widget().setFixedWidth(170)
    statuses = section("Метки статусов", *lines, hint="Цвет метки не единственный носитель смысла: у каждой есть текст.")

    # --- плашки и toast
    notes = section("Плашки и всплывающие уведомления",
                    row((note("Возврат возможен не позднее чем за 24 часа до начала.", "info"), 1),
                        (note("Резерв действует ещё около 11 минут.", "warning"), 1), spacing=12),
                    row((note("Проверьте данные карты или выберите другой способ оплаты.", "error", "Платёж не прошёл"), 1),
                        (note("Импорт выполнен: создано 8 черновиков.", "success"), 1), spacing=12),
                    row(Toast(None, "success", "Мероприятие создано как черновик.", "Сохранено", timeout_ms=0),
                        Toast(None, "warning", "Изменение сохранено в очередь и будет отправлено при подключении.", "Нет связи с сервером", timeout_ms=0),
                        STRETCH, spacing=12),
                    row(Toast(None, "error", "Исправьте отмеченные поля — данные не сохранены.", "Форма заполнена с ошибками", timeout_ms=0),
                        Toast(None, "info", "Удалено из избранного", action=("Отменить", lambda: None), timeout_ms=0), STRETCH, spacing=12))

    # --- таблица, показатели
    t = DataTable([Col("n", "№", 84), Col("ev", "Мероприятие", 0), Col("sum", "Сумма", 110, "r"),
                   Col("st", "Статус", 150, badge=lambda v: v)], multi_sort=True)
    t.set_rows([dict(n="№1004", ev="Щелкунчик. Балет в двух действиях", sum="6 400 ₽", st=("Ожидает оплаты", "warning")),
                dict(n="№1003", ev="Би-2: Большой концерт", sum="16 000 ₽", st=("Оплачен", "success")),
                dict(n="№1006", ev="Electronic Night: Techno Bunker", sum="3 000 ₽", st=("Возвращён", "accent"))])
    bar = QProgressBar()
    bar.setRange(0, 100)
    bar.setValue(64)
    bar.setTextVisible(False)
    data = section("Таблица, показатели, шаги и рейтинг",
                   t,
                   row((kpi("Продано билетов", "2 150", "из 2 500", icon="ticket"), 1), (kpi("Выручка", "9 655 000 ₽", "без возвратов", icon="chart"), 1),
                       (kpi("Ошибки API за 24 ч", 8, "ответы 4xx/5xx и таймауты", icon="error", kind="error"), 1), spacing=12),
                   row(lbl("Синхронизация: 64 %", "muted"), (bar, 1), lbl("Оценка", "muted"), Stars(4.5, 18), lbl("4.5", "h3"), spacing=12),
                   StepBar(["Файл", "Сопоставление", "Проверка", "Готово"], 1))
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(20, 20, 20, 20)
    lay.setSpacing(14)
    for w in (buttons, fields, statuses, notes, data):
        lay.addWidget(w)
    return box


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "ux", "components"))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    app, ctx, win = app_main.create(theme_name="light")
    win.hide()
    for name in ("light", "dark"):
        theme.apply(app, name)
        box = build_gallery()
        box.setObjectName("gallery")
        box.setStyleSheet(f"QWidget#gallery {{ background: {theme.c('bg')}; }}")
        box.setFixedWidth(W)
        box.show()
        for _ in range(4):
            app.processEvents()
        h = box.layout().totalHeightForWidth(W)
        box.setFixedSize(W, max(h, box.sizeHint().height()))
        for _ in range(4):
            app.processEvents()
        path = os.path.join(a.out, f"components_{name}.png")
        box.grab().save(path)
        print("записано", path, box.width(), box.height())
        box.close()


if __name__ == "__main__":
    main()
