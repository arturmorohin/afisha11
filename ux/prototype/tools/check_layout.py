# -*- coding: utf-8 -*-
"""
Проверка вёрстки на минимальном размере окна (1024×768, требование SRS 3.x «адаптивность»).

    QT_QPA_PLATFORM=offscreen python tools/check_layout.py [--size 1024x768] [--only подстрока] [--md файл] [--json файл]

Для КАЖДОГО снимка из tools/make_screens.py (все экраны, состояния, диалоги, обе темы) проверяется:
  • область содержимого не прокручивается по горизонтали (ничего не обрезано справа);
  • минимальная ширина экрана не больше видимой области;
  • диалоги помещаются в окно целиком;
  • минимальная ширина оболочки (меню + верхняя панель + содержимое) не превышает ширину окна.
Таблицы (DataTable) имеют собственную горизонтальную прокрутку и в проверку не входят: они не расширяют экран.
Код возврата 0 — всё в порядке.
"""
import argparse
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from PySide6.QtWidgets import QLabel, QPushButton, QWidget  # noqa: E402

import make_screens as ms  # noqa: E402
from check_navigation import Env  # noqa: E402
from app.widgets import dialogs  # noqa: E402


def clipped(env, limit=6):
    """Обрезанный текст: подписи с переносом, которым не хватило высоты; подписи без переноса, которым не хватило ширины;
    кнопки уже своей минимальной ширины. Проверяются экран и открытые диалоги."""
    from app.widgets.basic import ElidedLabel
    roots = [env.screen] + list(dialogs.OPEN) if env.screen is not None else list(dialogs.OPEN)
    found = []
    for root in roots:
        for w in root.findChildren(QWidget):
            if not w.isVisibleTo(root) or w.width() <= 0 or w.height() <= 0:
                continue
            if isinstance(w, ElidedLabel):
                continue
            if isinstance(w, QLabel) and w.text() and w.pixmap().isNull() if isinstance(w, QLabel) else False:
                txt = w.text()
                if w.wordWrap():
                    need = w.heightForWidth(w.width())
                    if need > w.height() + 1:
                        found.append(f"подпись с переносом «{txt[:40]}»: нужно {need} px по высоте, есть {w.height()}")
                else:
                    if w.width() + 3 < w.sizeHint().width():
                        found.append(f"подпись «{txt[:40]}»: нужно {w.sizeHint().width()} px по ширине, есть {w.width()}")
            elif isinstance(w, QPushButton) and w.text():
                if w.width() + 4 < w.minimumSizeHint().width():
                    found.append(f"кнопка «{w.text()[:30]}»: ширина {w.width()} < минимальной {w.minimumSizeHint().width()}")
    return found[:limit]


def measure(env, size):
    win = env.win
    sc = win.auth_scroll if (env.screen is not None and getattr(env.screen, "auth_screen", False)) else win.scroll
    hb = sc.horizontalScrollBar()
    vp = sc.viewport().width()
    scr = env.screen
    res = dict(viewport=vp, hscroll=hb.maximum(), screen_w=scr.width() if scr is not None else 0,
               screen_min=scr.minimumSizeHint().width() if scr is not None else 0,
               shell_min=win.centralWidget().minimumSizeHint().width(), dialogs=[])
    for d in dialogs.OPEN:
        res["dialogs"].append(dict(name=getattr(d, "name", type(d).__name__), w=d.width(), h=d.height()))
    problems = [f"обрезан текст: {x}" for x in clipped(env)]
    if res["hscroll"] > 0:
        problems.append(f"горизонтальная прокрутка содержимого: {res['hscroll']} px скрыто справа")
    if res["screen_min"] > vp:
        problems.append(f"минимальная ширина экрана {res['screen_min']} > видимой области {vp}")
    if res["shell_min"] > size[0]:
        problems.append(f"минимальная ширина оболочки {res['shell_min']} > окна {size[0]}")
    for d in res["dialogs"]:
        if d["w"] > size[0] or d["h"] > size[1]:
            problems.append(f"диалог «{d['name']}» {d['w']}×{d['h']} не помещается в окно {size[0]}×{size[1]}")
    return res, problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", default="1024x768")
    ap.add_argument("--only", default="")
    ap.add_argument("--md", default="")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    size = tuple(int(x) for x in a.size.lower().replace("×", "x").split("x"))
    ms.build_list()
    only = [x.strip() for x in a.only.split(",") if x.strip()]
    env = Env()
    rows, bad = [], 0
    for i, shot in enumerate(ms.SHOTS, 1):
        key = f"{shot.name} {shot.state} {shot.role} {shot.theme}"
        if only and not any(o in key for o in only):
            continue
        shot.size = size
        try:
            ms.prepare(env, shot, fit=False)
            res, problems = measure(env, size)
            if env.errors:
                problems.append("исключение в обработчике: " + env.errors[0].strip().splitlines()[-1])
        except Exception as ex:                                            # noqa: BLE001
            res, problems = {}, [f"ошибка подготовки: {ex}"]
        rows.append(dict(n=i, route=shot.name, state=shot.state, role=shot.role, theme=shot.theme, problems=problems, **res))
        bad += bool(problems)
        mark = "OK " if not problems else "ОШ "
        print(f"{mark}{i:3d} {shot.name:<18} {shot.state[:38]:<38} {shot.theme:<5} " + ("; ".join(problems) if problems else ""))
    env.reset()
    print(f"\nПроверено состояний: {len(rows)}, с проблемами: {bad} (окно {size[0]}×{size[1]})")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)
    if a.md:
        with open(a.md, "w", encoding="utf-8") as f:
            f.write(f"# Проверка вёрстки на минимальном окне {size[0]}×{size[1]}\n\n")
            f.write(f"Проверено состояний: **{len(rows)}**, с проблемами: **{bad}**.\n\n| № | Экран | Состояние | Роль | Тема | Видимая ширина | Мин. ширина экрана | Результат |\n|---|---|---|---|---|---|---|---|\n")
            for r in rows:
                f.write(f"| {r['n']} | {r['route']} | {r['state'] or '—'} | {r['role']} | {r['theme']} | {r.get('viewport', '')} | {r.get('screen_min', '')} | "
                        f"{'OK' if not r['problems'] else '; '.join(r['problems'])} |\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
