# -*- coding: utf-8 -*-
"""
Сборка документа UX «Афиша 11» → blocks.json → Word (через doctools/make_doc.py).

    python3 build_ux_doc.py            # собрать ux/Документ_UX_Афиша11.docx

Главы вынесены в модули ux_ch_*.py; каждая глава — функция build(d, X). X — контекст с данными прототипа (см. ux_data.py).
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
UX = os.path.dirname(HERE)
ROOT = os.path.dirname(UX)
sys.path.insert(0, os.path.join(ROOT, "doctools"))
sys.path.insert(0, HERE)

import ux_data as U                                                   # noqa: E402
from docmodel import Doc                                              # noqa: E402

OUT = os.path.join(UX, "Документ_UX_Афиша11.docx")
BUILD = os.path.join(HERE, "_build")


class X:
    """Контекст сборки: данные прототипа, загруженные один раз."""
    m = U.manifest()
    inv = U.inventory()
    diag = U.diagrams()
    prot = U.protocols()
    lc = U.lifecycles()
    S = U.S
    comp = os.path.join(UX, "components")

    @staticmethod
    def shot(n):
        return X.m[n - 1]

    @staticmethod
    def role_ru(role_id):
        return U.ROLE_TITLE[role_id]

    @staticmethod
    def cap(n, with_role=True):
        s = X.m[n - 1]
        st = s["state"] or "основное состояние"
        theme = "тёмная тема" if s["theme"] == "dark" else "светлая тема"
        tail = f"роль: {X.role_ru(s['role_id']).lower()}, {theme}" if with_role else theme
        return f"{s['code']} {s['title']} — {st} ({tail})"


def title_page(d):
    d.p("[Наименование учебного заведения]", align="center", size=14, before=6, after=2)
    d.p("[Факультет / кафедра]", align="center", size=14, after=2)
    d.p("КУРСОВАЯ РАБОТА", align="center", size=16, bold=True, before=96, after=6)
    d.p("Часть 3. Проектирование интерфейса (UX) и логики переходов между формами", align="center", size=14, bold=True, after=14)
    d.p("Учебный проект", align="center", size=14, after=4)
    d.p("«Настольное приложение «Афиша 11» для продажи билетов на мероприятия»", align="center", size=14, after=14)
    d.p("Документ UX: дизайн-система, структура приложения, каталог экранов, логика переходов", align="center", size=13, italic=True, after=90)
    d.p("Выполнил:", align="right", size=14, after=0)
    d.p("студент группы [номер группы]", align="right", size=14, after=0)
    d.p("Морохин Артур", align="right", size=14, after=14)
    d.p("Проверил:", align="right", size=14, after=0)
    d.p("[Фамилия И. О., должность преподавателя]", align="right", size=14, after=70)
    d.p("[Город], 2026", align="center", size=14)


def build():
    import ux_ch_a
    import ux_ch_b
    import ux_ch_c
    import ux_ch_d
    import ux_ch_e
    d = Doc(os.path.join(BUILD, "img"))
    title_page(d)
    d.section("portrait")
    d.toc()
    d.section("portrait")
    ux_ch_a.build(d, X)          # 1 Введение, 2 Пользователи и принципы, 3 Дизайн-система
    ux_ch_b.build(d, X)          # 4 Структура и оболочка, 5 Права доступа
    ux_ch_c.build(d, X)          # 6 Каталог экранов
    ux_ch_d.build(d, X)          # 7 Логика переходов (альбомные страницы)
    ux_ch_e.build(d, X)          # 8 Состояния и адаптивность, 9 Прототип и проверки, приложение А
    os.makedirs(BUILD, exist_ok=True)
    blocks = os.path.join(BUILD, "blocks.json")
    d.save(blocks, meta=dict(header="Афиша 11 — Документ UX: интерфейс и логика переходов", title="Афиша 11 — Документ UX",
                             author="Морохин Артур", description="Дизайн-система, структура приложения, каталог экранов и логика переходов", title_page=True))
    print(f"блоков: {len(d.blocks)}; рисунков: {d.fig}; таблиц: {d.tab}; заголовков: {len(d.headings)}")
    return blocks


if __name__ == "__main__":
    blocks = build()
    r = subprocess.run([sys.executable, os.path.join(ROOT, "doctools", "make_doc.py"), blocks, OUT, "--keep-pdf"])
    sys.exit(r.returncode)
