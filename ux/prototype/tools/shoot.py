# -*- coding: utf-8 -*-
"""Быстрый снимок экрана для разработки: python tools/shoot.py <route> [--role user] [--theme dark] [--size 1280x800] [k=v ...]"""
import argparse
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main as app_main  # noqa: E402
from app import mock  # noqa: E402

ROLE_LOGIN = app_main.ROLE_LOGIN


def prepare(role, theme_name="light", size=(1280, 800)):
    app, ctx, win = app_main.create(theme_name=theme_name)
    ctx.session.theme = theme_name
    if role in ROLE_LOGIN:
        ctx.session.login(mock.db.user_by_login(ROLE_LOGIN[role]))
    win.resize(*size)
    win.show()
    app.processEvents()
    return app, ctx, win


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("route")
    ap.add_argument("--role", default="guest")
    ap.add_argument("--theme", default="light")
    ap.add_argument("--size", default="1280x800")
    ap.add_argument("--out", default="/tmp/shot.png")
    ap.add_argument("params", nargs="*")
    a = ap.parse_args()
    w, h = map(int, a.size.split("x"))
    app, ctx, win = prepare(a.role, a.theme, (w, h))
    params = {}
    for kv in a.params:
        k, v = kv.split("=", 1)
        params[k] = int(v) if v.isdigit() else v
    ctx.router.go(a.route, **params)
    app.processEvents()
    app.processEvents()
    win.grab().save(a.out)
    print("saved", a.out)
