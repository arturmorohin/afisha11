# -*- coding: utf-8 -*-
"""
Данные для документа UX. Всё, что можно взять из прототипа, берётся из него (navmap, theme, STATUS, снимки экранов,
инвентаризация интерфейса, протоколы проверок): текст документа не расходится с программой.

    python3 ux_data.py            # самопроверка: сверка названий в «ёлочках» с интерфейсом и исходным кодом
"""
import glob
import json
import os
import re
import sys
from collections import OrderedDict, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
UX = os.path.dirname(HERE)
PROTO = os.path.join(UX, "prototype")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
for p in (PROTO, os.path.join(PROTO, "tools"), HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from app import navmap                                  # noqa: E402
from app.theme import PALETTES                          # noqa: E402
from app.widgets.basic import STATUS                    # noqa: E402
import make_diagrams as md                              # noqa: E402
from screen_docs import S                               # noqa: E402

ROLE_IDS = [r[0] for r in navmap.ROLES]
ROLE_TITLE = {r[0]: r[1] for r in navmap.ROLES}
ROLE_DESC = {r[0]: r[2] for r in navmap.ROLES}
ROLE_SHORT = {"guest": "Гость", "user": "Польз.", "organizer": "Орг.", "moderator": "Мод.", "admin": "Админ."}
# в манифесте снимков роль может быть именем учётной записи
LOGIN_ROLE = {"marina": "user", "test_user": "user", "artur": "user", "sofia": "user", "elena": "organizer", "maxim": "moderator", "admin": "admin",
              "igor": "user"}
SECTIONS = md.SECTIONS
SEC_OF = md.SEC_OF
SEC_TITLE = md.SEC_TITLE
KIND_RU = {"page": "страница", "auth": "полноэкранная форма", "dialog": "модальное окно", "wizard": "пошаговый мастер", "error": "служебный экран"}
DIALOG_TITLE = {"save_filter": "Сохранить фильтр", "add_subscription": "Новая подписка", "template_edit": "Новый шаблон / Изменить шаблон",
                "catalog_edit": "Новая запись / Изменить запись справочника", "ticket_view": "Электронный билет", "review_edit": "Отзыв и оценка",
                "moderation_review": "Проверка отзыва"}

ROUTES = {r["id"]: r for r in navmap.ROUTES}
ROUTE_LIST = list(navmap.ROUTES)


def roles_of(r):
    return [x for x in ROLE_IDS if x in r["roles"]]


def code(rid):
    return ROUTES[rid]["code"]


def title(rid):
    return ROUTES[rid]["title"]


def dst_label(dst):
    """Подпись цели перехода для таблиц."""
    if dst == "BACK":
        return "Предыдущий экран"
    if dst.startswith("DIALOG:"):
        n = dst.split(":", 1)[1]
        return f"Окно «{DIALOG_TITLE.get(n, n)}»"
    return f"{code(dst)} {title(dst)}"


def src_label(src):
    return f"{code(src)} {title(src)}"


# ------------------------------------------------------------------------------------------------ переходы
def transitions():
    out = []
    for tid, src, action, dst, note in navmap.TRANSITIONS:
        out.append(dict(id=tid, src=src, action=action, dst=dst, note=note, section=SEC_OF[src]))
    return out


def transitions_by_src():
    d = defaultdict(list)
    for t in transitions():
        d[t["src"]].append(t)
    return d


def inbound():
    d = defaultdict(list)
    for t in transitions():
        if t["dst"] in ROUTES:
            d[t["dst"]].append(t)
    return d


def scenario_steps(idx):
    """Шаги сценария: [(маршрут, как попали)]. Для пары экранов без прямого перехода — глобальный переход через меню."""
    name, role, seq = navmap.SCENARIOS[idx]
    via_over = {
        ("profile", "recommendations"): "Боковое меню «Афиша → Рекомендации» (глобальный переход)",
        ("event_details", "subscriptions"): "Ссылка «Открыть подписки» во всплывающем уведомлении после подписки или пункт меню «Афиша → Подписки»",
        ("subscriptions", "notifications"): "Колокольчик в верхней панели (глобальный переход)",
        ("review_edit", "my_reviews"): "Боковое меню «Мои билеты → Мои отзывы и оценки» (после отправки отзыва окно закрывается)",
        ("admin_sync", "admin_cache"): "Боковое меню «Администрирование → Кеш API» или ссылка «Открыть кеш источника» на экране «Внешние API»",
        ("admin_cache", "admin_audit"): "Боковое меню «Администрирование → Журнал аудита» или плитка «Журнал аудита» на дашборде",
    }
    steps = []
    for i, rid in enumerate(seq):
        if i == 0:
            steps.append((rid, "Начало сценария", None))
            continue
        a = seq[i - 1]
        ts = [t for t in navmap.TRANSITIONS if t[1] == a and t[3] == rid]
        if ts:
            t = ts[0]
            steps.append((rid, f"{t[2]}" + (f" ({t[4]})" if t[4] else ""), t[0]))
        else:
            steps.append((rid, via_over.get((a, rid), "Боковое меню (глобальный переход)"), None))
    return name, role, steps


# ------------------------------------------------------------------------------------------------ палитры и контраст
def _lin(c):
    c /= 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(h):
    h = h.lstrip("#")[:6]
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast(a, b):
    la, lb = luminance(a), luminance(b)
    if la < lb:
        la, lb = lb, la
    return (la + 0.05) / (lb + 0.05)


# (подпись, цвет текста/элемента, фон, порог, где используется)
CONTRAST_PAIRS = [
    ("Основной текст на фоне окна", "text", "bg", 4.5, "все экраны"),
    ("Основной текст на карточке", "text", "card", 4.5, "карточки, формы, таблицы"),
    ("Заголовки H1/H2 на карточке", "primary", "card", 4.5, "заголовки экранов и диалогов"),
    ("Вторичный текст на фоне окна", "text2", "bg", 4.5, "подсказки, подписи, крупицы данных"),
    ("Вторичный текст на карточке", "text2", "card", 4.5, "подписи полей, вторичные данные"),
    ("Текст основной кнопки", "on_button", "button", 4.5, "основные кнопки"),
    ("Текст основной кнопки при наведении", "on_button", "button_hover", 4.5, "состояние :hover"),
    ("Текст основной кнопки при нажатии", "on_button", "button_press", 4.5, "состояние :pressed"),
    ("Текст акцентной кнопки", "on_accent", "accent", 4.5, "кнопка «Регистрация», счётчик уведомлений"),
    ("Текст акцентной кнопки при наведении", "on_accent", "accent_hover", 4.5, "состояние :hover"),
    ("Текст кнопки «Отклонить» (заливка)", "on_error", "error", 4.5, "опасное действие с заливкой"),
    ("Текст кнопки «Отклонить» при наведении", "on_error", "error_fg", 4.5, "состояние :hover"),
    ("Ссылка на карточке", "link", "card", 4.5, "ссылки-кнопки в карточках"),
    ("Ссылка на фоне окна", "link", "bg", 4.5, "ссылки вне карточек"),
    ("Ссылка при наведении на карточке", "link_hover", "card", 4.5, "состояние :hover"),
    ("Синяя ссылка на карточке", "info", "card", 4.5, "хлебные крошки, ссылки на объекты"),
    ("Текст ошибки на карточке", "error_fg", "card", 4.5, "сообщения под полями"),
    ("Метка «успех»", "success_fg", "success_bg", 4.5, "статусы «Оплачен», «Опубликовано»"),
    ("Метка «ошибка»", "error_fg", "error_bg", 4.5, "статусы «Отклонён», «Ошибка»"),
    ("Метка «предупреждение»", "warning_fg", "warning_bg", 4.5, "статусы «Ожидает оплаты», «Устарел»"),
    ("Метка «информация»", "info_fg", "info_bg", 4.5, "статусы «Завершён», вид INFO"),
    ("Метка «нейтральная»", "neutral_fg", "neutral_bg", 4.5, "статусы «Черновик», «Отменён»"),
    ("Метка «акцент»", "accent_fg", "accent_bg", 4.5, "статус «Возвращён»"),
    ("Баннер офлайн-режима", "banner_fg", "banner_bg", 4.5, "полоса «Нет связи с сервером»"),
    ("Заголовок таблицы", "neutral_fg", "card2", 4.5, "шапки таблиц"),
    ("Текст выбранного пункта меню / фишки", "primary", "selected", 4.5, "активный пункт меню, выбранная фишка"),
    ("Рамка фокуса / активного элемента", "focus", "card", 3.0, "кольцо фокуса, нижняя черта вкладки (элемент интерфейса, 3:1)"),
]


def contrast_table():
    rows = []
    for name, fg, bg, thr, use in CONTRAST_PAIRS:
        vals = {}
        for th in ("light", "dark"):
            P = PALETTES[th]
            vals[th] = contrast(P.get(fg, fg), P.get(bg, bg))
        rows.append(dict(name=name, fg=fg, bg=bg, thr=thr, use=use, light=vals["light"], dark=vals["dark"],
                         ok=vals["light"] >= thr and vals["dark"] >= thr))
    return rows


TOKEN_ROLE = OrderedDict([
    ("bg", "Фон окна"), ("card", "Карточки, поля ввода, диалоги"), ("card2", "Шапки таблиц, вторичные поверхности"),
    ("primary", "Заголовки, выбранные пункты (тёмно-синий)"), ("button", "Основная кнопка"), ("button_hover", "Основная кнопка: наведение"),
    ("button_press", "Основная кнопка: нажатие"), ("on_button", "Текст на основной кнопке"),
    ("accent", "Акцент (оранжевый): заливка акцентной кнопки"), ("accent_hover", "Акцент: наведение"), ("on_accent", "Текст на акценте"),
    ("link", "Цвет ссылок-кнопок"), ("link_hover", "Ссылки: наведение"),
    ("text", "Основной текст"), ("text2", "Вторичный текст"), ("border", "Границы и разделители"),
    ("success", "Успех (значки, полосы)"), ("error", "Ошибка (рамки, значки, опасная заливка)"), ("on_error", "Текст на опасной заливке"),
    ("warning", "Предупреждение"), ("info", "Информация, ссылки на объекты"), ("rating", "Звёзды рейтинга"), ("focus", "Кольцо фокуса"),
    ("hover", "Подсветка при наведении"), ("selected", "Выбранный элемент"),
    ("success_bg", "Фон метки «успех»"), ("success_fg", "Текст метки «успех»"), ("error_bg", "Фон метки «ошибка»"), ("error_fg", "Текст ошибки"),
    ("warning_bg", "Фон метки «предупреждение»"), ("warning_fg", "Текст метки «предупреждение»"), ("info_bg", "Фон метки «информация»"),
    ("info_fg", "Текст метки «информация»"), ("neutral_bg", "Фон нейтральной метки"), ("neutral_fg", "Текст нейтральной метки"),
    ("accent_bg", "Фон метки «акцент»"), ("accent_fg", "Текст метки «акцент»"), ("banner_bg", "Фон баннера офлайн"), ("banner_fg", "Текст баннера"),
])


# ------------------------------------------------------------------------------------------------ снимки экранов
def manifest():
    with open(os.path.join(UX, "screens", "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    for i, x in enumerate(m, 1):
        x["n"] = i
        x["path"] = os.path.join(UX, "screens", x["file"])
        x["role_id"] = x["role"] if x["role"] in ROLE_IDS else LOGIN_ROLE.get(x["role"], "user")
    return m


def inventory():
    with open(os.path.join(UX, "screens", "inventory.json"), encoding="utf-8") as f:
        return json.load(f)


def diagrams():
    with open(os.path.join(UX, "diagrams", "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    byid = {}
    for x in m:
        stem = x["file"].rsplit(".", 1)[0]
        key = stem.split("_")[0]
        if key == "D01":                      # две части схемы структуры: D01a (гость, пользователь) и D01b (остальные роли)
            key = "D01" + stem[-1]
        byid[key] = dict(x, path=os.path.join(UX, "diagrams", x["file"]))
    return byid


def protocols():
    out = {}
    P = os.path.join(UX, "protocols")
    with open(os.path.join(P, "navigation.json"), encoding="utf-8") as f:
        out["navigation"] = json.load(f)
    out["layout"] = {}
    for fn in sorted(glob.glob(os.path.join(P, "layout_*.json"))):
        with open(fn, encoding="utf-8") as f:
            out["layout"][os.path.basename(fn)[7:-5]] = json.load(f)
    return out


def lifecycles():
    rows = md.load_transitions()
    res = OrderedDict()
    for ent in ("order", "ticket", "event", "review", "import_job", "sync_operation"):
        rs = [r for r in rows if r["entity"] == ent]
        res[ent] = rs
    return res


# ------------------------------------------------------------------------------------------------ самопроверка названий
def source_blob():
    parts = []
    for fn in glob.glob(os.path.join(PROTO, "app", "**", "*.py"), recursive=True):
        with open(fn, encoding="utf-8") as f:
            parts.append(f.read())
    return "\n".join(parts)


def inventory_texts(inv):
    texts = set()

    def walk(o):
        if isinstance(o, str):
            texts.add(o)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(inv["shots"])
    return texts


def guillemets(s):
    return re.findall(r"«([^»]+)»", s)


def qa():
    inv = inventory()
    blob = source_blob()
    texts = inventory_texts(inv)
    blob_n = re.sub(r"\s+", " ", blob)
    bad = []

    def known(label):
        lab = label.strip()
        if lab in texts or any(lab in t for t in texts):
            return True
        if lab in blob_n:
            return True
        # подстановки вида N, «Название» и т. п.
        pieces = [p.strip(" ·—:,.") for p in re.split(r"\bN\b|\bM\b|…|\.\.\.|/|→|·", lab)]
        pieces = [p for p in pieces if len(p) >= 2]
        return bool(pieces) and all(p in blob_n or any(p in t for t in texts) for p in pieces)
    for rid, d in S.items():
        for field in ("purpose", "elements", "states", "keys"):
            v = d.get(field)
            items = [v] if isinstance(v, str) else (v or [])
            for it in items:
                for lab in guillemets(it):
                    if not known(lab):
                        bad.append((rid, field, lab, it[:100]))
    return bad


if __name__ == "__main__":
    m = manifest()
    print("снимков:", len(m), " маршрутов:", len(ROUTES), " переходов:", len(navmap.TRANSITIONS), " описаний экранов:", len(S))
    miss = [r for r in ROUTES if r not in S]
    print("маршруты без описания:", miss)
    for rid, d in S.items():
        shot = m[d["main"] - 1]
        if shot["route"] != rid:
            print("НЕСОВПАДЕНИЕ основного снимка:", rid, d["main"], shot["route"])
    bad = qa()
    print("названий в «ёлочках» не найдено ни в интерфейсе, ни в коде:", len(bad))
    for b in bad:
        print("  ", b)
    ct = contrast_table()
    print("пар цветов:", len(ct), " не проходят:", [(c["name"], round(c["light"], 2), round(c["dark"], 2)) for c in ct if not c["ok"]])
