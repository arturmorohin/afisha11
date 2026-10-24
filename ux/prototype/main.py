# -*- coding: utf-8 -*-
"""Афиша 11 — интерактивный прототип пользовательского интерфейса (PySide6).
Запуск:  python main.py            (демо-учётные записи — в README.md и на экране входа)
         python main.py --role admin   (сразу войти под ролью: guest | user | organizer | moderator | admin)
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtWidgets import QApplication

from app import mock, theme
from app.context import Ctx
from app.router import Router
from app.shell import MainWindow
from app.state import Session
from app import registry
import app.screens  # noqa: F401  (регистрирует экраны)

ROLE_LOGIN = {"user": "artur", "organizer": "elena", "moderator": "maxim", "admin": "admin"}


def create(persist=False, theme_name="light"):
    app = QApplication.instance() or QApplication(sys.argv)
    theme.setup_fonts(app)
    session = Session()
    router = Router(session)
    router.pages.update(registry.PAGES)
    router.dialogs.update(registry.DIALOGS)
    ctx = Ctx(session, router)
    theme.apply(app, theme_name)
    win = MainWindow(ctx, persist=persist)
    return app, ctx, win


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", choices=["guest", "user", "organizer", "moderator", "admin"])
    ap.add_argument("--theme", choices=["light", "dark"], default="light")
    a = ap.parse_args()
    app, ctx, win = create(persist=True, theme_name=a.theme)
    ctx.session.theme = a.theme
    if a.role and a.role != "guest":
        ctx.session.login(mock.db.user_by_login(ROLE_LOGIN[a.role]))
        ctx.router.go("home")
    elif a.role == "guest":
        ctx.session.login_guest()
        ctx.router.go("home")
    else:
        ctx.router.go("login")
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
