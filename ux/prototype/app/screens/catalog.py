# -*- coding: utf-8 -*-
"""F05 Главная · F06 Каталог · F07 Карточка мероприятия · F08 Площадки · F09 Площадка (+ диалог «Сохранить фильтр»)"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QButtonGroup, QCheckBox, QLineEdit, QSpinBox

from .. import fmt, mock
from ..registry import dialog, page
from ..screen import Redirect, Screen
from ..widgets.basic import (STRETCH, ClickableFrame, Field, PageBar, Poster, Stars, badge, btn, card, card_grid, col, flow,
                             empty_state, hsep, lbl, line_edit, note, paginate, rating_row, row, search_edit, status_badge)
from ..widgets.charts import HBars
from ..widgets.dialogs import Dialog
from ..widgets.table import Col, DataTable
from .common import (AGES, SORTS, MapPlaceholder, TwoCol, availability, combo, date_filter, date_value, event_card,
                     event_or_404, heart_button, price_text, qdate, require_login, section, toggle_favorite, venue_button)


# ================================================================ F05 Главная
@page("home")
class HomeScreen(Screen):
    def build(self):
        db, u = self.db, self.s.user
        name = u["full_name"].split()[0] if u else None
        self.search = search_edit("Найти концерт, спектакль, лекцию, площадку…")
        self.search.setObjectName("home_search")
        self.search.returnPressed.connect(self.do_search)
        go_btn = btn("Найти", on=self.do_search)
        go_btn.setObjectName("btn_home_search")
        hero = card(lbl(f"Добрый день, {name}!" if name else "Афиша мероприятий", "h1"),
                    lbl("Концерты, спектакли, выставки и лекции в вашем городе. Ctrl+F — быстрый поиск.", "muted"),
                    row((self.search, 1), go_btn, spacing=8), spacing=10, margins=22)
        self.add(hero)
        self.bind("home.search", go_btn)

        # категории
        tiles = []
        for cid, cname in mock.CATEGORIES:
            n = len([e for e in db.public_events() if e["category_id"] == cid])
            t = ClickableFrame()
            t.setProperty("tile", "true")
            t.setObjectName(f"tile_{cid}")
            from PySide6.QtWidgets import QVBoxLayout
            lay = QVBoxLayout(t)
            lay.setContentsMargins(8, 8, 8, 10)
            lay.setSpacing(4)
            lay.addWidget(Poster(cname, cid, "", None, h=46, radius=8))
            lay.addWidget(lbl(cname, "h3"))
            lay.addWidget(lbl(f"{n} {fmt.plural(n, 'мероприятие', 'мероприятия', 'мероприятий')}", "small"))
            t.clicked.connect(lambda cid=cid: self.go("events", category_id=cid))
            tiles.append(t)
        sec, _ = section("Категории", "Все мероприятия", lambda: self.go("events"))
        self.add(sec, card_grid(tiles, min_w=210, gap=12, max_cols=4))
        self.bind("home.category", tiles[0])

        # ближайшие
        sec, link = section("Ближайшие мероприятия", "Каталог", lambda: self.go("events"))
        self.add(sec)
        cards = [event_card(self, e, "home.event" if i == 0 else "home.event") for i, e in enumerate(db.upcoming(6))]
        self.add(card_grid(cards, min_w=240))

        # рекомендации
        sec, link = section("Рекомендуем вам", "Все рекомендации", lambda: self.go("recommendations"))
        self.add(sec)
        self.bind("home.recommendations", link)
        if self.s.is_auth:
            recs = db.recommendations(u)[:3]
            rc = []
            for e, score, why in recs:
                rc.append(event_card(self, e, "home.event", why=why[0][1] if why else None))
            self.add(card_grid(rc, min_w=240) if rc else empty_state("Пока нет рекомендаций", "Укажите интересы в профиле, и мы подберём мероприятия.", "star_rate"))
        else:
            login = btn("Войти", on=lambda: self.go("recommendations"))
            self.add(note("Войдите, чтобы получать персональные рекомендации на основе ваших интересов, подписок и покупок.", "info",
                          "Рекомендации доступны после входа", action=login))

        # площадки
        sec, link = section("Популярные площадки", "Все площадки", lambda: self.go("venues"))
        self.add(sec)
        self.bind("home.venues", link)
        vs = sorted(db.venues.values(), key=lambda v: -db.venue_rating(v["id"])[1])[:4]
        vcards = []
        for v in vs:
            avg, n = db.venue_rating(v["id"])
            c = ClickableFrame()
            c.setProperty("tile", "true")
            from PySide6.QtWidgets import QVBoxLayout
            lay = QVBoxLayout(c)
            lay.setContentsMargins(14, 12, 14, 12)
            lay.setSpacing(4)
            lay.addWidget(lbl(v["name"], "h3", wrap=True))
            lay.addWidget(lbl(f"{db.city(v['city_id'])} · {v['address']}", "small", wrap=True))
            lay.addWidget(rating_row(avg, n if n else None, 13))
            c.clicked.connect(lambda vid=v["id"]: self.go("venue_details", venue_id=vid))
            vcards.append(c)
        self.add(card_grid(vcards, min_w=240))
        self.stretch()

    def do_search(self):
        self.go("events", q=self.search.text().strip())


# ================================================================ F06 Каталог
@page("events")
class EventsScreen(Screen):
    def build(self):
        db = self.db
        p = self.params
        self.page_no = 1
        self.mode = p.get("mode", "cards")
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda: self.apply(reset=True))

        self.cards_btn = btn("Карточки", "chip", checkable=True, checked=self.mode == "cards")
        self.table_btn = btn("Таблица", "chip", checkable=True, checked=self.mode == "table")
        grp = QButtonGroup(self)
        grp.setExclusive(True)
        grp.addButton(self.cards_btn)
        grp.addButton(self.table_btn)
        self.cards_btn.clicked.connect(lambda: self.set_mode("cards"))
        self.table_btn.clicked.connect(lambda: self.set_mode("table"))
        save = btn("Сохранить фильтр", "secondary", icon="filter", on=self.save_filter)
        save.setObjectName("btn_save_filter")
        self.header("Каталог мероприятий", "", row(self.cards_btn, self.table_btn, spacing=4), save)
        self.bind("events.save_filter", save)

        # --- панель фильтров
        self.search = search_edit("Название, площадка или категория (Ctrl+F)")
        self.search.setText(p.get("q", ""))
        self.search.setObjectName("events_search")
        live = getattr(self.ctx, "live", False)
        self.f_cat = combo([(None if live else 0, "Все категории")] + ([] if live else mock.CATEGORIES), p.get("category_id"))
        self.f_city = combo([(None if live else 0, "Все города")] + ([] if live else mock.CITIES), p.get("city_id"))
        self.f_int = combo([(None if live else 0, "Любой интерес")] + ([] if live else [(i, n) for i, n, _ in mock.INTERESTS]), p.get("interest_id"))
        self.f_from, self.f_to = date_filter("Дата с"), date_filter("Дата по")
        self.f_pfrom, self.f_pto = QSpinBox(), QSpinBox()
        for sp, tip in ((self.f_pfrom, "Цена от"), (self.f_pto, "Цена до")):
            sp.setRange(0, 100000)
            sp.setSingleStep(500)
            sp.setSpecialValueText("Любая")
            sp.setSuffix(" ₽")
            sp.setToolTip(tip)
        self.f_age = combo(AGES, 99)
        self.f_free = QCheckBox("Только с билетами")
        self.f_sort = combo(SORTS, "date")
        self.saved = combo([("", "Мои фильтры")] + [(i, f["name"]) for i, f in enumerate(self.saved_list())])
        self.reset_btn = btn("Сбросить", "ghost", on=self.reset)
        self.reset_btn.setObjectName("btn_reset")
        for w in (self.f_cat, self.f_city, self.f_int, self.f_age, self.f_sort):
            w.currentIndexChanged.connect(lambda *_: self.schedule())
        for w in (self.f_from, self.f_to):
            w.dateChanged.connect(lambda *_: self.schedule())
        for w in (self.f_pfrom, self.f_pto):
            w.valueChanged.connect(lambda *_: self.schedule())
        self.f_free.stateChanged.connect(lambda *_: self.schedule())
        self.search.textChanged.connect(lambda *_: self.schedule())
        self.saved.activated.connect(self.use_saved)
        panel = card(row((self.search, 3), (self.f_cat, 2), (self.f_city, 2), (self.f_int, 2), spacing=8),
                     row(Field("Дата с", self.f_from), Field("Дата по", self.f_to), Field("Цена от", self.f_pfrom),
                         Field("Цена до", self.f_pto), Field("Возраст", self.f_age), spacing=8),
                     row(self.f_free, STRETCH, lbl("Сортировка", "small"), self.f_sort, self.saved, self.reset_btn, spacing=8),
                     spacing=10, margins=14)
        self.add(panel)
        self.extra = {k: p.get(k, 0) for k in ("venue_id", "organizer_id")}     # скрытые фильтры (переход из подписок)
        self.extra_bar = row(spacing=8)
        self.add(self.extra_bar)
        self.refresh_extra()
        self.result_info = lbl("", "muted")
        self.add(self.result_info)
        self.box = col(spacing=12)
        self.add(self.box)
        self.pager = PageBar(0, db.settings["page_size"])
        self.pager.page_changed.connect(self.on_page)
        self.add(self.pager)
        self.stretch()
        self.apply(reset=True)

    # ---- состояние фильтров
    def saved_list(self):
        return self.db.saved_filters.get(self.s.uid, []) if self.s.is_auth else []

    def read_filters(self):
        return dict(q=self.search.text().strip(), category_id=self.f_cat.currentData(), city_id=self.f_city.currentData(),
                    interest_id=self.f_int.currentData(), date_from=date_value(self.f_from), date_to=date_value(self.f_to),
                    price_from=self.f_pfrom.value() or None, price_to=self.f_pto.value() or None,
                    age=None if self.f_age.currentData() == 99 else self.f_age.currentData(),
                    only_free=self.f_free.isChecked(), sort=self.f_sort.currentData(),
                    venue_id=self.extra["venue_id"], organizer_id=self.extra["organizer_id"])

    def refresh_extra(self):
        from ..screen import clear_layout
        clear_layout(self.extra_bar.layout())
        parts = []
        if self.extra["venue_id"]:
            parts.append("Площадка: " + self.db.venue(self.extra["venue_id"])["name"])
        if self.extra["organizer_id"]:
            parts.append("Организатор: " + self.db.organizer(self.extra["organizer_id"]))
        self.extra_bar.setVisible(bool(parts))
        for t in parts:
            self.extra_bar.layout().addWidget(badge(t, "info"))
        if parts:
            self.extra_bar.layout().addWidget(btn("Снять фильтр", "link", on=self.clear_extra))
        self.extra_bar.layout().addStretch(1)

    def clear_extra(self):
        self.extra = {"venue_id": 0, "organizer_id": 0}
        self.refresh_extra()
        self.apply(reset=True)

    def write_filters(self, f):
        widgets = [self.search, self.f_cat, self.f_city, self.f_int, self.f_from, self.f_to, self.f_pfrom, self.f_pto, self.f_age,
                   self.f_free, self.f_sort]
        for w in widgets:
            w.blockSignals(True)
        self.search.setText(f.get("q", ""))
        for cb, key, default in ((self.f_cat, "category_id", 0), (self.f_city, "city_id", 0), (self.f_int, "interest_id", 0),
                                 (self.f_sort, "sort", "date")):
            i = cb.findData(f.get(key, default))
            cb.setCurrentIndex(max(0, i))
        self.f_age.setCurrentIndex(max(0, self.f_age.findData(f.get("age") if f.get("age") is not None else 99)))
        self.f_from.setDate(qdate(f["date_from"]) if f.get("date_from") else self.f_from.minimumDate())
        self.f_to.setDate(qdate(f["date_to"]) if f.get("date_to") else self.f_to.minimumDate())
        self.f_pfrom.setValue(f.get("price_from") or 0)
        self.f_pto.setValue(f.get("price_to") or 0)
        self.f_free.setChecked(bool(f.get("only_free")))
        for w in widgets:
            w.blockSignals(False)
        self.extra = {k: f.get(k, 0) for k in ("venue_id", "organizer_id")}
        self.refresh_extra()

    def reset(self):
        self.write_filters({})
        self.saved.setCurrentIndex(0)
        self.apply(reset=True)

    def use_saved(self, idx):
        if idx <= 0:
            return
        f = self.saved_list()[self.saved.itemData(idx)]
        self.write_filters(f)
        self.apply(reset=True)
        self.ctx.info(f"Применён фильтр «{f['name']}»", timeout=3)

    def save_filter(self):
        if not require_login(self):
            return
        self.dlg("save_filter", filters=self.read_filters(), on_saved=self.refresh_saved)

    def refresh_saved(self):
        self.saved.clear()
        self.saved.addItem("Мои фильтры", "")
        for i, f in enumerate(self.saved_list()):
            self.saved.addItem(f["name"], i)

    def schedule(self):
        self.timer.start(140)

    def set_mode(self, mode):
        self.mode = mode
        self.render()

    def on_page(self, p):
        self.page_no = p
        self.render()

    def apply(self, reset=False):
        f = self.read_filters()
        self.results = self.db.search_events(**f)
        if reset:
            self.page_no = 1
        self.pager.set_total(len(self.results), self.page_no)
        n = len(self.results)
        self.result_info.setText(f"Найдено: {n} {fmt.plural(n, 'мероприятие', 'мероприятия', 'мероприятий')}" +
                                 (f" · сортировка: {dict(SORTS)[f['sort']].lower()}" if f["sort"] else ""))
        self.render()

    def render(self):
        from ..screen import clear_layout
        clear_layout(self.box.layout())
        page = self.results if getattr(self.ctx, "live", False) else paginate(self.results, self.pager.page, self.pager.size)
        if not self.results:
            self.box.layout().addWidget(empty_state("Ничего не найдено", "Измените условия поиска или сбросьте фильтры.",
                                                    "search", btn("Сбросить фильтры", on=self.reset)))
            return
        if self.mode == "cards":
            cards = [event_card(self, e, "events.open", "events.venue", "events.favorite", show_heart=not getattr(self.ctx, "live", False)) for e in page]
            self.box.layout().addWidget(card_grid(cards, min_w=250))
        else:
            rows = [dict(id=e["id"], title=e["title"], cat=self.db.category(e["category_id"]), at=e["starts_at"],
                         venue=self.db.venue(e["venue_id"])["name"], city=self.db.city(self.db.venue(e["venue_id"])["city_id"]),
                         price=self.db.min_price(e), rating=e["rating"], left=self.db.stock(e)) for e in page]
            self.table = DataTable([Col("title", "Название", 0, link=True), Col("cat", "Категория", 120),
                                    Col("at", "Начало", 140, fmt=fmt.dt), Col("venue", "Площадка", 160),
                                    Col("city", "Город", 110), Col("price", "Цена от", 90, "r", fmt=self.db.format_price if getattr(self.ctx, "live", False) else fmt.money),
                                    Col("rating", "Рейтинг", 80, "r", fmt=fmt.rating), Col("left", "Билетов", 80, "r")],
                                   activate="double")
            self.table.set_rows(rows)
            self.table.row_activated.connect(lambda r: self.go("event_details", event_id=r["id"]))
            self.bind("events.open", self.table)
            if getattr(self.ctx, "live", False):
                self.ctx.controller.configure_live_event_table(self.table)
            exp = btn("Экспорт выделенных строк", "secondary", icon="download", on=(lambda: self.ctx.controller.export_selected_events()) if getattr(self.ctx, "live", False) else (lambda: self.table.export_selected_dialog()))
            self.box.layout().addWidget(row((lbl("Shift+щелчок по заголовку — сортировка по нескольким столбцам; столбцы можно "
                                                 "перетаскивать и менять по ширине.", "small", wrap=True), 1), exp))
            self.box.layout().addWidget(self.table)

    def on_refresh(self):
        self.apply()


@dialog("save_filter")
def save_filter_dialog(ctx, params):
    d = Dialog(ctx.shell, "Сохранить фильтр", "Фильтр будет доступен в списке «Мои фильтры».", width=440, name="save_filter")
    name = line_edit("Например: Джаз в Москве", max_len=40)
    existing = ({str(ctx.controller.saved_filters.itemText(i)).lower() for i in range(1, ctx.controller.saved_filters.count())}
                if getattr(ctx, "live", False) else {f["name"].lower() for f in ctx.db.saved_filters.get(ctx.session.uid, [])})
    fld = Field("Название", name, rule=lambda: "Введите название" if not name.text().strip() else
                ("Фильтр с таким названием уже есть" if name.text().strip().lower() in existing else ""))
    f = params["filters"]
    parts = []
    if f.get("q"):
        parts.append(f"текст «{f['q']}»")
    if f.get("category_id"):
        parts.append(ctx.db.category(f["category_id"]))
    if f.get("city_id"):
        parts.append(ctx.db.city(f["city_id"]))
    if f.get("interest_id"):
        parts.append(ctx.db.interest(f["interest_id"]))
    if f.get("price_from") or f.get("price_to"):
        parts.append(f"цена {f.get('price_from') or 0}–{f.get('price_to') or '∞'} ₽")
    d.add(fld, lbl("Условия: " + (", ".join(parts) if parts else "без ограничений"), "small", wrap=True))

    def save():
        if not fld.check():
            return
        if getattr(ctx, "live", False):
            ctx.controller.save_filter(name.text().strip(), on_saved=d.accept)
            return
        ctx.db.saved_filters.setdefault(ctx.session.uid, []).append(dict(name=name.text().strip(), **f))
        d.accept()
        ctx.ok(f"Фильтр «{name.text().strip()}» сохранён.")
        if params.get("on_saved"):
            params["on_saved"]()
    ok = btn("Сохранить", on=save)
    ok.setObjectName("btn_dialog_save")
    d.buttons(btn("Отмена", "secondary", on=d.reject), ok)
    d.name_edit = name
    d.save_fn = save
    return d


# ================================================================ F07 Карточка мероприятия
@page("event_details")
class EventDetailsScreen(Screen):
    def build(self):
        db = self.db
        e = event_or_404(self)
        if e is None:
            raise Redirect("error_404")
        self.e = e
        v = db.venue(e["venue_id"])
        live = getattr(self.ctx, "live", False)
        if not live:
            db.log("INFO", f"http: GET /events/{e['id']} 200")

        # ----- левая колонка
        poster_cls = self.ctx.poster_class if live else Poster
        poster = poster_cls(e["title"], e["category_id"], db.category(e["category_id"]), e["starts_at"], h=200, radius=12)
        self.poster_widget = poster
        txt, kind = availability(db, e)
        self.detail_title = lbl(e["title"], "h1", wrap=True)
        if live:
            from PySide6.QtWidgets import QSizePolicy
            self.detail_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            self.detail_title.setTextFormat(Qt.PlainText)
        state_badge = badge(txt, kind)
        head = row((self.detail_title, 1), state_badge, spacing=10)
        if live:
            head.layout().setAlignment(state_badge, Qt.AlignTop)
        else:
            head.layout().setAlignment(Qt.AlignTop)
        vb = venue_button(self, e)
        self.bind("event_details.venue", vb)
        address = lbl(f"{db.city(v['city_id'])}, {v['address']}", "small", wrap=True)
        organizer = lbl(db.organizer(e["organizer_id"]), None, wrap=live)
        tags = [badge(db.category(e["category_id"]), "info")] + [badge(db.interest(i), "neutral") for i in e["interests"]]
        if live:
            for w in (address, organizer):
                w.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            for w in tags:
                w.setMaximumWidth(220); w.setWordWrap(True); w.setToolTip(w.text())
                w.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        info_rows = [
            ("Когда", lbl(db.detail_date(e) if live else fmt.long(e["starts_at"]) + f" — {fmt.t(e['ends_at'])}", None, wrap=live)),
            ("Где", col(vb, address, spacing=0)),
            ("Возраст", lbl(f"{e['age']}+" if e['age'] is not None else "Не указан", None)),
            ("Категория", flow(*tags, spacing=6) if live else row(*tags, STRETCH, spacing=6)),
            ("Организатор", organizer),
        ]
        grid = col(*[row(lbl(k, "small"), (w, 1), spacing=12) for k, w in info_rows], spacing=8)
        for r_ in grid.findChildren(type(grid)):
            pass
        for i in range(grid.layout().count()):
            grid.layout().itemAt(i).widget().layout().itemAt(0).widget().setFixedWidth(90)
        info = card(grid, margins=16)
        left_items = [poster, head, info]
        if live and self.ctx.poster_url:
            self.poster_button = btn("Загрузить афишу", "secondary", on=self.ctx.controller.load_poster)
            left_items.insert(1, self.poster_button)
        if e["status"] == "cancelled":
            left_items.insert(2, note("Мероприятие отменено." if live else "Организатор отменил мероприятие. Оплаченные заказы возвращены автоматически.", "error", "Мероприятие отменено"))
        if e["status"] == "draft":
            left_items.insert(2, note("Черновик виден только организатору и администратору. Опубликуйте мероприятие, чтобы открыть продажу.", "warning", "Не опубликовано"))
        self.detail_description = lbl(e["description"], None, wrap=True)
        if live:
            self.detail_description.setTextFormat(Qt.PlainText)
            self.detail_description.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        left_items.append(card(lbl("О мероприятии", "h3"), self.detail_description, margins=16))

        types = DataTable([Col("name", "Тип билета", 0), Col("price", "Цена", 110, "r", fmt=db.format_price if live else fmt.money),
                           Col("left", "Осталось", 100, "r"), Col("state", "Статус", 150, badge=lambda s: s)],
                          activate="double", multi_sort=False)
        types.set_rows([dict(name=t["name"], price=t["price"], left=max(0, t["total"] - t["sold"]),
                             state=("Распродано", "error") if t["total"] - t["sold"] <= 0 else
                             (("Мало билетов", "warning") if t["total"] - t["sold"] <= 20 else ("В продаже", "success")))
                        for t in e["types"]])
        self.ticket_table = types
        self.ticket_message = lbl("Загрузка…", "muted", wrap=True) if live else None
        if live:
            types.hide()
            types.setContextMenuPolicy(Qt.NoContextMenu)
            types.setWordWrap(True)
            types.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self.ctx.controller.configure_wrapping_table(types)
        left_items.append(card(lbl("Билеты", "h3"), self.ticket_message, types, margins=16))
        self.review_panel = self.reviews_block(e)
        left_items.append(self.review_panel)
        left = col(*left_items, spacing=14)
        self.detail_left = left

        # ----- правая колонка
        can_buy, why_not = self.can_buy(e)
        buy = btn("Купить билеты", icon="ticket", on=lambda: self.go("checkout", event_id=e["id"]), enabled=can_buy)
        buy.setMinimumHeight(40)
        buy.setObjectName("btn_buy")
        if not can_buy:
            buy.setToolTip(why_not)
        self.bind("event_details.buy", buy)
        fav_on = self.s.is_auth and db.is_fav(self.s.uid, e["id"])
        fav = btn("В избранном" if fav_on else "В избранное", "secondary", icon="favorite_fill" if fav_on else "favorite")
        fav.setObjectName("btn_fav")
        fav.clicked.connect(lambda: self.fav(e))
        if live:
            fav.setEnabled(False)
            fav.setToolTip("Избранное будет доступно в следующем блоке")
        self.bind("event_details.favorite", fav)
        sub = btn("Подписаться", "secondary", icon="tag", on=self.subscribe)
        sub.setObjectName("btn_subscribe")
        if live:
            sub.setEnabled(False)
            sub.setToolTip("Подписки будут доступны в следующем блоке")
        self.bind("event_details.subscribe", sub)
        ok_rev, why_rev = db.can_review(self.s.uid, e["id"]) if self.s.is_auth else (False, "Войдите, чтобы оставить отзыв")
        rev = btn("Оставить отзыв", "secondary", icon="edit", on=lambda: self.go("review_edit", event_id=e["id"]), enabled=ok_rev)
        rev.setObjectName("btn_review")
        if not ok_rev:
            rev.setToolTip(why_rev)
        self.bind("event_details.review", rev)
        total = db.capacity_total(e)
        sold = 0 if live else total - db.stock(e)
        from PySide6.QtWidgets import QProgressBar
        bar = QProgressBar()
        bar.setRange(0, max(1, total))
        bar.setValue(sold)
        bar.setTextVisible(False)
        self.ticket_stock_bar = bar
        self.ticket_stock_text = lbl("Загрузка остатка…" if live else f"Продано {fmt.num(sold)} из {fmt.num(total)} билетов", "small", wrap=live)
        self.detail_price = lbl(price_text(db, e), "big")
        if live: bar.hide()
        buy_card = card(self.detail_price, bar, self.ticket_stock_text, buy, row((fav, 1), (sub, 1), spacing=8), rev, spacing=10, margins=16)

        if live:
            self.weather_temp = lbl("", "big")
            self.weather_description = lbl("Загрузка прогноза…", "muted", wrap=True)
            self.weather_source = lbl("", "small", wrap=True)
            weather = card(lbl("Погода на дату мероприятия", "h3"),
                           row(self.weather_temp, (self.weather_description, 1), STRETCH), self.weather_source,
                           margins=16, spacing=6)
            self.map_image = self.ctx.map_class()
            self.map_image.setAccessibleName("Карта площадки")
            self.map_image.clear_image("Карта не загружена" if self.ctx.map_url else "Координаты площадки не указаны")
            self.map_load_button = btn("Загрузить карту", "secondary", on=self.ctx.controller.load_event_map,
                                       enabled=bool(self.ctx.map_tile))
            self.map_button = btn("Открыть карту в браузере", "secondary", on=self.ctx.controller.open_event_map,
                                  enabled=bool(self.ctx.map_url))
            mp = card(lbl("Как добраться", "h3"), self.map_image,
                      lbl(f"{v['name']}, {v['address']}", "small", wrap=True),
                      self.map_load_button, self.map_button, lbl("© OpenStreetMap contributors", "small", wrap=True), margins=16, spacing=8)
        else:
            w = db.weather(e)
            weather = card(lbl("Погода на дату мероприятия", "h3"),
                           row(lbl(w[0], "big"), lbl(w[1].capitalize(), "muted"), STRETCH),
                           lbl(f"Open-Meteo · данные от {mock.LAST_SYNC.strftime('%H:%M')}" + (" · из локальной копии" if self.s.offline else ""), "small"),
                           margins=16, spacing=6)
            mp = card(lbl("Как добраться", "h3"), MapPlaceholder(v["lat"], v["lon"]),
                      lbl(f"{v['name']}, {v['address']}", "small", wrap=True),
                      lbl("Координаты уточнены через Nominatim · © OpenStreetMap contributors", "small", wrap=True), margins=16, spacing=8)
        side = [buy_card, weather, mp]
        if live and self.ctx.source_info:
            self.source_button = btn("Открыть источник", "link", on=self.ctx.controller.open_event_source,
                                     enabled=bool(self.ctx.source_url))
            side.append(card(lbl("Источник данных", "h3"), lbl(self.ctx.source_info, "small", wrap=True),
                             self.source_button, margins=16, spacing=6))
        elif not live and e["source"] == "KudaGo":
            refresh = btn("Обновить из KudaGo", "link", on=lambda: self.ctx.info("Запрошены свежие данные у KudaGo (в прототипе — имитация).") if self.ctx.need_online("Обновление из KudaGo") else None)
            side.append(card(lbl("Источник данных", "h3"), row(badge("KudaGo", "accent"), lbl(f"данные от {fmt.dt(e['source_updated'])}", "small"), STRETCH),
                             lbl(e["source_url"], "small", wrap=True), refresh, margins=16, spacing=6))
        right = col(*side, spacing=14)
        self.outer.addWidget(TwoCol(left, right))
        self.stretch()

    def can_buy(self, e):
        if e["status"] != "published":
            return False, "Мероприятие недоступно для покупки"
        if self.db.stock(e) <= 0:
            return False, "Билеты распроданы"
        if e["starts_at"] < mock.NOW:
            return False, "Мероприятие уже началось"
        return True, ""

    def fav(self, e):
        if toggle_favorite(self, e) is not None:
            self.rebuild_keep()

    def rebuild_keep(self):
        self.on_refresh()

    def subscribe(self):
        if not require_login(self):
            return
        self.dlg("add_subscription", event_id=self.e["id"])

    def reviews_block(self, e):
        db = self.db
        hist = db.rating_hist(e["id"])
        items = [lbl("Рейтинг и отзывы", "h3")]
        if e["rating"]:
            rating = col(lbl(fmt.rating(e["rating"]), "big"), Stars(e["rating"], 16), lbl(f"{e['reviews_n']} {fmt.plural(e['reviews_n'], 'оценка', 'оценки', 'оценок')}", "small"), spacing=2)
            top = row(rating, (HBars([(f"{k} ★", hist[k], "rating") for k in (5, 4, 3, 2, 1)], label_w=40, row_h=24), 1), spacing=24) if hist is not None else rating
            items.append(top)
        else:
            unknown = getattr(self.ctx, "live", False) and e['_api'].get('rating_count') is None and db.summary.get('rating_count') is None
            items.append(lbl("Сводка оценок недоступна." if unknown else "Оценок пока нет. Отзыв могут оставить покупатели билетов после начала мероприятия.", "muted", wrap=True))
        mine = db.user_review(self.s.uid, e["id"]) if self.s.is_auth else None
        if mine and mine["status"] != "approved":
            t, k = ("Ваш отзыв на проверке у модератора", "info") if mine["status"] == "pending" else (f"Отзыв отклонён: {mine['reason']}", "error")
            items.append(note(t, k))
        revs = db.event_reviews(e["id"])[:4]
        if getattr(self.ctx, "live", False) and db.review_state:
            items.append(lbl(db.review_state, "muted", wrap=True))
        for r_ in revs:
            items.append(hsep())
            items.append(row(lbl(db.user_name(r_["user_id"]), "h3"), Stars(r_["rating"], 12), STRETCH, lbl(fmt.d(r_["created_at"]), "small"), spacing=8))
            items.append(lbl(r_["text"], None, wrap=True))
        if getattr(self.ctx, "live", False) and db.review_pages > 1:
            prev = btn("← Назад", "secondary", on=lambda: self.ctx.controller.load_reviews(db.review_page - 1), enabled=db.review_page > 1)
            nxt = btn("Вперёд →", "secondary", on=lambda: self.ctx.controller.load_reviews(db.review_page + 1), enabled=db.review_page < db.review_pages)
            items.append(row(prev, lbl(f"Страница {db.review_page} из {db.review_pages}", "small"), nxt, STRETCH))
        return card(*items, margins=16, spacing=10)


# ================================================================ F08 Площадки
@page("venues")
class VenuesScreen(Screen):
    def build(self):
        db = self.db
        self.search = search_edit("Название площадки или адрес (Ctrl+F)")
        self.f_city = combo([(0, "Все города")] + mock.CITIES, 0)
        self.header("Площадки", "Залы, арены и театры, где проходят мероприятия")
        self.add(card(row((self.search, 3), (self.f_city, 1), spacing=8), margins=14))
        self.table = DataTable([Col("name", "Название", 0, link=True), Col("city", "Город", 150), Col("address", "Адрес", 0),
                                Col("cap", "Вместимость", 120, "r", fmt=fmt.num), Col("rating", "Рейтинг", 90, "r", fmt=fmt.rating),
                                Col("events", "Мероприятий", 120, "r")], activate="double")
        self.table.row_activated.connect(lambda r_: self.go("venue_details", venue_id=r_["id"]))
        self.bind("venues.open", self.table)
        self.add(self.table)
        self.search.textChanged.connect(lambda *_: self.fill())
        self.f_city.currentIndexChanged.connect(lambda *_: self.fill())
        self.stretch()
        self.fill()

    def fill(self):
        db = self.db
        q = self.search.text().strip().lower()
        city = self.f_city.currentData()
        rows = []
        for v in db.venues.values():
            if city and v["city_id"] != city:
                continue
            if q and q not in v["name"].lower() and q not in v["address"].lower():
                continue
            avg, _ = db.venue_rating(v["id"])
            rows.append(dict(id=v["id"], name=v["name"], city=db.city(v["city_id"]), address=v["address"], cap=v["capacity"],
                             rating=avg, events=len(db.venue_events(v["id"]))))
        self.table.set_rows(rows)


# ================================================================ F09 Площадка
@page("venue_details")
class VenueDetailsScreen(Screen):
    def build(self):
        db = self.db
        v = db.venue(self.params.get("venue_id", 0))
        if v is None:
            raise Redirect("error_404")
        self.v = v
        avg, n = db.venue_rating(v["id"])
        sub = btn("Подписаться на площадку", "secondary", icon="tag", on=self.subscribe)
        sub.setObjectName("btn_subscribe")
        self.bind("venue_details.subscribe", sub)
        self.header(v["name"], f"{db.city(v['city_id'])} · {v['address']}", sub)
        evs = db.venue_events(v["id"])
        cards = [event_card(self, e, "venue_details.event") for e in evs]
        left = col(card(row(col(lbl("Вместимость", "small"), lbl(fmt.num(v["capacity"]) + " мест", "h3"), spacing=2),
                            col(lbl("Рейтинг площадки", "small"), rating_row(avg, n if n else None, 14), spacing=2),
                            col(lbl("Ближайших мероприятий", "small"), lbl(str(len(evs)), "h3"), spacing=2), STRETCH, spacing=40), margins=16),
                   lbl("Ближайшие мероприятия", "h2"),
                   card_grid(cards, min_w=240) if cards else empty_state("Мероприятий пока нет", "Подпишитесь на площадку, чтобы не пропустить анонсы.", "calendar"),
                   spacing=14)
        right = col(card(lbl("Расположение", "h3"), MapPlaceholder(v["lat"], v["lon"]), lbl(v["address"], "small", wrap=True),
                         lbl("Координаты определены через Nominatim (OpenStreetMap) и сохранены в кеше на 30 суток.", "small", wrap=True),
                         margins=16, spacing=8), spacing=14)
        self.add(TwoCol(left, right))
        self.stretch()

    def subscribe(self):
        if not require_login(self):
            return
        self.dlg("add_subscription", venue_id=self.v["id"])
