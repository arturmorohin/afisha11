# -*- coding: utf-8 -*-
"""Реестр экранов и диалогов: декораторы @page("id") и @dialog("name") вешаются на классы в app/screens/*."""
PAGES = {}
DIALOGS = {}


def page(rid):
    def deco(cls):
        PAGES[rid] = cls
        cls.route_id = rid
        return cls
    return deco


def dialog(name):
    def deco(fn):
        DIALOGS[name] = fn
        return fn
    return deco
