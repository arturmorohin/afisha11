# -*- coding: utf-8 -*-
"""
Выгрузка состава экранов прототипа в JSON: заголовки, кнопки, вкладки, колонки таблиц, поля форм, фишки, плитки, баннеры.

    QT_QPA_PLATFORM=offscreen python tools/export_ui_inventory.py [--out файл.json] [--size 1280x860]

Зачем: описания экранов в документе UX берутся из ЭТОГО файла, а не пишутся «по памяти», поэтому текст документа
совпадает с тем, что реально нарисовано в программе. Ключ записи — порядковый номер снимка из tools/make_screens.py
(тот же номер стоит в начале имени PNG-файла и в manifest.json).
"""
import argparse
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import (QAbstractSpinBox, QCheckBox, QComboBox, QDateEdit, QFrame, QLabel, QLineEdit,  # noqa: E402
                               QPlainTextEdit, QPushButton, QRadioButton, QTextEdit, QWidget)

import make_screens as ms  # noqa: E402
from check_navigation import Env  # noqa: E402
from app import navmap, registry  # noqa: E402
from app.widgets import dialogs  # noqa: E402
from app.widgets.basic import ChipGroup, Field, Tabs  # noqa: E402
from app.widgets.table import DataTable  # noqa: E402


def pos(w, root):
    p = w.mapTo(root, QPoint(0, 0))
    return (p.y(), p.x())


def clean(s, n=90):
    s = " ".join(str(s).replace("\n", " ").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def kind_of(w):
    for cls, name in ((QComboBox, "список"), (QDateEdit, "дата"), (QAbstractSpinBox, "число"), (QPlainTextEdit, "многострочный текст"),
                      (QTextEdit, "многострочный текст"), (QLineEdit, "текст"), (QCheckBox, "флажок"), (QRadioButton, "переключатель")):
        if isinstance(w, cls):
            if isinstance(w, QLineEdit) and w.echoMode() == QLineEdit.Password:
                return "пароль"
            return name
    return type(w).__name__


def inventory(root):
    """Содержимое видимой части root (экран или диалог)."""
    vis = lambda w: w.isVisibleTo(root) and w.width() > 0 and w.height() > 0           # noqa: E731
    out = dict(headings=[], buttons=[], tabs=[], tables=[], fields=[], checks=[], chips=[], combos=[], kpis=[], notes=[], badges=[], labels=0)
    seen_in_field = set()
    for f in root.findChildren(Field):
        if not vis(f):
            continue
        lab = f.label.text() if hasattr(f, "label") else ""
        out["fields"].append(dict(label=clean(lab.replace(" *", "")), required=lab.endswith("*"), kind=kind_of(f.widget),
                                  placeholder=clean(getattr(f.widget, "placeholderText", lambda: "")() or ""), hint=clean(f._hint or ""),
                                  y=pos(f, root)[0], x=pos(f, root)[1]))
        seen_in_field.add(id(f.widget))
    for w in root.findChildren(QWidget):
        if not vis(w):
            continue
        if isinstance(w, QLabel):
            out["labels"] += 1
            role = w.property("role")
            if role in ("h1", "h2", "h3") and w.text().strip():
                out["headings"].append(dict(level=role, text=clean(w.text()), y=pos(w, root)[0], x=pos(w, root)[1]))
            b = w.property("badge")
            if b and w.text().strip():
                out["badges"].append(clean(w.text(), 40))
        elif isinstance(w, QPushButton):
            v = w.property("variant") or "default"
            txt = w.text().replace("&&", "&").strip()
            if v in ("tab", "chip"):
                continue
            if v == "nav":
                continue
            tip = w.toolTip().strip()
            if txt or tip:
                out["buttons"].append(dict(text=clean(txt or "", 60), variant=v, enabled=w.isEnabled(), tip=clean(tip, 70) if tip else "",
                                           icon_only=not txt, y=pos(w, root)[0], x=pos(w, root)[1]))
        elif isinstance(w, QCheckBox) and id(w) not in seen_in_field and w.text().strip():
            out["checks"].append(dict(text=clean(w.text(), 70), y=pos(w, root)[0], x=pos(w, root)[1]))
        elif isinstance(w, QRadioButton) and w.text().strip():
            out["checks"].append(dict(text=clean(w.text(), 70) + " (выбор одного)", y=pos(w, root)[0], x=pos(w, root)[1]))
        elif isinstance(w, QComboBox) and id(w) not in seen_in_field:
            items = [w.itemText(i) for i in range(min(w.count(), 12))]
            out["combos"].append(dict(items=[clean(i, 40) for i in items], count=w.count(), y=pos(w, root)[0], x=pos(w, root)[1]))
        elif isinstance(w, Tabs):
            titles = [w._btns[k].text() for k in w.keys]
            out["tabs"].append(dict(titles=titles, y=pos(w, root)[0]))
        elif isinstance(w, ChipGroup):
            out["chips"].append(dict(items=[b.text() for b in w.btns.values()][:20], count=len(w.btns), y=pos(w, root)[0], x=pos(w, root)[1]))
        elif isinstance(w, DataTable):
            out["tables"].append(dict(columns=[c.title for c in w.cols], rows=len(w.view), y=pos(w, root)[0], x=pos(w, root)[1]))
        elif isinstance(w, QFrame):
            if w.property("kpi") == "true":
                labs = [l.text() for l in w.findChildren(QLabel) if l.text().strip()]
                out["kpis"].append(dict(texts=[clean(t, 50) for t in labs[:3]], y=pos(w, root)[0], x=pos(w, root)[1]))
            elif w.property("note"):
                labs = [l.text() for l in w.findChildren(QLabel) if l.text().strip()]
                out["notes"].append(dict(kind=w.property("note"), text=clean(" — ".join(labs), 160), y=pos(w, root)[0], x=pos(w, root)[1]))
    # порядок: сверху вниз, слева направо; дубли убираем
    for key in ("headings", "buttons", "fields", "checks", "kpis", "notes", "combos", "chips", "tables", "tabs"):
        out[key].sort(key=lambda d: (d.get("y", 0) // 12, d.get("x", 0)))
    out["badges"] = sorted(set(out["badges"]))
    return out


def class_map():
    pages = {rid: dict(module=cls.__module__.replace("app.", "app/").replace(".", "/") + ".py", cls=cls.__name__) for rid, cls in registry.PAGES.items()}
    dlg = {name: dict(module=fn.__module__.replace("app.", "app/").replace(".", "/") + ".py", cls=fn.__name__) for name, fn in registry.DIALOGS.items()}
    return pages, dlg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(HERE)), "screens", "inventory.json"))
    ap.add_argument("--size", default="1280x860")
    a = ap.parse_args()
    size = tuple(int(x) for x in a.size.lower().replace("×", "x").split("x"))
    ms.build_list()
    env = Env()
    res = []
    for i, shot in enumerate(ms.SHOTS, 1):
        if shot.size != (ms.W, ms.H):
            continue                                               # окна 1024×768 в каталоге состава не нужны
        shot.size = size
        try:
            ms.prepare(env, shot, fit=False)
            item = dict(n=i, route=shot.name, state=shot.state, role=shot.role, theme=shot.theme)
            scr = env.screen
            if scr is not None:
                item["screen"] = inventory(scr)
                item["class"] = type(scr).__name__
            if dialogs.OPEN:
                d = dialogs.OPEN[-1]
                item["dialog"] = inventory(d)
                item["dialog_title"] = clean(d.windowTitle() or "")
            res.append(item)
            print(f"{i:3d} {shot.name:<18} {shot.state[:30]:<30} кнопок {len(item.get('screen', {}).get('buttons', []))}")
        except Exception as ex:                                              # noqa: BLE001
            print(f"{i:3d} ОШИБКА {shot.name}: {ex}")
    env.reset()
    pages, dlg = class_map()
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(dict(shots=res, pages=pages, dialogs=dlg), f, ensure_ascii=False, indent=1)
    print("записано:", a.out, len(res))


if __name__ == "__main__":
    main()
