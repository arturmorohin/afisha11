# -*- coding: utf-8 -*-
"""Несколько снимков за один запуск:
   python tools/shoot_many.py --role user --out-dir /tmp/shots route[?k=v&k=v] ...
Если открылся диалог, рядом сохраняется его снимок (<имя>__dialog.png)."""
import argparse
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shoot import prepare  # noqa: E402
from app.widgets import dialogs  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", default="guest")
    ap.add_argument("--theme", default="light")
    ap.add_argument("--size", default="1280x900")
    ap.add_argument("--out-dir", default="/tmp/shots")
    ap.add_argument("specs", nargs="+")
    a = ap.parse_args()
    w, h = map(int, a.size.split("x"))
    app, ctx, win = prepare(a.role, a.theme, (w, h))
    os.makedirs(a.out_dir, exist_ok=True)
    for spec in a.specs:
        dialogs.close_all()
        route, _, q = spec.partition("?")
        params = {}
        for kv in filter(None, q.split("&")):
            k, v = kv.split("=", 1)
            params[k] = int(v) if v.lstrip("-").isdigit() else v
        ctx.router.go(route, **params)
        for _ in range(4):
            app.processEvents()
        name = route + ("_" + "_".join(f"{k}{v}" for k, v in params.items()) if params else "")
        if dialogs.OPEN:
            out = os.path.join(a.out_dir, name + "__dialog.png")
            dialogs.OPEN[-1].grab().save(out)
        else:
            out = os.path.join(a.out_dir, name + ".png")
            win.grab().save(out)
        print("saved", out)
