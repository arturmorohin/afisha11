# -*- coding: utf-8 -*-
"""Приложения Б (словарь данных) и В (ER-диаграммы физической модели)."""
import os

import tz_figs


def _fk_line(fk):
    act = {"CASCADE": "каскадное удаление", "SET NULL": "обнуление ссылки", "RESTRICT": "запрет удаления"}.get(fk["on_delete"].upper(), fk["on_delete"])
    return f"{fk['column']} → {fk['ref']} (при удалении: {act})"


def _ix_line(ix):
    return f"{ix['name']}{' — UNIQUE' if ix['unique'] else ''} {ix['rest']}"


def build(d, X):
    T = X.T
    # ================================================================================================ Б
    d.section("portrait")
    d.h1("Приложение Б. Словарь данных", pagebreak=False)
    d.p(f"Словарь описывает все {T.N_TABLES} таблиц схемы afisha и их {T.N_COLUMNS} столбцов: тип, допустимость пустого значения, ключ, значение по умолчанию и назначение. "
        f"Для каждой таблицы перечислены внешние ключи с действием при удалении, индексы и CHECK-ограничения (всего {T.N_FK} внешних ключей, {T.N_INDEXES} индексов, {T.N_CHECKS} ограничений CHECK). "
        "Поля, помеченные «секретное поле», хранят хэши и зашифрованные значения: они не выдаются сервером и недоступны роли afisha_readonly. "
        "Подробности реализации — в миграциях V000–V010.")
    d.h2("Б.1 Перечень таблиц")
    rows = []
    for i, t in enumerate(T.DD, 1):
        rows.append([dict(text=str(i), align="center"), dict(text=t["table"], bold=True), t["module"], t["comment"], dict(text=str(len(t["columns"])), align="center")])
    d.table(["№", "Таблица", "Модуль", "Назначение", "Столбцов"], rows, [0.9, 3.7, 1.5, 9.4, 2.0], size=9, align=["c", "l", "l", "l", "c"], caption="Перечень таблиц", zebra=True)

    d.h2("Б.2 Таблицы и столбцы", pagebreak=False)
    for i, t in enumerate(T.DD, 1):
        d.h3(f"Б.2.{i} {t['table']}", toc=False)
        d.p(f"{t['comment']}. Модуль {t['module']} ({tz_figs.MOD_TITLE[t['module']]}); столбцов — {len(t['columns'])}, индексов — {len(t['indexes'])}, "
            f"ограничений CHECK — {len(t['checks'])}, внешних ключей — {len(t['fks'])}.", size=10, after=3, keep=True)
        rows = []
        for j, c in enumerate(t["columns"], 1):
            note = c["comment"] + (" [секретное поле]" if c.get("secret") else "")
            rows.append([dict(text=str(j), align="center"), dict(text=c["name"], bold=(c["key"] == "PK")), c["type"].replace(" (IDENTITY)", " IDENTITY"),
                         dict(text="да" if c["null"] else "нет", align="center"), c["key"], c["default"], note])
        d.table(["№", "Столбец", "Тип", "NULL", "Ключ", "По умолчанию", "Назначение"], rows, [0.7, 3.2, 2.7, 1.3, 2.0, 3.0, 4.6], size=8, align=["c", "l", "l", "c", "l", "l", "l"], compact=True)
        extra = []
        if t["fks"]:
            extra.append([dict(text="Внешние ключи", bold=True), dict(bullets=[_fk_line(fk) for fk in t["fks"]])])
        if t["indexes"]:
            extra.append([dict(text="Индексы", bold=True), dict(bullets=[_ix_line(ix) for ix in t["indexes"]])])
        if t["checks"]:
            extra.append([dict(text="Ограничения CHECK", bold=True), dict(bullets=[f"{ch['name']}: {ch['sql'][7:-1] if ch['sql'].startswith('CHECK (') and ch['sql'].endswith(')') else ch['sql']}" for ch in t["checks"]])])
        if extra:
            d.table(None, extra, [3.0, 14.5], size=8, compact=True)
        d.spacer(8)

    # ================================================================================================ В
    d.section("landscape")
    d.h1("Приложение В. ER-диаграммы физической модели", pagebreak=False)
    d.p("Физическая модель разделена на семь диаграмм по модулям. Таблицы модуля показаны с ключами и основными столбцами, таблицы других модулей, на которые есть ссылки, — только с первичным ключом. "
        "Связь «один ко многим» нарисована линией: «воронья лапка» стоит на стороне таблицы с внешним ключом; сплошная линия — каскадное удаление, пунктирная — обнуление ссылки, "
        "жирная — запрет удаления. Подпись на линии — столбец внешнего ключа. ER-диаграмма в нотации Чена выполняется по отдельному заданию.")
    d.table(["Цвет", "Модуль", "Содержание"], [
        [dict(text="", fill=tz_figs.MOD_COLOR[m].lstrip("#")), dict(text=f"{m} {name}", bold=True), tz_figs.MOD_TITLE[m]] for m, name in T.MODULES.items()
    ], [1.5, 6.0, 9.0], size=9, caption="Цвета модулей на диаграммах", header_fill="E5E7EB", together=True)
    out = os.path.join(X.BUILD, "img")
    for key, title, tables, full in tz_figs.ER_GROUPS:
        d.figure(tz_figs.er(key, out), f"Физическая модель: {title}")
