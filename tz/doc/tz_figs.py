# -*- coding: utf-8 -*-
"""Рисунки ТЗ (Graphviz): архитектура и ER-диаграммы физической модели по модулям. Результат кешируется по содержимому."""
import hashlib
import html
import os
import subprocess

import tz_data as T

FONT = "Inter"
INK, MUTED, LINE = "#111827", "#4B5563", "#94A3B8"
MOD_COLOR = {"V000": "#6B7280", "V001": "#172554", "V002": "#2563EB", "V003": "#0F766E", "V004": "#7C3AED", "V005": "#B45309", "V006": "#475569"}
MOD_TITLE = {"V000": "журнал миграций", "V001": "справочники и пользователи", "V002": "каталог мероприятий", "V003": "продажи",
             "V004": "социальные функции", "V005": "интеграции, кеш, синхронизация, импорт", "V006": "система: аудит, настройки, состояния"}


def _dot(src, out_dir, name, dpi=170):
    os.makedirs(out_dir, exist_ok=True)
    key = hashlib.sha1((src + str(dpi)).encode("utf-8")).hexdigest()[:10]
    png = os.path.join(out_dir, f"{name}_{key}.png")
    if not os.path.exists(png):
        r = subprocess.run(["dot", "-Tpng", f"-Gdpi={dpi}", "-o", png], input=src, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"dot ({name}): {r.stderr[:600]}")
    return png


def _e(s):
    return html.escape(str(s), quote=True)


# ------------------------------------------------------------------------------------------------ архитектура
# Схема нарисована вручную в SVG и отрисована в Chromium: расположение и размер шрифта точно заданы, текст остаётся читаемым при ширине 17,5 см.
_FONT_REG = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
_FONT_BOLD = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
SVG_FONT = "'Liberation Sans', Arial, sans-serif"


def _text_w(text, size, bold=False):
    from PIL import ImageFont
    f = ImageFont.truetype(_FONT_BOLD if bold else _FONT_REG, 100)
    return f.getlength(text) * size / 100


def _svg_png(svg, out_dir, name, w, h, scale=4):
    """Отрисовать SVG в PNG через Chromium (Playwright); результат кешируется по содержимому."""
    os.makedirs(out_dir, exist_ok=True)
    key = hashlib.sha1((svg + str(scale)).encode("utf-8")).hexdigest()[:10]
    png = os.path.join(out_dir, f"{name}_{key}.png")
    if not os.path.exists(png):
        from playwright.sync_api import sync_playwright
        html = f'<!doctype html><html><head><meta charset="utf-8"></head><body style="margin:0;background:#fff">{svg}</body></html>'
        with sync_playwright() as p:
            br = p.chromium.launch()
            pg = br.new_page(viewport={"width": int(w), "height": int(h)}, device_scale_factor=scale)
            pg.set_content(html)
            pg.evaluate("document.fonts.ready")
            pg.screenshot(path=png, clip={"x": 0, "y": 0, "width": w, "height": h})
            br.close()
    return png


def architecture(out_dir):
    W = 720
    parts = []
    NS, NT = 10.5, 11.5          # размеры шрифта: текст узла и заголовок узла
    colors = {
        "client": ("#EFF6FF", "#2563EB", "#172554"), "server": ("#F0FDF4", "#047857", "#064E3B"),
        "db": ("#F5F3FF", "#7C3AED", "#4C1D95"), "ext": ("#FFF7ED", "#F97316", "#7C2D12"),
    }
    store = ("#FEF3C7", "#D97706")

    def cluster(key, x, y, w, h, title, sub):
        fill, stroke, ink = colors[key]
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>')
        parts.append(f'<text x="{x + 12}" y="{y + 22}" font-size="12.5" font-weight="700" fill="{ink}">{_e(title)}</text>')
        parts.append(f'<text x="{x + w - 12}" y="{y + 22}" font-size="10.5" text-anchor="end" fill="{ink}">{_e(sub)}</text>')

    def node(x, y, w, h, title, lines, kind="plain", dashed=False):
        fill, stroke = store if kind == "store" else ("#FFFFFF", "#94A3B8")
        for t, bold in [(title, True)] + [(ln, False) for ln in lines]:
            if _text_w(t, NT if bold else NS, bold) > w - 12:
                raise ValueError(f"текст не помещается в узел ({w}): {t!r}")
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{fill}" stroke="{stroke}" stroke-width="1.2"'
                     + (' stroke-dasharray="4 3"' if dashed else "") + "/>")
        parts.append(f'<text x="{x + w / 2}" y="{y + 17}" text-anchor="middle" font-size="{NT}" font-weight="700" fill="{INK}">{_e(title)}</text>')
        for i, ln in enumerate(lines):
            parts.append(f'<text x="{x + w / 2}" y="{y + 31 + 12.5 * i}" text-anchor="middle" font-size="{NS}" fill="#4B5563">{_e(ln)}</text>')

    def arrow(x, y1, y2, label, ly):
        """Двусторонняя вертикальная стрелка; подпись справа от неё, по центру промежутка между уровнями (ly — его середина)."""
        parts.append(f'<line x1="{x}" y1="{y1}" x2="{x}" y2="{y2}" stroke="#374151" stroke-width="1.5" marker-start="url(#a)" marker-end="url(#a)"/>')
        top = ly - 6 * (len(label) - 1) + 3.5
        for i, ln in enumerate(label):
            parts.append(f'<text x="{x + 9}" y="{top + 12 * i}" font-size="10" font-weight="600" fill="#374151">{_e(ln)}</text>')

    # --- уровень 1: клиент
    y1, h1 = 6, 95.5
    cluster("client", 6, y1, 708, h1, "Рабочее место (Windows, Linux)", "клиент PySide6, Python 3.11+")
    nw = 163.5
    row = y1 + 36
    items = [
        ("Интерфейс", ["45 экранов, две темы,", "русский и английский"], "plain"),
        ("HTTP-клиент (requests)", ["JWT, повторы запросов,", "проверка сертификата TLS"], "plain"),
        ("Локальное хранилище", ["SQLite: кеш данных и", "очередь изменений"], "store"),
        ("Хранилище секретов", ["keyring ОС: токены,", "ключ шифрования кеша"], "store"),
    ]
    for i, (t, ln, k) in enumerate(items):
        node(18 + i * (nw + 10), row, nw, 49.5, t, ln, k)

    # --- уровень 2: сервер
    y2 = 147.5
    cluster("server", 6, y2, 708, 155, "Сервер приложений", "FastAPI, uvicorn, Python 3.11+")
    sw = 221.3
    r1, r2 = y2 + 36, y2 + 36 + 49.5 + 10
    sx = [18, 18 + sw + 10, 18 + 2 * (sw + 10)]
    node(sx[0], r1, sw, 49.5, "Аутентификация и права", ["Argon2id, JWT, TOTP,", "ролевая модель RBAC"])
    node(sx[1], r1, sw, 49.5, "REST API /api/v1", ["OpenAPI 3.1: /docs, /redoc;", "ошибки в формате problem+json"])
    node(sx[2], r1, sw, 49.5, "Планировщик (APScheduler)", ["служебный проход, кеш API,", "автоэкспорт по расписанию"])
    node(sx[0], r2, sw, 49.5, "Сервисы", ["заказы, мероприятия, отзывы,", "импорт, экспорт, синхронизация"])
    node(sx[1], r2, sw, 49.5, "Журналы JSON", ["ротация 10 МБ, 10 файлов,", "маскирование данных"], "store")
    node(sx[2], r2, sw, 49.5, "Клиенты внешних API", ["таймаут, повторы, лимит частоты,", "кеш ответов (api_cache)"])

    # --- уровень 3: база данных и внешние сервисы
    y3, h3 = 348.5, 167.5
    cluster("db", 6, y3, 400, h3, "PostgreSQL 15+", "схема afisha")
    dw = 183
    d1, d2 = y3 + 36, y3 + 36 + 49.5 + 10
    node(18, d1, dw, 49.5, "30 таблиц", ["ENUM, JSONB, tsvector,", "триггеры аудита"])
    node(18 + dw + 10, d1, dw, 49.5, "Функции fn_* и триггеры", ["заказы, возвраты, статусы,", "аудит, служебные задачи"])
    node(18, d2, dw, 62, "Представления v_*", ["каталог, заказы, продажи,", "панель администратора"])
    node(18 + dw + 10, d2, dw, 62, "Роли БД и копии", ["afisha_owner, afisha_app,", "afisha_readonly, afisha_backup", "копии: tools/backup.py"], "store")
    cluster("ext", 412, y3, 302, h3, "Внешние сервисы", "HTTPS, запросы GET")
    ew = 134
    ex = [424, 424 + ew + 10]
    node(ex[0], d1, ew, 49.5, "KudaGo", ["события, площадки,", "категории"])
    node(ex[1], d1, ew, 49.5, "Nominatim", ["OpenStreetMap:", "координаты по адресу"])
    node(ex[0], d2, ew, 62, "Open-Meteo", ["прогноз погоды", "на дату мероприятия"])
    node(ex[1], d2, ew, 62, "Ticketmaster", ["отключён: пример", "источника с ключом"], dashed=True)

    # --- связи между уровнями
    arrow(270, row + 49.5, r1, ["HTTPS, JSON,", "Bearer JWT"], (y1 + h1 + y2) / 2)
    arrow(18 + sw / 2, r2 + 49.5, y3, ["psycopg 3, SQLAlchemy;", "роль afisha_app"], (y2 + 155 + y3) / 2)
    arrow(sx[2] + sw / 2, r2 + 49.5, y3, ["requests,", "HTTPS"], (y2 + 155 + y3) / 2)

    H = y3 + h3 + 6
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="{SVG_FONT}">'
           '<defs><marker id="a" markerWidth="8" markerHeight="8" refX="6.5" refY="4" orient="auto-start-reverse" markerUnits="userSpaceOnUse">'
           '<path d="M0,0 L8,4 L0,8 z" fill="#374151"/></marker></defs>' + "".join(parts) + "</svg>")
    return _svg_png(svg, out_dir, "arch", W, H)


# ------------------------------------------------------------------------------------------------ этапы разработки
def stages(out_dir):
    """Схема этапов: что сделано (зелёный), что в работе (синий), что запланировано (серый) и зависимости между этапами."""
    done, now, plan = ("#ECFDF5", "#047857"), ("#EFF6FF", "#2563EB"), ("#F3F4F6", "#6B7280")
    items = [
        ("s1", "Этап 1", "База данных", "30 таблиц, миграции, функции,\\nтесты, роли, резервные копии", done, "выполнен"),
        ("s3", "Этап 3", "Проектирование интерфейса", "прототип, 45 экранов,\\nпереходы, документ UX", done, "выполнен"),
        ("s2", "Этап 2", "Техническое задание", "требования, API,\\nматрица SRS, испытания", now, "настоящий документ"),
        ("s4", "Этап 4", "Сервер FastAPI", "138 методов, права, интеграции,\\nимпорт и экспорт, синхронизация", plan, "запланирован"),
        ("s5", "Этап 5", "Клиент PySide6", "связь с сервером, офлайн-очередь,\\nдоработка экранов, XLSX и PDF", plan, "запланирован"),
        ("s6", "Этап 6", "Интеграция и испытания", "60 испытаний, нагрузка,\\nустановщик, репозиторий", plan, "запланирован"),
        ("s7", "Этап 7", "Итоговый отчёт", "описание работы, ER Чена,\\nUML, выводы", plan, "запланирован"),
    ]
    body = []
    for key, num, title, what, (fill, line), state in items:
        body.append(f'  {key} [label=<<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="2">'
                    f'<TR><TD><FONT POINT-SIZE="9" COLOR="{line}"><B>{_e(num)} · {_e(state)}</B></FONT></TD></TR>'
                    f'<TR><TD><FONT POINT-SIZE="12" COLOR="{INK}"><B>{_e(title)}</B></FONT></TD></TR>'
                    f'<TR><TD><FONT POINT-SIZE="9.5" COLOR="{MUTED}">{_e(what).replace(chr(92) + "n", "<BR/>")}</FONT></TD></TR>'
                    f'</TABLE>>, fillcolor="{fill}", color="{line}"];\n')
    edges = [("s1", "s2"), ("s3", "s2"), ("s2", "s4"), ("s2", "s5"), ("s4", "s5"), ("s5", "s6"), ("s6", "s7")]
    for a, b in edges:
        body.append(f'  {a} -> {b};\n')
    body.append('  s4 -> s6 [style=invis, weight=20];\n')
    src = (f'digraph G {{\n graph [rankdir=TB, fontname="{FONT}", bgcolor="white", pad=0.2, nodesep=0.5, ranksep=0.5];\n'
           f' node [fontname="{FONT}", shape=box, style="rounded,filled", margin="0.16,0.1", penwidth=1.4, width=3.3];\n'
           f' edge [color="#4B5563", arrowsize=0.8, penwidth=1.2];\n'
           f' {{ rank=same; s1; s3; }}\n {{ rank=same; s4; s5; }}\n {{ rank=same; s6; s7; }}\n' + "".join(body) + "}\n")
    return _dot(src, out_dir, "stages")


# ------------------------------------------------------------------------------------------------ ER-диаграммы
ER_GROUPS = [
    ("er_users", "Пользователи и доступ", ["user_role", "city", "user_account", "user_session", "category", "interest", "user_interest"],
     ["user_account", "user_session", "user_interest"]),
    ("er_catalog", "Каталог мероприятий", ["city", "category", "interest", "api_source", "user_account", "venue", "event", "event_interest", "ticket_type"],
     ["venue", "event", "event_interest", "ticket_type"]),
    ("er_sales", "Заказы и билеты", ["user_account", "event", "ticket_type", "order_header", "order_item", "ticket"],
     ["order_header", "order_item", "ticket", "ticket_type"]),
    ("er_social_a", "Избранное, подписки и уведомления",
     ["user_account", "event", "category", "interest", "venue", "order_header", "favorite", "subscription", "notification"],
     ["favorite", "subscription", "notification"]),
    ("er_social_b", "Отзывы и рекомендации", ["user_account", "event", "review", "recommendation"], ["review", "recommendation"]),
    ("er_integration", "Внешние API, кеш, синхронизация, импорт и экспорт",
     ["user_account", "api_source", "api_cache", "api_request_log", "sync_operation", "data_template", "import_job", "venue", "event"],
     ["api_source", "api_cache", "api_request_log", "sync_operation", "data_template", "import_job"]),
    ("er_system", "Система: аудит, настройки, переходы статусов, миграции",
     ["user_account", "audit_log", "app_setting", "status_transition", "schema_migration"],
     ["audit_log", "app_setting", "status_transition", "schema_migration"]),
]


def _table_node(t, full, maxcols=9):
    dd = T.DDT[t]
    color = MOD_COLOR[dd["module"]] if full else "#94A3B8"
    rows = [f'<TR><TD COLSPAN="3" BGCOLOR="{color}" ALIGN="LEFT"><FONT COLOR="white" POINT-SIZE="12"><B>{_e(t)}</B></FONT></TD></TR>']
    cols = dd["columns"]
    if not full:
        cols = [c for c in cols if c["key"] == "PK"]
    else:
        keyed = [c for c in cols if c["key"] == "PK" or c["key"].startswith("FK")]
        others = [c for c in cols if c not in keyed]
        room = max(0, maxcols - len(keyed))
        shown = keyed + others[:room]
        hidden = len(cols) - len(shown)
        order = {c["name"]: i for i, c in enumerate(cols)}
        cols = sorted(shown, key=lambda c: order[c["name"]])
    for c in cols:
        key = "PK" if c["key"] == "PK" else ("FK" if c["key"].startswith("FK") else "")
        ty = c["type"].replace(" (IDENTITY)", "")
        mark = f'<FONT POINT-SIZE="9" COLOR="#B45309"><B>{key}</B></FONT>' if key else ""
        name = f"<B>{_e(c['name'])}</B>" if key == "PK" else _e(c["name"])
        rows.append(f'<TR><TD ALIGN="LEFT" WIDTH="18">{mark}</TD>'
                    f'<TD ALIGN="LEFT" PORT="{_e(c["name"])}">{name}</TD><TD ALIGN="LEFT"><FONT POINT-SIZE="9" COLOR="{MUTED}">{_e(ty)}</FONT></TD></TR>')
    if full and hidden > 0:
        rows.append(f'<TR><TD COLSPAN="3" ALIGN="LEFT"><FONT POINT-SIZE="9" COLOR="{MUTED}"><I>… ещё столбцов: {hidden}</I></FONT></TD></TR>')
    return (f'  {t} [label=<<TABLE BORDER="0" CELLBORDER="1" CELLSPACING="0" CELLPADDING="3" COLOR="{LINE}" BGCOLOR="white">'
            + "".join(rows) + "</TABLE>>];\n")


RANKDIR = {"er_users": "LR", "er_catalog": "LR", "er_sales": "LR", "er_social_a": "BT", "er_social_b": "LR", "er_integration": "BT", "er_system": "BT"}


def er(key, out_dir):
    spec = next(g for g in ER_GROUPS if g[0] == key)
    _, _, tables, full = spec
    body = []
    for t in tables:
        body.append(_table_node(t, t in full))
    for t in tables:
        for fk in T.DDT[t]["fks"]:
            if fk["ref"] not in tables or not (t in full or fk["ref"] in full):
                continue
            style = {"CASCADE": "solid", "SET NULL": "dashed", "RESTRICT": "bold"}[fk["on_delete"].upper()]
            body.append(f'  {t} -> {fk["ref"]} [dir=both, arrowtail=crow, arrowhead=tee, style={style}, color="#475569", arrowsize=0.8, '
                        f'label="{fk["column"]}", fontsize=8.5, fontcolor="#6B7280"];\n')
    src = (f'digraph G {{\n graph [rankdir={RANKDIR[key]}, fontname="{FONT}", bgcolor="white", pad=0.2, nodesep=0.35, ranksep=1.0, splines=true];\n'
           f' node [fontname="{FONT}", shape=plaintext, fontsize=10.5, fontcolor="{INK}"];\n edge [fontname="{FONT}"];\n' + "".join(body) + "}\n")
    return _dot(src, out_dir, key)


if __name__ == "__main__":
    import sys
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/tzfig"
    print(architecture(out))
    for g in ER_GROUPS:
        print(er(g[0], out))
