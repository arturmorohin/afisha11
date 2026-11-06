# -*- coding: utf-8 -*-
"""
Схемы навигации «Афиша 11» (graphviz). Строятся из app/navmap.py (единый источник правды) и таблицы status_transition из комплекта БД (миграция V010).

    python tools/make_diagrams.py [--out DIR] [--dpi 200]

Результат: PNG (для Word) и SVG (для печати и масштабирования) в каталоге diagrams/:
  D00 условные обозначения            D01a/b структура приложения (карта экранов по меню и родителям)
  D02–D09 карты переходов по разделам  D10 связи между разделами
  D11–D16 сценарии                     D17 вход, D18 права доступа и служебные экраны
  D19–D24 жизненные циклы (заказ, билет, мероприятие, отзыв, импорт, синхронизация)
"""
import argparse
import html
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from app import navmap  # noqa: E402

FONT = "Inter"


def find_seed():
    """Файл со строками таблицы status_transition из комплекта БД: миграция V010__reference_data.up.sql
    (папка db/out/migrations или 01_БД/out/migrations); если её нет — файл demo-данных seed_demo.sql прежней версии.
    Ищем рядом с комплектом UX, поднимаясь вверх по каталогам. Путь можно задать явно ключом --seed."""
    base = HERE
    for _ in range(4):
        base = os.path.dirname(base)
        for sub in ("db", "01_БД", "01_DB"):
            for out, name in (("out/migrations", "V010__reference_data.up.sql"), ("migrations", "V010__reference_data.up.sql"),
                              ("out", "seed_demo.sql"), ("", "seed_demo.sql")):
                path = os.path.join(base, sub, out, name)
                if os.path.exists(path):
                    return path
    return ""


SEED = find_seed()

# цвета (светлая палитра приложения, см. app/theme.py) — по минимальной роли экрана
ROLE_STYLE = {
    "guest": ("#F3F4F6", "#6B7280", "Гость и выше"),
    "user": ("#DBEAFE", "#2563EB", "Вошедший пользователь"),
    "organizer": ("#FFEDD5", "#C2410C", "Организатор (и администратор)"),
    "moderator": ("#EDE9FE", "#6D28D9", "Модератор (и администратор)"),
    "admin": ("#CCFBF1", "#0F766E", "Только администратор"),
    "error": ("#FEF3C7", "#B45309", "Служебный экран"),
}
TEXT = "#111827"
MUTED = "#6B7280"

SECTIONS = [
    ("auth", "Вход и регистрация", ["login", "register", "two_factor", "password_change"]),
    ("browse", "Афиша", ["home", "events", "event_details", "venues", "venue_details", "recommendations", "favorites", "subscriptions"]),
    ("buy", "Покупка и билеты", ["checkout", "payment", "order_done", "my_orders", "order_details", "my_tickets", "ticket_view"]),
    ("personal", "Отзывы и личное", ["my_reviews", "review_edit", "notifications", "profile"]),
    ("org", "Организатор", ["org_events", "event_editor", "event_sales", "event_trash", "import_wizard", "export_wizard", "catalogs", "templates"]),
    ("mod", "Модерация", ["moderation", "moderation_review"]),
    ("admin", "Администрирование", ["admin_dashboard", "admin_users", "admin_user_card", "admin_api", "admin_cache", "admin_sync", "admin_audit",
                                    "admin_logs", "admin_settings"]),
    ("service", "Служебные экраны", ["error_403", "error_404", "error_500"]),
]
SEC_OF = {rid: key for key, _, ids in SECTIONS for rid in ids}
SEC_TITLE = {key: title for key, title, _ in SECTIONS}


# ---------------------------------------------------------------------------------------------- вспомогательное
def esc(s):
    return html.escape(str(s), quote=True)


def wrap(text, width=22):
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    return "\\n".join(lines)


def role_key(r):
    roles = r["roles"]
    if r["kind"] == "error":
        return "error"
    if navmap.G in roles:
        return "guest"
    if navmap.A in roles and len(roles) == 1:
        return "admin"
    if roles == navmap.ORG:
        return "organizer"
    if roles == navmap.MOD:
        return "moderator"
    return "user"


def node_attrs(rid, stub=False):
    r = navmap.route(rid)
    fill, border, _ = ROLE_STYLE[role_key(r)]
    kind = r["kind"]
    style = ["filled", "rounded"]
    pw = "1.4"
    peripheries = 1
    if kind == "dialog":
        style.append("dashed")
    elif kind == "wizard":
        peripheries = 2
    elif kind == "auth":
        pw = "2.2"
    label = f"{r['code']}\\n{wrap(r['title'], 18)}"
    attrs = dict(label=label, shape="box", style=",".join(style), fillcolor=fill, color=border, penwidth=pw,
                 fontname=FONT, fontsize="12", fontcolor=TEXT, margin="0.12,0.07", peripheries=peripheries)
    if stub:
        attrs.update(fillcolor="#FFFFFF", color="#9CA3AF", fontcolor=MUTED, style="rounded,dashed", penwidth="1")
    return attrs


def fmt_attrs(a):
    out = []
    for k, v in a.items():
        out.append(f'{k}="{v}"')
    return ", ".join(out)


def short_label(action):
    a = re.sub(r"\s*\([^)]*\)", "", action).strip()
    m = re.search(r"«([^»]+)»", a)
    if m:
        return "«" + m.group(1) + "»"
    a = re.split(r"[,;]", a)[0].strip()
    a = a.replace("Клик по ", "клик: ").replace("Кнопка ", "").replace("Ссылка ", "").replace("Карточка ", "карточка ")
    if len(a) > 48:                                     # обрезка по границе слова, а не посреди слова
        a = a[:48].rsplit(" ", 1)[0] + "…"
    return a


def edge_label(items, width=20):
    labs = []
    for t in items:
        s = short_label(t[2])
        if s not in labs:
            labs.append(s)
    if len(labs) > 3:
        labs = labs[:2] + [f"… ещё {len(labs) - 2}"]
    return "\\n".join(wrap(x, width) for x in labs)


def run_dot(src, path_noext, dpi):
    with open(path_noext + ".dot", "w", encoding="utf-8") as f:
        f.write(src)
    for fmt in ("png", "svg"):
        args = ["dot", f"-T{fmt}", path_noext + ".dot", "-o", f"{path_noext}.{fmt}"]
        if fmt == "png":
            args.insert(1, f"-Gdpi={dpi}")
        r = subprocess.run(args, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"dot: {r.stderr[:500]}")
    os.remove(path_noext + ".dot")


HEAD = f'''digraph G {{
  graph [fontname="{FONT}", fontsize=14, bgcolor="white", pad=0.25, nodesep=0.35, ranksep=0.75, compound=true, newrank=true];
  node  [fontname="{FONT}"];
  edge  [fontname="{FONT}", fontsize=9.5, color="#4B5563", fontcolor="#374151", arrowsize=0.75];
'''


# ---------------------------------------------------------------------------------------------- D00 условные обозначения
def d00():
    s = HEAD + '  rankdir=TB; ranksep=0.5; nodesep=0.25; splines=line;\n'
    names = {"guest": "Гость и выше", "user": "Пользователь", "organizer": "Организатор", "moderator": "Модератор", "admin": "Администратор",
             "error": "Служебный экран"}
    row1 = []
    for i, (k, (fill, border, text)) in enumerate(ROLE_STYLE.items()):
        s += f'  r{i} [label="{names[k]}", shape=box, style="filled,rounded", fillcolor="{fill}", color="{border}", fontsize=12, penwidth=1.4, width=1.45];\n'
        row1.append(f"r{i}")
    s += '  { rank=same; ' + "; ".join(row1) + '; }\n'
    s += '  k1 [label="Страница", shape=box, style="filled,rounded", fillcolor="#F3F4F6", color="#6B7280", fontsize=12, width=1.45];\n'
    s += '  k2 [label="Диалог\\n(модальное окно)", shape=box, style="filled,rounded,dashed", fillcolor="#F3F4F6", color="#6B7280", fontsize=12, width=1.45];\n'
    s += '  k3 [label="Мастер\\n(шаги)", shape=box, style="filled,rounded", fillcolor="#F3F4F6", color="#6B7280", peripheries=2, fontsize=12, width=1.45];\n'
    s += '  k4 [label="Полноэкранная\\nформа", shape=box, style="filled,rounded", fillcolor="#F3F4F6", color="#6B7280", penwidth=2.2, fontsize=12, width=1.45];\n'
    s += '  k5 [label="Экран другого\\nраздела", shape=box, style="rounded,dashed", color="#9CA3AF", fontcolor="#6B7280", fontsize=12, width=1.45];\n'
    s += '  k6 [label="Окно поверх\\nэкрана", shape=box, style="rounded,dashed,filled", fillcolor="#F5F3FF", color="#6D28D9", fontcolor="#4C1D95", fontsize=12, width=1.45];\n'
    s += '  { rank=same; k1; k2; k3; k4; k5; k6; }\n'
    s += '  r0 -> k1 [style=invis]; r1 -> k2 [style=invis]; r2 -> k3 [style=invis]; r3 -> k4 [style=invis]; r4 -> k5 [style=invis]; r5 -> k6 [style=invis];\n'
    # стрелки
    s += '  x1 [label="Переход\\nпо действию", shape=plaintext, fontsize=12]; y1 [label="", shape=point, width=0.01];\n'
    s += '  x2 [label="Возврат на\\nпредыдущий экран", shape=plaintext, fontsize=12]; y2 [label="", shape=point, width=0.01];\n'
    s += '  x3 [label="Открытие окна\\nповерх экрана", shape=plaintext, fontsize=12]; y3 [label="", shape=point, width=0.01];\n'
    s += '  x4 [label="Перенаправление по\\nправам (guard)", shape=plaintext, fontsize=12]; y4 [label="", shape=point, width=0.01];\n'
    s += '  x5 [label="Переход из другого\\nраздела (на карте раздела)", shape=plaintext, fontsize=12]; y5 [label="", shape=point, width=0.01];\n'
    s += '  y1 -> x1; y2 -> x2 [style=dotted]; y3 -> x3 [style=dashed, color="#6D28D9"]; y4 -> x4 [color="#B45309", style=bold]; y5 -> x5 [style=dashed, color="#9CA3AF"];\n'
    s += '  { rank=same; y1; x1; y2; x2; y3; x3; }\n  { rank=same; y4; x4; y5; x5; }\n'
    s += '  k1 -> y1 [style=invis]; k4 -> y4 [style=invis];\n'
    s += '  x1 -> y2 [style=invis]; x2 -> y3 [style=invis]; x4 -> y5 [style=invis];\n'
    s += '}\n'
    return s


# ---------------------------------------------------------------------------------------------- D01 структура приложения
SITE_PARTS = {
    "a": ("Структура приложения: гость и пользователь", ["Афиша", "Мои билеты", "Профиль"], True),
    "b": ("Структура приложения: организатор, модератор, администратор", ["Организатор", "Модерация", "Администрирование"], False),
}


def site_node(rid):
    r = navmap.route(rid)
    at = node_attrs(rid)
    at["label"] = f"{r['code']} · {r['title']}"
    at["fontsize"] = "11"
    at["margin"] = "0.1,0.05"
    return at


def d01(part):
    title, groups, with_auth = SITE_PARTS[part]
    s = HEAD + '  rankdir=LR; ranksep=0.45; nodesep=0.09; splines=polyline;\n'
    s += f'  labelloc=t; label="{title}"; fontsize=16;\n'
    s += '  root [label="АФИША 11", shape=box, style="filled,rounded", fillcolor="#172554", fontcolor="white", fontsize=15, margin="0.2,0.1"];\n'
    in_menu = {r["id"] for r in navmap.ROUTES if r["menu"]}
    members = {}
    for r in navmap.ROUTES:
        if r["kind"] == "error":
            continue
        g = "Профиль" if r["menu"] == "__bottom__" else r["menu"]
        if g in groups:
            members.setdefault(g, []).append(r["id"])
    chosen = set()
    for gi, g in enumerate(groups):
        s += f'  g{gi} [label="Меню: {g}", shape=box, style="filled,rounded", fillcolor="#E0E7FF", color="#4338CA", fontsize=12];\n  root -> g{gi};\n'
        for rid in members.get(g, []):
            s += f'  "{rid}" [{fmt_attrs(site_node(rid))}];\n  g{gi} -> "{rid}";\n'
            chosen.add(rid)
    if with_auth:
        s += '  login_grp [label="Вход (без меню)", shape=box, style="filled,rounded", fillcolor="#E5E7EB", color="#6B7280", fontsize=12];\n  root -> login_grp;\n'
        for r in navmap.ROUTES:
            if r["kind"] == "auth":
                s += f'  "{r["id"]}" [{fmt_attrs(site_node(r["id"]))}];\n  login_grp -> "{r["id"]}";\n'
                chosen.add(r["id"])
    # вложенные экраны (не в меню): цепочка по родителю до экрана из меню
    changed = True
    while changed:
        changed = False
        for r in navmap.ROUTES:
            if r["id"] in chosen or r["id"] in in_menu or r["kind"] in ("error", "auth"):
                continue
            if r["parent"] in chosen:
                s += f'  "{r["id"]}" [{fmt_attrs(site_node(r["id"]))}];\n  "{r["parent"]}" -> "{r["id"]}" [color="#9CA3AF"];\n'
                chosen.add(r["id"])
                changed = True
    s += '}\n'
    return s


# ---------------------------------------------------------------------------------------------- D02–D09 карты разделов
SEC_LAYOUT = {   # направление раскладки и расстояния подобраны так, чтобы схема помещалась на страницу
    "auth": dict(rankdir="TB", ranksep=0.7, nodesep=0.5),
    "browse": dict(rankdir="TB", ranksep=0.8, nodesep=0.35),
    "buy": dict(rankdir="TB", ranksep=0.7, nodesep=0.4),
    "personal": dict(rankdir="TB", ranksep=0.7, nodesep=0.5),
    "org": dict(rankdir="TB", ranksep=0.75, nodesep=0.35),
    "mod": dict(rankdir="LR", ranksep=0.9, nodesep=0.4),
    "admin": dict(rankdir="TB", ranksep=0.75, nodesep=0.3),
    "service": dict(rankdir="LR", ranksep=0.9, nodesep=0.4),
}


def section_map(key):
    ids = next(ids for k, _, ids in SECTIONS if k == key)
    title = SEC_TITLE[key]
    lay = SEC_LAYOUT[key]
    s = HEAD + f'  rankdir={lay["rankdir"]}; ranksep={lay["ranksep"]}; nodesep={lay["nodesep"]}; splines=spline;\n'
    s += f'  labelloc=t; label="{title}"; fontsize=16;\n'
    inner, stubs, special = {}, {}, {}
    for t in navmap.TRANSITIONS:
        _id, src, act, dst, note = t
        if src not in ids:
            continue
        if dst.startswith("DIALOG:"):
            special.setdefault((src, dst), []).append(t)
        elif dst == "BACK":
            special.setdefault((src, "BACK"), []).append(t)
        elif dst == src:
            continue
        elif dst in ids:
            inner.setdefault((src, dst), []).append(t)
        else:
            stubs.setdefault((src, dst), []).append(t)
    for rid in ids:
        s += f'  "{rid}" [{fmt_attrs(node_attrs(rid))}];\n'
    for rid in sorted({d for (_, d) in stubs}):
        s += f'  "{rid}" [{fmt_attrs(node_attrs(rid, stub=True))}];\n'
    for (a, b), items in inner.items():
        s += f'  "{a}" -> "{b}" [label="{edge_label(items)}"];\n'
    for (a, b), items in stubs.items():
        s += f'  "{a}" -> "{b}" [label="{edge_label(items)}", style=dashed, color="#9CA3AF", fontcolor="#6B7280"];\n'
    titles = {"save_filter": "Окно «Сохранить фильтр»", "add_subscription": "Окно «Новая подписка»", "template_edit": "Окно «Шаблон импорта/экспорта»"}
    for di, ((a, b), items) in enumerate(special.items()):
        if b == "BACK":
            s += f'  back{di} [label="назад", shape=plaintext, fontsize=11, fontcolor="#6B7280"];\n'
            s += f'  "{a}" -> back{di} [style=dotted, label="{edge_label(items)}"];\n'
        else:
            nm = b.split(":", 1)[1]
            s += (f'  dlg{di} [label="{wrap(titles.get(nm, nm), 18)}", shape=box, style="rounded,dashed,filled", fillcolor="#F5F3FF", color="#6D28D9", '
                  f'fontsize=11, fontcolor="#4C1D95"];\n')
            s += f'  "{a}" -> dlg{di} [style=dashed, color="#6D28D9", label="{edge_label(items)}"];\n'
    s += '}\n'
    return s


# ---------------------------------------------------------------------------------------------- D10 связи между разделами
def d10():
    cnt = {}
    for _id, src, act, dst, note in navmap.TRANSITIONS:
        if dst.startswith("DIALOG") or dst == "BACK" or dst == src:
            continue
        a, b = SEC_OF[src], SEC_OF[dst]
        if a == b:
            continue
        cnt[(a, b)] = cnt.get((a, b), 0) + 1
    colors = {"auth": "#6B7280", "browse": "#2563EB", "buy": "#2563EB", "personal": "#2563EB", "org": "#C2410C", "mod": "#6D28D9", "admin": "#0F766E", "service": "#B45309"}
    fills = {"auth": "#F3F4F6", "browse": "#DBEAFE", "buy": "#DBEAFE", "personal": "#DBEAFE", "org": "#FFEDD5", "mod": "#EDE9FE", "admin": "#CCFBF1", "service": "#FEF3C7"}
    s = HEAD + '  rankdir=LR; ranksep=1.1; nodesep=0.55; splines=true;\n'
    for key, title, ids in SECTIONS:
        s += (f'  {key} [label="{title}\\n{len(ids)} экр.", shape=box, style="filled,rounded", fillcolor="{fills[key]}", color="{colors[key]}", '
              f'penwidth=1.8, fontsize=15, margin="0.25,0.14"];\n')
    for (a, b), n in sorted(cnt.items()):
        s += f'  {a} -> {b} [label="{n}", penwidth={1 + min(n, 12) * 0.25:.2f}, fontsize=12];\n'
    s += '}\n'
    return s


# ---------------------------------------------------------------------------------------------- D11–D16 сценарии
def scenario(idx):
    name, role, seq = navmap.SCENARIOS[idx]
    n = len(seq)
    per = n if n <= 3 else 3
    s = HEAD + '  rankdir=TB; ranksep=0.65; nodesep=0.9; splines=spline;\n'
    role_ru = next(r[1] for r in navmap.ROLES if r[0] == role)
    s += f'  labelloc=t; label="{name} — роль: {role_ru}"; fontsize=16;\n'
    for i, rid in enumerate(seq):
        at = node_attrs(rid)
        at["label"] = f"{i + 1}. {navmap.route(rid)['code']}\\n{wrap(navmap.route(rid)['title'], 18)}"
        s += f'  n{i} [{fmt_attrs(at)}];\n'
    for r0 in range(0, n, per):
        row = [f"n{i}" for i in range(r0, min(n, r0 + per))]
        s += "  { rank=same; " + "; ".join(row) + "; }\n"
        for x, y in zip(row, row[1:]):
            s += f"  {x} -> {y} [style=invis];\n"
        if r0:                                              # первый узел строки — под первым узлом предыдущей строки
            s += f"  n{r0 - per} -> n{r0} [style=invis, weight=100];\n"
    for i in range(n - 1):
        a_, b_ = seq[i], seq[i + 1]
        items = [t for t in navmap.TRANSITIONS if t[1] == a_ and t[3] == b_]
        if items:
            lab, st = edge_label(items[:1], 22), ""
        else:
            lab, st = "через меню", ', style=dashed, color="#9CA3AF", fontcolor="#6B7280"'
        s += f'  n{i} -> n{i + 1} [label="{lab}", constraint=false{st}];\n'
    s += '}\n'
    return s


# ---------------------------------------------------------------------------------------------- D17–D18 вход и права
BOX = 'shape=box, style="filled,rounded", fontsize=12, margin="0.14,0.08"'
DIA = 'shape=diamond, style="filled", fillcolor="#FEF3C7", color="#B45309", fontsize=11, margin="0.02,0.01"'


def d17():
    s = HEAD + '  rankdir=TB; ranksep=0.45; nodesep=0.35; splines=spline;\n'
    s += '  labelloc=t; label="Вход в приложение"; fontsize=16;\n'
    s += '  start [label="Запуск приложения", shape=ellipse, style=filled, fillcolor="#172554", fontcolor=white, fontsize=12];\n'
    s += f'  login [label="F01 Вход", {BOX}, fillcolor="#F3F4F6", color="#6B7280", penwidth=2.2];\n'
    s += f'  guest [label="«Войти как гость»\\nроль guest, без сервера", {BOX}, fillcolor="#F3F4F6", color="#6B7280"];\n'
    s += f'  reg [label="F02 Регистрация", {BOX}, fillcolor="#F3F4F6", color="#6B7280", penwidth=2.2];\n'
    s += f'  ok [label="Данные\\nверны?", {DIA}];\n'
    s += f'  lock [label="Ошибка под полем;\\n5 неверных попыток —\\nблокировка на 15 мин", {BOX}, fillcolor="#FEE2E2", color="#DC2626"];\n'
    s += f'  tf [label="Включена 2FA\\n(у admin всегда)?", {DIA}];\n'
    s += f'  f03 [label="F03 Код подтверждения", {BOX}, fillcolor="#F3F4F6", color="#6B7280", penwidth=2.2];\n'
    s += f'  code [label="Код\\nверен?", {DIA}];\n'
    s += f'  isadm [label="Роль\\nadmin?", {DIA}];\n'
    s += f'  adm [label="F33 Дашборд", {BOX}, fillcolor="#CCFBF1", color="#0F766E"];\n'
    s += f'  done [label="Вход выполнен,\\nсессия создана", {BOX}, fillcolor="#DCFCE7", color="#16A34A"];\n'
    s += f'  mp [label="Пароль\\nвременный?", {DIA}];\n'
    s += f'  pw [label="F04 Смена пароля\\n(обязательная)", {BOX}, fillcolor="#DBEAFE", color="#2563EB", penwidth=2.2];\n'
    s += f'  ret [label="Есть\\nreturn_to?", {DIA}];\n'
    s += f'  back [label="Экран, с которого\\nнажато действие", {BOX}, fillcolor="#DBEAFE", color="#2563EB"];\n'
    s += f'  home [label="F05 Главная", {BOX}, fillcolor="#F3F4F6", color="#6B7280"];\n'
    s += '  start -> login; login -> ok [label="«Войти»"]; login -> guest [label="гость"]; login -> reg [label="«Регистрация»"];\n'
    s += '  guest -> home; reg -> done [label="автоматический вход,\\nроль user"];\n'
    s += '  ok -> lock [label="нет"]; lock -> login [style=dotted];\n'
    s += '  ok -> tf [label="да"]; tf -> f03 [label="да"]; tf -> done [label="нет"];\n'
    s += '  f03 -> code; code -> f03 [label="нет", style=dotted]; code -> isadm [label="да"];\n'
    s += '  isadm -> adm [label="да"]; isadm -> done [label="нет"];\n'
    s += '  done -> mp; mp -> pw [label="да"]; pw -> home [label="«Сохранить пароль»"];\n'
    s += '  mp -> ret [label="нет"]; ret -> back [label="да"]; ret -> home [label="нет"];\n'
    s += '}\n'
    return s


def d18():
    s = HEAD + '  rankdir=TB; ranksep=0.5; nodesep=0.5; splines=spline;\n'
    s += '  labelloc=t; label="Проверка прав и служебные экраны"; fontsize=16;\n'
    s += f'  act [label="Гость нажал защищённое действие\\n(купить, ♥, подписаться, отзыв)", {BOX}, fillcolor="#F3F4F6", color="#6B7280"];\n'
    s += f'  login [label="F01 Вход", {BOX}, fillcolor="#F3F4F6", color="#6B7280", penwidth=2.2];\n'
    s += f'  nav [label="Переход на маршрут", {BOX}, fillcolor="#E0E7FF", color="#4338CA"];\n'
    s += f'  perm [label="Роль\\nдопущена?", {DIA}];\n'
    s += f'  fnd [label="Объект\\nнайден?", {DIA}];\n'
    s += f'  srv [label="Нет\\nошибки 5xx?", {DIA}];\n'
    s += f'  e403 [label="E403 Нет доступа", {BOX}, fillcolor="#FEF3C7", color="#B45309"];\n'
    s += f'  e404 [label="E404 Не найдено", {BOX}, fillcolor="#FEF3C7", color="#B45309"];\n'
    s += f'  e500 [label="E500 Ошибка сервера\\n«Повторить» / «Работать офлайн»", {BOX}, fillcolor="#FEF3C7", color="#B45309"];\n'
    s += f'  scr [label="Запрошенный экран", {BOX}, fillcolor="#DBEAFE", color="#2563EB"];\n'
    s += f'  home [label="F05 Главная", {BOX}, fillcolor="#F3F4F6", color="#6B7280"];\n'
    s += '  act -> login [label="GUARD_LOGIN:\\nreturn_to = текущий экран", color="#B45309", style=bold, fontcolor="#B45309"];\n'
    s += '  nav -> perm; perm -> fnd [label="да"]; perm -> e403 [label="нет, вошёл", color="#B45309", style=bold];\n'
    s += '  perm -> login [label="нет, гость", color="#B45309", style=bold];\n'
    s += '  fnd -> srv [label="да"]; fnd -> e404 [label="нет", color="#B45309", style=bold];\n'
    s += '  srv -> scr [label="да"]; srv -> e500 [label="нет", color="#B45309", style=bold];\n'
    s += '  e403 -> home [label="«На главную»", style=dotted]; e404 -> home [label="«На главную»", style=dotted];\n'
    s += '  e500 -> home [label="«Работать офлайн»", style=dotted]; e500 -> nav [label="«Повторить»", style=dotted, constraint=false];\n'
    s += '}\n'
    return s


# ---------------------------------------------------------------------------------------------- D18–D23 жизненные циклы
STATUS_RU = {
    "event": {"draft": "Черновик", "published": "Опубликовано", "finished": "Завершено", "cancelled": "Отменено"},
    "order": {"new": "Новый\n(ожидает оплаты)", "paid": "Оплачен", "completed": "Выполнен", "refunded": "Возвращён", "cancelled": "Отменён"},
    "ticket": {"valid": "Действителен", "used": "Использован", "cancelled": "Аннулирован"},
    "review": {"pending": "На проверке", "approved": "Одобрен", "rejected": "Отклонён"},
    "import_job": {"queued": "В очереди", "running": "Выполняется", "done": "Готово", "failed": "Ошибка", "rolled_back": "Откатан"},
    "sync_operation": {"pending": "Ожидает\nотправки", "applied": "Применена", "conflict": "Конфликт", "failed": "Ошибка", "discarded": "Отброшена"},
}
ENTITY_TITLE = {"event": "Мероприятие (event.status)", "order": "Заказ (order_header.status)", "ticket": "Билет (ticket.status)",
                "review": "Отзыв (review.status)", "import_job": "Задача импорта (import_job.status)",
                "sync_operation": "Операция синхронизации (sync_operation.status)"}
ROLE_RU = {"organizer": "организатор", "user": "пользователь", "moderator": "модератор", "admin": "администратор", None: "система"}
STATE_COLOR = {"draft": "#E5E7EB", "new": "#FEF3C7", "valid": "#DCFCE7", "pending": "#FEF3C7", "queued": "#E5E7EB", "published": "#DCFCE7",
               "paid": "#DCFCE7", "approved": "#DCFCE7", "applied": "#DCFCE7", "done": "#DCFCE7", "running": "#DBEAFE", "completed": "#DBEAFE",
               "finished": "#DBEAFE", "used": "#DBEAFE", "conflict": "#FFEDD5", "cancelled": "#FEE2E2", "rejected": "#FEE2E2", "failed": "#FEE2E2",
               "refunded": "#EDE9FE", "discarded": "#E5E7EB", "rolled_back": "#FFEDD5"}
INITIAL = {"event": "draft", "order": "new", "ticket": "valid", "review": "pending", "import_job": "queued", "sync_operation": "pending"}


def load_transitions():
    """Строки таблицы status_transition из скрипта справочных данных комплекта БД (V010) — по ним строятся схемы жизненных циклов."""
    rows = []
    if not SEED or not os.path.exists(SEED):
        raise SystemExit("Не найден скрипт справочных данных комплекта БД. Укажите путь: python tools/make_diagrams.py --seed <путь к V010__reference_data.up.sql>")
    inside, total = False, 0
    with open(SEED, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if "INSERT INTO status_transition" in ln:
                inside = True
                continue
            if not inside:
                continue
            if re.match(r"^\(\d+,", ln):
                total += 1
            m = re.match(r"^\((\d+), '(\w+)', '(\w+)', '(\w+)', (NULL|'\w+'), '(.*)'\)[,;]?$", ln)
            if m:
                rows.append(dict(id=int(m.group(1)), entity=m.group(2), src=m.group(3), dst=m.group(4),
                                 role=None if m.group(5) == "NULL" else m.group(5).strip("'"), desc=m.group(6).replace("''", "'")))
            elif ln.startswith("ON CONFLICT") or ln.endswith(";"):
                inside = False
    if not rows or total != len(rows):
        raise SystemExit(f"Таблица status_transition разобрана не полностью: строк в скрипте {total}, разобрано {len(rows)} ({SEED})")
    return rows


def lifecycle(entity, rows):
    rows = [r for r in rows if r["entity"] == entity]
    s = HEAD + '  rankdir=LR; ranksep=0.9; nodesep=0.45; splines=true;\n'
    s += f'  labelloc=t; label="{ENTITY_TITLE[entity]}"; fontsize=16;\n'
    states = []
    for r in rows:
        for x in (r["src"], r["dst"]):
            if x not in states:
                states.append(x)
    term = {x for x in states if not any(r["src"] == x for r in rows)}
    s += '  init [label="", shape=circle, width=0.18, style=filled, fillcolor="#111827"];\n'
    for x in states:
        label = STATUS_RU[entity][x].replace("\n", "\\n") + f"\\n({x})"
        per = 2 if x in term else 1
        s += (f'  {x} [label="{label}", shape=box, style="filled,rounded", fillcolor="{STATE_COLOR.get(x, "#F3F4F6")}", color="#374151", '
              f'fontsize=13, peripheries={per}, margin="0.18,0.1"];\n')
    s += f'  init -> {INITIAL[entity]};\n'
    for r in rows:
        s += f'  {r["src"]} -> {r["dst"]} [label="{r["id"]}. {ROLE_RU[r["role"]]}"];\n'
    s += '}\n'
    return s


# ---------------------------------------------------------------------------------------------- запуск
def main():
    global SEED
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(ROOT), "diagrams"), help="папка для PNG и SVG (по умолчанию ../diagrams)")
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--seed", default="", help="путь к V010__reference_data.up.sql комплекта БД (по умолчанию ищется автоматически)")
    a = ap.parse_args()
    if a.seed:
        SEED = a.seed
    os.makedirs(a.out, exist_ok=True)
    items = [("D00_legenda", "Условные обозначения", d00()),
             ("D01_struktura_a", SITE_PARTS["a"][0], d01("a")), ("D01_struktura_b", SITE_PARTS["b"][0], d01("b"))]
    for i, (key, title, _) in enumerate(SECTIONS, start=2):
        items.append((f"D{i:02d}_karta_{key}", f"Карта переходов: {title}", section_map(key)))
    items.append(("D10_svyazi_razdelov", "Связи между разделами", d10()))
    for i in range(len(navmap.SCENARIOS)):
        items.append((f"D{11 + i:02d}_scenariy_{i + 1}", f"Сценарий: {navmap.SCENARIOS[i][0]}", scenario(i)))
    items.append(("D17_vhod", "Вход в приложение", d17()))
    items.append(("D18_prava_dostupa", "Проверка прав и служебные экраны", d18()))
    rows = load_transitions()
    for i, ent in enumerate(["order", "ticket", "event", "review", "import_job", "sync_operation"]):
        items.append((f"D{19 + i:02d}_zhiznennyy_cikl_{ent}", ENTITY_TITLE[ent], lifecycle(ent, rows)))
    manifest = []
    for name, title, src in items:
        run_dot(src, os.path.join(a.out, name), a.dpi)
        manifest.append(dict(file=name + ".png", svg=name + ".svg", title=title))
        print("OK", name)
    # размеры
    from PIL import Image
    for m in manifest:
        with Image.open(os.path.join(a.out, m["file"])) as im:
            m["size"] = list(im.size)
    with open(os.path.join(a.out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    print(f"Схем: {len(manifest)}")


if __name__ == "__main__":
    main()
