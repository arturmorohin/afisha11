# -*- coding: utf-8 -*-
"""
Снимки всех экранов прототипа «Афиша 11» для документа UX и приложения к ТЗ.

    QT_QPA_PLATFORM=offscreen python tools/make_screens.py [--out DIR] [--only подстрока,подстрока] [--sheets]

Что снимается: все 45 маршрутов (страницы, диалоги, ошибки), основные состояния (пусто, ошибки валидации, офлайн,
уведомления, подтверждения), шаги мастеров, вкладки профиля, тёмная тема, английский интерфейс, минимальное окно 1024×768.
Рядом с картинками пишется manifest.json (файл, код экрана, маршрут, роль, тема, состояние) — по нему строится каталог экранов.
"""
import argparse
import json
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtGui import QColor, QPainter  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from app import i18n, mock, navmap, theme  # noqa: E402
from app.screens import wizards  # noqa: E402
from app.screens.moderation import review_flags  # noqa: E402
from app.widgets import dialogs  # noqa: E402
from app.widgets.dialogs import ask, ask3, error_dialog  # noqa: E402
from check_navigation import Env  # noqa: E402  (то же окружение, что и в проверке навигации)

W, H = 1280, 860


class Shot:
    def __init__(self, name, role, route, params=None, *, state="", setup=None, pre=None, theme_name="light", size=(W, H), fit=False,
                 composite=False, wait=0, title=None, under=None):
        self.name, self.role, self.route, self.params = name, role, route, params or {}
        self.under = under                           # страница под диалогом: (маршрут, параметры)
        self.state, self.setup, self.pre, self.theme, self.size = state, setup, pre, theme_name, size
        self.fit, self.composite, self.wait = fit, composite, wait
        self.title = title


SHOTS = []


def add(*a, **kw):
    SHOTS.append(Shot(*a, **kw))


def code_of(route):
    return navmap.route(route)["code"]


# ------------------------------------------------------------------------------------------ вспомогательные действия
def chip(env, chips_attr, key):
    getattr(env.screen, chips_attr).btns[key].click()
    env.pump()


def fill_card(env, num="4242 4242 4242 4242"):
    s = env.screen
    s.e_num.setText(num.replace(" ", ""))
    s.e_exp.setText("12/30")
    s.e_cvc.setText("123")
    s.e_name.setText("IVAN PETROV")


def sold_out(env):
    for t in env.db.event(13)["types"]:
        t["sold"] = t["total"]


def flagged_review(env):
    env.db.reviews[2]["text"] = "Лучшее мероприятие!!! Подробности и скидки на https://example.com/promo — заходите, не пожалеете!!!"


def api_edit(env):
    env.screen.e_ttl.setValue(env.screen.e_ttl.value() + 15)
    env.pump()


def open_review_flagged(env):
    env.r.go("moderation")
    env.pump()
    flagged_review(env)
    env.r.go("moderation")
    env.pump()
    env.r.open_dialog("moderation_review", review_id=3, on_done=env.screen.on_refresh)


def toasts(env):
    env.ctx.ok("Мероприятие создано как черновик.", title="Сохранено")
    env.ctx.warn("Режим офлайн: изменения сохраняются в очередь.", title="Нет связи с сервером")
    env.ctx.err("Исправьте отмеченные поля — данные не сохранены.", title="Форма заполнена с ошибками")
    env.ctx.info("Данные обновлены.")


def conflict_dialog(env):
    env.fire(env.screen.binds["admin_sync.resolve"])


def sync_run(env):
    env.ctx.test_mode = True
    env.screen.run_sync()
    env.ctx.test_mode = False
    env.pump()


def go_step(n):
    def f(env):
        for _ in range(n):
            env.screen.b_next.click()
            env.pump()
    return f


def import_step(n):
    def f(env):
        env.screen.load(wizards.make_sample())
        env.pump()
        go_step(n)(env)
    return f


def editor_errors(env):
    s = env.screen
    s.e_title.setText("ТЗ")
    s.e_desc.setPlainText("коротко")
    s.save()
    env.pump()


def review_empty_submit(env):
    d = dialogs.OPEN[-1]
    d.submit_fn()
    env.pump()


def register_errors(env):
    s = env.screen
    s.e_login.setText("a!")
    s.e_email.setText("bad@")
    s.e_pw.setText("123")
    s.submit.click()
    env.pump()


def login_error(env):
    s = env.screen
    s.login_edit.setText("artur")
    s.pass_edit.setText("неверный")
    s.submit.click()
    env.pump()


def payment_fail(env):
    fill_card(env, "4000 0000 0000 0002")
    env.screen.pay_btn.click()
    QTest.qWait(1200)
    env.pump()


def show_confirm(env):
    ask(env.win, "Удалить мероприятие?", "«Тестовое мероприятие» переместится в корзину. Восстановить можно в течение 30 дней.",
        ok="Удалить", danger=True)


def show_unsaved(env):
    ask3(env.win, "Сохранить изменения?", "В форме есть несохранённые изменения. Сохранить их перед выходом?")


def show_error(env):
    error_dialog(env.win, "Не удалось загрузить мероприятия", "Источник KudaGo не ответил за 10 секунд. Показаны сохранённые данные, "
                 "актуальность — вчерашняя. Повторите запрос позже или проверьте подключение.",
                 details="GET https://kudago.com/public-api/v1.4/events/?page_size=100\nOSError: timed out (10 s)\nretry 3/3 failed",
                 on_retry=lambda: None, on_support=lambda: None)


def offline(env):
    env.s.set_offline(True)
    env.pump()


def tab(name):
    return lambda env: None


# ------------------------------------------------------------------------------------------ перечень снимков
def build_list():
    # --- авторизация
    add("login", "guest", "login")
    add("login", "guest", "login", state="ошибка входа", pre=login_error)
    add("register", "guest", "register")
    add("register", "guest", "register", state="ошибки полей", pre=register_errors)
    add("two_factor", "guest", "two_factor", setup=lambda e: setattr(e.s, "pending_user", e.db.user_by_login("admin")))
    add("password_change", "marina", "password_change", {"forced": 1}, state="обязательная смена")
    add("password_change", "user", "password_change", state="добровольная смена")
    # --- афиша
    add("home", "guest", "home", state="гость")
    add("home", "user", "home", state="пользователь", fit=True)
    add("events", "user", "events", fit=True)
    add("events", "user", "events", state="таблица", pre=lambda e: (e.screen.table_btn.click(), e.pump()))
    add("events", "user", "events", state="ничего не найдено", pre=lambda e: (e.screen.search.setText("zzzzzz"), QTest.qWait(500), e.pump()))
    add("events", "user", "events", state="сохранить фильтр", pre=lambda e: e.fire(e.screen.binds["events.save_filter"]), composite=True)
    add("event_details", "user", "event_details", {"event_id": 1}, fit=True)
    add("event_details", "user", "event_details", {"event_id": 13}, state="распродано", setup=sold_out)
    add("event_details", "user", "event_details", {"event_id": 20}, state="отменено")
    add("event_details", "user", "event_details", {"event_id": 16}, state="завершено, есть отзывы", fit=True)
    add("event_details", "guest", "event_details", {"event_id": 1}, state="гость")
    add("venues", "user", "venues")
    add("venue_details", "user", "venue_details", {"venue_id": 1}, fit=True)
    add("recommendations", "user", "recommendations", fit=True)
    add("favorites", "user", "favorites")
    add("favorites", "test_user", "favorites", state="пусто")
    add("subscriptions", "user", "subscriptions")
    add("subscriptions", "user", "subscriptions", state="новая подписка", pre=lambda e: e.fire(e.screen.binds["subscriptions.add"]), composite=True)
    # --- покупка
    add("checkout", "user", "checkout", {"event_id": 1}, state="выбор билетов",
        pre=lambda e: [sp.setValue(2) for sp in list(e.screen.spins.values())[:1]])
    add("payment", "user", "payment", {"order_id": 1004}, pre=lambda e: fill_card(e))
    add("payment", "user", "payment", {"order_id": 1004}, state="отказ банка", pre=payment_fail)
    add("order_done", "user", "order_done", {"order_id": 1003})
    add("my_orders", "user", "my_orders")
    add("my_orders", "test_user", "my_orders", state="пусто")
    add("order_details", "user", "order_details", {"order_id": 1004}, state="ожидает оплаты")
    add("order_details", "user", "order_details", {"order_id": 1003}, state="оплачен")
    add("order_details", "user", "order_details", {"order_id": 1006}, state="возвращён")
    add("my_tickets", "user", "my_tickets", fit=True)
    add("ticket_view", "user", "my_tickets", pre=lambda e: e.fire(e.screen.binds["my_tickets.show_code"]), composite=True)
    add("my_reviews", "user", "my_reviews", fit=True)
    add("review_edit", "user", "review_edit", {"event_id": 17}, state="пустая форма", composite=True,
        under=("event_details", {"event_id": 17}))
    add("review_edit", "user", "review_edit", {"event_id": 17}, state="ошибки полей", pre=review_empty_submit, composite=True,
        under=("event_details", {"event_id": 17}))
    add("notifications", "user", "notifications")
    for key, title in (("profile", "Профиль"), ("interests", "Интересы"), ("notifications", "Уведомления"), ("security", "Безопасность"),
                       ("interface", "Интерфейс"), ("hotkeys", "Горячие клавиши")):
        add("profile", "user", "profile", {"tab": key}, state="вкладка: " + title, fit=True)
    # --- организатор
    add("org_events", "organizer", "org_events", fit=True)
    add("event_editor", "organizer", "event_editor", state="новое мероприятие", fit=True)
    add("event_editor", "organizer", "event_editor", state="ошибки полей", pre=editor_errors, fit=True)
    add("event_editor", "organizer", "event_editor", {"event_id": 1}, state="опубликовано", fit=True)
    add("event_editor", "organizer", "event_editor", {"event_id": 16}, state="только просмотр", fit=True)
    add("event_sales", "organizer", "event_sales", {"event_id": 1}, fit=True)
    add("event_trash", "organizer", "event_trash")
    add("event_trash", "admin", "event_trash", state="администратор")
    add("import_wizard", "organizer", "import_wizard", state="шаг 1: файл не выбран")
    add("import_wizard", "organizer", "import_wizard", state="шаг 1: файл выбран", pre=import_step(0), fit=True)
    add("import_wizard", "organizer", "import_wizard", state="шаг 2: сопоставление", pre=import_step(1), fit=True)
    add("import_wizard", "organizer", "import_wizard", state="шаг 3: проверка", pre=import_step(2), fit=True)
    add("import_wizard", "organizer", "import_wizard", state="шаг 4: готово", pre=import_step(3), fit=True)
    add("export_wizard", "organizer", "export_wizard", state="шаг 1: данные")
    add("export_wizard", "organizer", "export_wizard", state="шаг 2: формат", pre=go_step(1), fit=True)
    add("export_wizard", "organizer", "export_wizard", state="шаг 3: готово", pre=go_step(2), fit=True)
    add("catalogs", "organizer", "catalogs", {"tab": "interests"}, fit=True)
    add("catalogs", "admin", "catalogs", {"tab": "venues"}, state="площадки", fit=True)
    add("templates", "organizer", "templates")
    add("templates", "organizer", "templates", state="шаблон", pre=lambda e: e.fire(e.screen.binds["templates.create"]), composite=True)
    # --- модерация
    add("moderation", "moderator", "moderation", fit=True)
    add("moderation", "moderator", "moderation", state="опубликованные", pre=lambda e: chip(e, "chips", "approved"))
    add("moderation_review", "moderator", "moderation", state="отзыв с подозрительными признаками", pre=open_review_flagged, composite=True)
    # --- администратор
    add("admin_dashboard", "admin", "admin_dashboard", fit=True)
    add("admin_users", "admin", "admin_users", fit=True)
    add("admin_user_card", "admin", "admin_user_card", {"user_id": 2}, fit=True)
    add("admin_user_card", "admin", "admin_user_card", {"user_id": 5}, state="своя учётная запись", fit=True)
    add("admin_api", "admin", "admin_api", fit=True)
    add("admin_api", "admin", "admin_api", {"source_id": 4}, state="источник отключён", fit=True)
    add("admin_api", "admin", "admin_api", state="есть изменения", pre=api_edit, fit=True)
    add("admin_cache", "admin", "admin_cache", fit=True)
    add("admin_sync", "admin", "admin_sync", fit=True)
    add("admin_sync", "admin", "admin_sync", state="конфликт версий", pre=conflict_dialog, composite=True)
    add("admin_sync", "admin", "admin_sync", state="после запуска", pre=sync_run, fit=True)
    add("admin_audit", "admin", "admin_audit", fit=True)
    add("admin_logs", "admin", "admin_logs", fit=True)
    add("admin_settings", "admin", "admin_settings", fit=True)
    # --- служебные
    add("error_403", "user", "admin_users", state="пользователь открыл админ-раздел")
    add("error_404", "user", "event_details", {"event_id": 999}, state="мероприятие не найдено")
    add("error_500", "user", "error_500")
    # --- состояния оболочки
    add("home", "user", "home", state="офлайн-режим", pre=offline)
    add("org_events", "organizer", "org_events", state="офлайн-режим", pre=offline)
    add("events", "user", "events", state="всплывающие уведомления", pre=toasts, wait=250)
    add("events", "user", "events", state="подтверждение действия", pre=show_confirm, composite=True)
    add("event_editor", "organizer", "event_editor", {"event_id": 1}, state="несохранённые изменения",
        pre=lambda e: (e.screen.e_title.setText("Би-2: Большой концерт (обновлено)"), e.pump(), show_unsaved(e)), composite=True)
    add("events", "user", "events", state="диалог ошибки", pre=show_error, composite=True)
    add("events", "user", "events", state="справка по горячим клавишам", pre=lambda e: e.win.show_hotkeys(), composite=True)
    # --- тёмная тема
    for rt, role, params in (("home", "user", {}), ("events", "user", {}), ("event_details", "user", {"event_id": 1}), ("checkout", "user", {"event_id": 1}),
                             ("my_tickets", "user", {}), ("org_events", "organizer", {}), ("event_editor", "organizer", {"event_id": 1}),
                             ("moderation", "moderator", {}), ("admin_dashboard", "admin", {}), ("admin_settings", "admin", {})):
        add(rt, role, rt, params, state="тёмная тема", theme_name="dark", fit=True)
    add("login", "guest", "login", state="тёмная тема", theme_name="dark")
    add("moderation_review", "moderator", "moderation", state="тёмная тема, диалог", theme_name="dark", pre=open_review_flagged, composite=True)
    # --- минимальный размер окна
    for rt, role, params in (("events", "user", {}), ("event_details", "user", {"event_id": 1}), ("checkout", "user", {"event_id": 1}),
                             ("order_details", "user", {"order_id": 1003}), ("venue_details", "user", {"venue_id": 1}),
                             ("event_editor", "organizer", {"event_id": 1}), ("event_sales", "organizer", {"event_id": 1}),
                             ("admin_dashboard", "admin", {}), ("admin_users", "admin", {}), ("admin_user_card", "admin", {"user_id": 2}),
                             ("admin_api", "admin", {}), ("admin_cache", "admin", {}), ("admin_sync", "admin", {})):
        add(rt, role, rt, params, state="окно 1024×768", size=(1024, 768))
    # --- английский интерфейс
    add("home", "user", "home", state="English", pre=lambda e: (e.win.toggle_lang(), e.pump()))
    add("admin_dashboard", "admin", "admin_dashboard", state="English", pre=lambda e: (e.win.toggle_lang(), e.pump()))


# ------------------------------------------------------------------------------------------ выполнение
def slug(s):
    out = []
    for ch in s.lower():
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "_":
            out.append("_")
    return "".join(out).strip("_")


TR = str.maketrans({"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l",
                    "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh",
                    "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"})


def fit_height(env, size, maxh=1900):
    """Высота окна по содержимому: экран показывается целиком (для форм и длинных списков)."""
    env.win.resize(size[0], maxh)
    env.pump(6)
    scr = env.screen
    need = scr.height() if scr is not None else 0
    chrome = env.win.height() - env.win.scroll.viewport().height()
    h = max(640, min(maxh, need + chrome + 34))
    env.win.resize(size[0], h)
    env.pump(6)


def grab(env, shot):
    win = env.win
    pm = win.grab()
    if shot.composite and dialogs.OPEN:
        d = dialogs.OPEN[-1]
        env.pump()
        dpm = d.grab()
        p = QPainter(pm)
        p.fillRect(pm.rect(), QColor(0, 0, 0, 118))
        x = (pm.width() - dpm.width()) // 2
        y = max(36, (pm.height() - dpm.height()) // 2)
        p.setPen(QColor(0, 0, 0, 90))
        p.drawRect(x - 1, y - 1, dpm.width() + 1, dpm.height() + 1)
        p.drawPixmap(x, y, dpm)
        p.end()
    return pm


def prepare(env, shot, fit=None):
    """Привести окружение в состояние снимка: роль, тема, язык, размер окна, экран, действия (без самого снимка)."""
    env.reset()
    env.ctx.test_mode = False
    dialogs.TEST["auto_confirm"] = False
    want_dark = shot.theme == "dark"
    if theme.is_dark() != want_dark:
        theme.apply(env.app, shot.theme)
        env.s.theme = shot.theme
    if env.s.lang != "ru":
        env.s.lang = "ru"
        i18n.set_lang("ru")
    env.win.resize(*shot.size)
    env.pump()
    if shot.role != "guest":
        env.login(shot.role)
    if shot.setup:
        shot.setup(env)
    if shot.under:
        env.open(shot.under[0], **shot.under[1])
    env.open(shot.route, **shot.params)
    if shot.pre:
        shot.pre(env)
    env.pump(6)
    if shot.wait:
        QTest.qWait(shot.wait)
    if (shot.fit if fit is None else fit) and not dialogs.OPEN:
        fit_height(env, shot.size)
    env.pump(4)


def take(env, shot, out_dir, index):
    prepare(env, shot)
    pm = grab(env, shot)
    if env.errors:
        raise RuntimeError(env.errors[0].strip().splitlines()[-1])
    code = code_of(shot.name)
    base = f"{index:03d}_{code}_{shot.name}" + (f"__{slug(shot.state.lower().translate(TR))}" if shot.state else "")
    base += "__dark" if shot.theme == "dark" and "dark" not in base else ""
    path = os.path.join(out_dir, base + ".png")
    pm.save(path)
    d = dict(file=os.path.basename(path), code=code, route=shot.name, title=navmap.route(shot.name)["title"], role=shot.role, theme=shot.theme,
             state=shot.state, size=[pm.width(), pm.height()])
    return d


def contact_sheets(out_dir, manifest, per=12, cols=3, cell_w=620):
    from PIL import Image, ImageDraw
    sheets = []
    for i in range(0, len(manifest), per):
        chunk = manifest[i:i + per]
        imgs = []
        for m in chunk:
            im = Image.open(os.path.join(out_dir, m["file"])).convert("RGB")
            k = cell_w / im.width
            imgs.append((m, im.resize((cell_w, max(1, int(im.height * k)))), ))
        rows = [imgs[j:j + cols] for j in range(0, len(imgs), cols)]
        heights = [max(im.height for _, im in r) + 24 for r in rows]
        sheet = Image.new("RGB", (cols * (cell_w + 12) + 12, sum(heights) + 12), (60, 64, 72))
        d = ImageDraw.Draw(sheet)
        y = 12
        for r, hh in zip(rows, heights):
            for j, (m, im) in enumerate(r):
                x = 12 + j * (cell_w + 12)
                d.text((x, y), f"{m['file'][:70]}", fill=(255, 255, 255))
                sheet.paste(im, (x, y + 16))
            y += hh
        p = os.path.join(out_dir, f"_sheet_{i // per + 1:02d}.png")
        sheet.save(p)
        sheets.append(p)
    return sheets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(ROOT_DIR())), "screens"))
    ap.add_argument("--only", default="")
    ap.add_argument("--sheets", action="store_true", help="склеить контрольные листы _sheet_NN.png")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    for f in os.listdir(a.out):
        if f.endswith(".png") and not a.only:
            os.remove(os.path.join(a.out, f))
    build_list()
    only = [x.strip() for x in a.only.split(",") if x.strip()]
    env = Env()
    manifest, fails = [], []
    t0 = time.time()
    for i, shot in enumerate(SHOTS, 1):
        key = f"{shot.name} {shot.state} {shot.role}"
        if only and not any(o in key for o in only):
            continue
        try:
            m = take(env, shot, a.out, i)
            manifest.append(m)
            print(f"{i:3d} {m['file']}  {m['size'][0]}×{m['size'][1]}")
        except Exception as ex:                                              # noqa: BLE001
            fails.append((key, str(ex)))
            print(f"{i:3d} ОШИБКА {key}: {ex}")
    env.reset()
    with open(os.path.join(a.out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    if a.sheets:
        for p in contact_sheets(a.out, manifest):
            print("лист:", p)
    covered = {m["route"] for m in manifest if m["route"] in navmap.ROUTE_IDS}
    covered |= {m["route"] for m in manifest}
    missing = [r["id"] for r in navmap.ROUTES if r["id"] not in covered and not only]
    print(f"\nСнимков: {len(manifest)}, ошибок: {len(fails)}, время {time.time() - t0:.0f} с")
    if missing:
        print("Нет снимка для маршрутов:", ", ".join(missing))
    return 1 if fails or missing else 0


def ROOT_DIR():
    return HERE


if __name__ == "__main__":
    sys.exit(main())
