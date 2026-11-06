# -*- coding: utf-8 -*-
"""
Сборка технического задания «Афиша 11» → blocks.json → Word (через doctools/make_doc.py).

    python3 build_tz_doc.py            # собрать tz/ТЗ_Афиша11.docx

Главы вынесены в модули tz_ch_*.py, приложения — в tz_app_*.py; каждый модуль — функция build(d, X).
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TZ = os.path.dirname(HERE)
ROOT = os.path.dirname(TZ)
sys.path.insert(0, os.path.join(ROOT, "doctools"))
sys.path.insert(0, HERE)

import tz_api as A                                                    # noqa: E402
import tz_data as T                                                   # noqa: E402
import tz_srs as Z                                                    # noqa: E402
import tz_tests as Q                                                  # noqa: E402
from docmodel import Doc                                              # noqa: E402

OUT = os.path.join(TZ, "ТЗ_Афиша11.docx")
BUILD = os.path.join(HERE, "_build")
VERSION = "1.0"
DATE = "01.11.2026"


class X:
    """Контекст сборки: данные проекта, загруженные один раз."""
    T, A, Z, Q = T, A, Z, Q
    UXD = os.path.join(ROOT, "ux", "diagrams")
    BUILD = BUILD
    VERSION = VERSION
    DATE = DATE


def title_page(d):
    d.p("[Наименование учебного заведения]", align="center", size=14, before=6, after=2)
    d.p("[Факультет / кафедра]", align="center", size=14, after=2)
    d.p("КУРСОВАЯ РАБОТА", align="center", size=16, bold=True, before=96, after=6)
    d.p("Часть 2. Техническое задание", align="center", size=14, bold=True, after=14)
    d.p("Учебный проект", align="center", size=14, after=4)
    d.p("«Настольное приложение «Афиша 11» для продажи билетов на мероприятия»", align="center", size=14, after=14)
    d.p("Техническое задание на разработку программного изделия (по ГОСТ 19.201-78)", align="center", size=13, italic=True, after=90)
    d.p("Выполнил:", align="right", size=14, after=0)
    d.p("студент группы [номер группы]", align="right", size=14, after=0)
    d.p("Морохин Артур", align="right", size=14, after=14)
    d.p("Проверил:", align="right", size=14, after=0)
    d.p("[Фамилия И. О., должность преподавателя]", align="right", size=14, after=70)
    d.p("[Город], 2026", align="center", size=14)


def build():
    import tz_app_a
    import tz_app_b
    import tz_app_c
    import tz_app_d
    import tz_ch_a
    import tz_ch_b
    import tz_ch_c
    import tz_ch_d
    d = Doc(os.path.join(BUILD, "img"))
    title_page(d)
    d.section("portrait")
    d.toc()
    d.section("portrait")
    tz_ch_a.build(d, X)          # 1 Введение, 2 Основания, 3 Назначение
    tz_ch_b.build(d, X)          # 4.1–4.4 Архитектура, роли, процессы, функциональные требования
    tz_ch_c.build(d, X)          # 4.5–4.11 Правила, данные, интерфейс, API, интеграции, администрирование, нефункциональные
    tz_ch_d.build(d, X)          # 5–8 Документация, показатели, этапы, приёмка
    tz_app_a.build(d, X)         # А Матрица SRS (альбомные страницы)
    tz_app_b.build(d, X)         # Б Словарь данных, В ER-диаграммы
    tz_app_c.build(d, X)         # Г REST API, Д права, Е состояния
    tz_app_d.build(d, X)         # Ж трассировка, И проверки полей, К ошибки и настройки, Л испытания, М риски
    os.makedirs(BUILD, exist_ok=True)
    blocks = os.path.join(BUILD, "blocks.json")
    d.save(blocks, meta=dict(header="Афиша 11 — Техническое задание", title="Афиша 11 — Техническое задание", author="Морохин Артур",
                             description="Техническое задание на настольное приложение «Афиша 11»: требования, архитектура, REST API, матрица SRS, приёмка",
                             title_page=True))
    print(f"блоков: {len(d.blocks)}; рисунков: {d.fig}; таблиц: {d.tab}; заголовков: {len(d.headings)}")
    return blocks


if __name__ == "__main__":
    blocks = build()
    r = subprocess.run([sys.executable, os.path.join(ROOT, "doctools", "make_doc.py"), blocks, OUT, "--keep-pdf"])
    sys.exit(r.returncode)
