# -*- coding: utf-8 -*-
"""Форматирование дат, денег и чисел (учитывает формат даты из профиля)."""
from datetime import date, datetime

SETTINGS = {"date_format": "DD.MM.YYYY"}   # DD.MM.YYYY | YYYY-MM-DD | MM/DD/YYYY

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
MONTHS_SHORT = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def d(value):
    """Дата в выбранном пользователем формате."""
    if value is None:
        return "—"
    f = SETTINGS["date_format"]
    if f == "YYYY-MM-DD":
        return value.strftime("%Y-%m-%d")
    if f == "MM/DD/YYYY":
        return value.strftime("%m/%d/%Y")
    return value.strftime("%d.%m.%Y")


def t(value):
    return "—" if value is None else value.strftime("%H:%M")


def dt(value):
    """Дата и время: 25.10.2026 19:00."""
    return "—" if value is None else f"{d(value)} {t(value)}"


def long(value):
    """Человеческая запись: «вс, 25 октября, 19:00»."""
    if value is None:
        return "—"
    return f"{WEEKDAYS[value.weekday()]}, {value.day} {MONTHS[value.month - 1]}, {t(value)}"


def short(value):
    """Короткая: «25 окт · 19:00»."""
    if value is None:
        return "—"
    return f"{value.day} {MONTHS_SHORT[value.month - 1]} · {t(value)}"


def money(v):
    """12 500 ₽ (₽ есть в DejaVu Sans)."""
    if v is None:
        return "—"
    return f"{int(round(v)):,}".replace(",", " ") + " ₽"


def num(v):
    return f"{int(v):,}".replace(",", " ")


def rating(v):
    return "—" if not v else f"{v:.1f}"


def ago(delta_seconds):
    s = int(delta_seconds)
    if s < 60:
        return "только что"
    if s < 3600:
        return f"{s // 60} мин назад"
    if s < 86400:
        return f"{s // 3600} ч назад"
    return f"{s // 86400} дн. назад"


def plural(n, one, few, many):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many
