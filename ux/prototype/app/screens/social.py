# -*- coding: utf-8 -*-
"""F10 Рекомендации · F11 Избранное · F12 Подписки (+ диалог «Новая подписка») · F20 Мои отзывы · F21 Отзыв и оценка (диалог) ·
F22 Уведомления · F23 Профиль и настройки"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QKeySequenceEdit, QLabel, QProgressBar, QSlider,
                               QTextEdit, QVBoxLayout, QWidget)

from .. import fmt, mock, theme
from ..i18n import role_name
from ..registry import dialog, page
from ..screen import Screen, clear_layout
from ..widgets.basic import (STRETCH, ChipGroup, ClickableFrame, Field, RatingInput, Stars, Switch, Tabs, badge, btn,
                             card, card_grid, col, empty_state, hsep, icon_btn, lbl, line_edit, note, row, search_edit,
                             status_text)
from ..widgets.dialogs import Dialog, ask
from ..widgets.table import Col, DataTable
from .common import combo, event_card


def cell(widget, center=False):
    """Положить виджет в ячейку таблицы с отступами и выравниванием."""
    host = QWidget()
    lay = QHBoxLayout(host)
    lay.setContentsMargins(8, 0, 8, 0)
    if center:
        lay.addWidget(widget, 0, Qt.AlignHCenter | Qt.AlignVCenter)
    else:
        lay.addWidget(widget, 0, Qt.AlignVCenter)
        lay.addStretch(1)
    return host


class GuardedDialog(Dialog):
    """Диалог, который просит подтвердить закрытие, если в нём есть несохранённый ввод (Esc, крестик, «Отмена»)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.dirty = lambda: False
        self._force = False

    def reject(self):
        if self.dirty() and not self._force:
            ask(self, "Закрыть без сохранения?", "Введённый текст будет потерян.", ok="Закрыть", cancel="Остаться",
                danger=True, on_yes=self.discard)
            return
        super().reject()

    def discard(self):
        self._force = True
        QDialog.reject(self)


# ================================================================ диалог «Новая подписка»
SUB_KINDS = [("category", "Категория"), ("interest", "Интерес"), ("venue", "Площадка"), ("organizer", "Организатор")]
KIND_BADGE = {"category": ("Категория", "info"), "interest": ("Интерес", "accent"), "venue": ("Площадка", "success"),
              "organizer": ("Организатор", "neutral")}


def sub_targets(db, kind):
    if kind == "category":
        return list(mock.CATEGORIES)
    if kind == "interest":
        return [(i, n) for i, n, _ in mock.INTERESTS]
    if kind == "venue":
        return [(v["id"], v["name"]) for v in db.venues.values()]
    return list(mock.ORGANIZERS)


@dialog("add_subscription")
def add_subscription_dialog(ctx, params):
    db = ctx.db
    d = Dialog(ctx.shell, "Новая подписка", "Сообщим, когда появятся новые мероприятия по выбранному признаку.", width=470,
               name="add_subscription")
    preset = {}                       # вид -> подставляемое значение
    first = "category"
    if params.get("venue_id"):
        preset = {"venue": params["venue_id"]}
        first = "venue"
    elif params.get("event_id"):
        e = db.event(params["event_id"])
        preset = {"category": e["category_id"], "interest": (e["interests"] or [mock.INTERESTS[0][0]])[0],
                  "venue": e["venue_id"], "organizer": e["organizer_id"]}
        first = "organizer"
    kinds = ChipGroup(SUB_KINDS, multi=False, selected=[first])
    target = combo(sub_targets(db, first), preset.get(first))
    target.setObjectName("sub_target")
    err = lbl("", "error", wrap=True)
    err.setVisible(False)

    def refill():
        kind = (kinds.selected or [first])[0]
        target.blockSignals(True)
        target.clear()
        for val, text in sub_targets(db, kind):
            target.addItem(text, val)
        if kind in preset:
            target.setCurrentIndex(max(0, target.findData(preset[kind])))
        target.blockSignals(False)
        err.setVisible(False)
    kinds.changed.connect(refill)
    d.add(Field("Тип подписки", kinds), Field("На что подписаться", target), err)

    def save():
        kind = (kinds.selected or [first])[0]
        tid = target.currentData()
        try:
            s = db.add_sub(ctx.session.uid, kind, tid)
        except mock.MockError as ex:
            err.setText(str(ex))
            err.setVisible(True)
            return
        db.audit_add(ctx.session.user["login"], "INSERT", "subscription", s["id"], "—", f"{kind}_id={tid}")
        d.accept()
        if not ctx.queued("subscription", "INSERT", f"{kind}_id={tid}"):
            ctx.ok(f"Вы подписались: {db.sub_target_name(s)}.", title="Подписка оформлена",
                   action=("Открыть подписки", lambda: ctx.router.go("subscriptions")))
        ctx.session.touch()
        if params.get("on_saved"):
            params["on_saved"]()
    ok = btn("Подписаться", on=save)
    ok.setObjectName("btn_dialog_save")
    d.buttons(btn("Отмена", "secondary", on=d.reject), ok)
    d.kinds, d.target, d.save_fn = kinds, target, save
    return d


# ================================================================ F10 Рекомендации
@page("recommendations")
class RecommendationsScreen(Screen):
    def build(self):
        db, u = self.db, self.s.user
        recs = db.recommendations(u)
        hidden = db.hidden_recs.get(u["id"], set())
        tune = btn("Настроить интересы", "secondary", icon="settings", on=lambda: self.go("profile", tab="interests"))
        tune.setObjectName("btn_interests")
        self.bind("recommendations.interests", tune)
        recalc = icon_btn("refresh", "Пересчитать рекомендации", self.recalc)
        recalc.setObjectName("btn_recalc")
        self.header("Рекомендации для вас",
                    f"Подборка по интересам, подпискам, рейтингу и популярности · пересчитано в {mock.LAST_RECO.strftime('%H:%M')}"
                    + (" · из локальной копии" if self.s.offline else ""), tune, recalc)
        self.add(lbl("Совпадение = интересы (до 40) + подписки (20) + рейтинг (до 20) + популярность (до 20) + ваш город (5). "
                     "Скрытые мероприятия в подборку не возвращаются.", "small", wrap=True))
        if hidden:
            back = btn(f"Вернуть скрытые ({len(hidden)})", "link", on=self.unhide)
            back.setObjectName("btn_unhide")
            self.add(row(back, STRETCH))
        if not recs:
            act = btn("Настроить интересы", on=lambda: self.go("profile", tab="interests"))
            self.bind("recommendations.interests", act)
            self.add(empty_state("Пока нечего рекомендовать", "Добавьте интересы в профиле или оформите подписки — подборка "
                                 "появится сразу.", "star_rate", act))
            self.stretch()
            return
        cards = []
        for e, score, why in recs:
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(score)
            bar.setTextVisible(False)
            bar.setFixedHeight(8)
            reasons = col(*[lbl("• " + t, "small", wrap=True) for _, t in why[:3]], spacing=2)
            dismiss = btn("Не интересно", "ghost", icon="close", icon_size=14, on=lambda e=e: self.dismiss(e))
            dismiss.setObjectName(f"dismiss_{e['id']}")
            self.bind("recommendations.dismiss", dismiss)
            extra = col(row(lbl("Совпадение", "small"), (bar, 1), lbl(f"{score}%", "h3"), spacing=8),
                        lbl("Почему рекомендуем", "h3"), reasons, dismiss, spacing=6)
            cards.append(event_card(self, e, "recommendations.open", extra=extra))
        self.add(card_grid(cards, min_w=290))
        self.stretch()

    def dismiss(self, e):
        uid = self.s.uid
        self.db.hidden_recs.setdefault(uid, set()).add(e["id"])
        if not self.ctx.queued("recommendation", "HIDE", f"event_id={e['id']}"):
            self.ctx.ok("Рекомендация скрыта. Мы учтём это в следующих подборках.",
                        action=("Отменить", lambda: (self.db.hidden_recs[uid].discard(e["id"]), self.on_refresh())))
        self.on_refresh()

    def unhide(self):
        self.db.hidden_recs[self.s.uid] = set()
        self.ctx.ok("Скрытые рекомендации возвращены в подборку.", timeout=3)
        self.on_refresh()

    def recalc(self):
        if not self.ctx.need_online("Пересчёт рекомендаций"):
            return
        mock.LAST_RECO = mock.NOW
        self.db.log("INFO", f"reco: пересчёт рекомендаций user={self.s.uid}")
        self.ctx.ok("Рекомендации пересчитаны.", timeout=3)
        self.on_refresh()


# ================================================================ F11 Избранное
@page("favorites")
class FavoritesScreen(Screen):
    def build(self):
        favs = sorted(self.db.favs(self.s.uid), key=lambda e: (e["starts_at"] < mock.NOW, e["starts_at"]))
        self.favs = favs
        self.search = search_edit("Поиск в избранном (Ctrl+F)")
        self.search.setObjectName("fav_search")
        self.search.textChanged.connect(lambda *_: self.render())
        soon = len([e for e in favs if e["starts_at"] >= mock.NOW])
        self.header("Избранное", f"{len(favs)} {fmt.plural(len(favs), 'мероприятие', 'мероприятия', 'мероприятий')}"
                    f" · предстоящих: {soon}")
        if favs:
            self.add(row((self.search, 1), STRETCH))
        self.box = col(spacing=12)
        self.add(self.box)
        self.stretch()
        self.render()

    def render(self):
        clear_layout(self.box.layout())
        q = self.search.text().strip().lower()
        shown = [e for e in self.favs if q in e["title"].lower()]
        if not self.favs:
            go = btn("К каталогу", on=lambda: self.go("events"))
            self.bind("favorites.catalog", go)
            self.box.layout().addWidget(empty_state("В избранном пока пусто", "Нажмите ♥ на карточке мероприятия, чтобы вернуться к нему позже.",
                                                    "favorite", go))
            return
        if not shown:
            self.box.layout().addWidget(empty_state("Ничего не найдено", "Измените запрос.", "search"))
            return
        cards = []
        for e in shown:
            rm = btn("Убрать", "secondary", icon="delete", icon_size=14, on=lambda e=e: self.remove(e))
            rm.setObjectName(f"remove_{e['id']}")
            self.bind("favorites.remove", rm)
            cards.append(event_card(self, e, "favorites.open", extra=rm, show_heart=False))
        self.box.layout().addWidget(card_grid(cards, min_w=250))

    def remove(self, e):
        uid = self.s.uid
        self.db.toggle_fav(uid, e["id"])
        if not self.ctx.queued("favorite", "DELETE", f"event_id={e['id']}"):
            self.ctx.ok("Удалено из избранного", action=("Отменить", lambda: (self.db.toggle_fav(uid, e["id"]), self.on_refresh())))
        self.s.touch()
        self.on_refresh()


# ================================================================ F12 Подписки
@page("subscriptions")
class SubscriptionsScreen(Screen):
    def build(self):
        subs = self.db.user_subs(self.s.uid)
        active = len([s for s in subs if s["active"]])
        add = btn("Добавить подписку", icon="add", on=self.add_sub, shortcut_hint="Ctrl+N")
        add.setObjectName("btn_add_sub")
        self.bind("subscriptions.add", add)
        self.header("Подписки", f"Активных: {active} из {len(subs)}. О новых мероприятиях по подпискам придёт уведомление.", add)
        self.table = DataTable([
            Col("kind", "Тип", 150, badge=lambda k: KIND_BADGE[k]),
            Col("id", "Объект", 0, widget=self.target_cell, export=False),
            Col("created_at", "Создана", 110, fmt=fmt.d),
            Col("active", "Активна", 90, "c", widget=self.active_cell, export=False),
            Col("id", "", 60, "c", widget=self.delete_cell, export=False)], multi_sort=False)
        self.table.set_rows(subs)
        if subs:
            self.add(self.table)
        else:
            self.add(empty_state("Подписок пока нет", "Подпишитесь на категорию, интерес, площадку или организатора.", "tag", add))
        self.add(note("Уведомления о новых мероприятиях можно отключить в «Профиль и настройки → Уведомления».", "info"))
        self.stretch()

    def add_sub(self):
        self.dlg("add_subscription", on_saved=self.on_refresh)

    def create_new(self):
        self.add_sub()
        return True

    # ---- ячейки таблицы
    def target_cell(self, s):
        b = btn(self.db.sub_target_name(s), "link", on=lambda s=s: self.open_target(s))
        b.setToolTip("Показать мероприятия")
        b.setObjectName(f"target_{s['id']}")
        self.bind("subscriptions.target", b)
        return cell(b)

    def active_cell(self, s):
        sw = Switch(s["active"], on_change=lambda on, s=s: self.toggle(s, on))
        sw.setObjectName(f"switch_{s['id']}")
        sw.setToolTip("Подписка активна" if s["active"] else "Подписка отключена")
        self.bind("subscriptions.toggle", sw)
        return cell(sw, center=True)

    def delete_cell(self, s):
        b = icon_btn("delete", "Удалить подписку", lambda s=s: self.remove(s), color="error")
        b.setObjectName(f"delete_{s['id']}")
        self.bind("subscriptions.delete", b)
        return cell(b, center=True)

    def open_target(self, s):
        key = {"category": "category_id", "interest": "interest_id", "venue": "venue_id", "organizer": "organizer_id"}[s["kind"]]
        self.go("events", **{key: s["target_id"]})

    def toggle(self, s, on):
        s["active"] = on
        self.db.audit_add(self.s.user["login"], "UPDATE", "subscription", s["id"], f"active={str(not on).lower()}", f"active={str(on).lower()}")
        if not self.ctx.queued("subscription", "UPDATE", f"id={s['id']}, active={str(on).lower()}"):
            self.ctx.ok("Подписка включена." if on else "Подписка отключена.", timeout=3)
        QTimer.singleShot(0, self.on_refresh)

    def remove(self, s):
        name = self.db.sub_target_name(s)

        def do():
            self.db.subscriptions.remove(s)
            self.db.audit_add(self.s.user["login"], "DELETE", "subscription", s["id"], f"{s['kind']}_id={s['target_id']}", "—")
            if not self.ctx.queued("subscription", "DELETE", f"id={s['id']}"):
                self.ctx.ok(f"Подписка «{name}» удалена.", action=("Отменить", lambda: (self.db.subscriptions.append(s), self.on_refresh())))
            self.on_refresh()
        ask(self, "Удалить подписку?", f"Вы перестанете получать уведомления: «{name}».", ok="Удалить", danger=True, on_yes=do)


# ================================================================ F20 Мои отзывы
@page("my_reviews")
class MyReviewsScreen(Screen):
    def build(self):
        db, uid = self.db, self.s.uid
        mine = sorted([r for r in db.reviews if r["user_id"] == uid], key=lambda r: r["created_at"], reverse=True)
        todo = self.rateable()
        pending = len([r for r in mine if r["status"] == "pending"])
        self.header("Мои отзывы и оценки",
                    "Отзыв можно оставить после начала мероприятия, если вы покупали билет. Каждый отзыв проверяет модератор.")
        if todo:
            self.add(lbl("Можно оценить", "h2"))
            items = []
            for e in todo:
                b = btn("Оценить", icon="star_rate", on=lambda e=e: self.go("review_edit", event_id=e["id"]))
                b.setObjectName(f"rate_{e['id']}")
                self.bind("my_reviews.rate", b)
                link = btn(e["title"], "link", on=lambda e=e: self.go("event_details", event_id=e["id"]))
                self.bind("my_reviews.event", link)
                items.append(card(row(col(link, lbl(f"{fmt.long(e['starts_at'])} · {db.venue(e['venue_id'])['name']}", "small"), spacing=0),
                                      STRETCH, b, spacing=12), margins=(14, 10)))
            self.add(col(*items, spacing=8))
        self.add(row(lbl("Мои отзывы", "h2"), lbl(str(len(mine)), "muted"), STRETCH,
                     badge(f"На проверке: {pending}", "warning") if pending else None, spacing=8))
        for r in mine:
            if r["status"] == "rejected":
                self.add(note(f"Причина: {r['reason']}. Исправьте текст и отправьте отзыв снова.", "error",
                              title=f"Отзыв отклонён: {db.event(r['event_id'])['title']}"))
        if not mine:
            self.add(empty_state("Отзывов пока нет", "После посещения мероприятия оцените его — это поможет другим зрителям.", "star_rate"))
            self.stretch()
            return
        self.table = DataTable([
            Col("event", "Мероприятие", 0, widget=self.event_cell, export=False),
            Col("rating", "Оценка", 110, widget=lambda r: cell(Stars(r["rating"], 14)), export=False),
            Col("text", "Отзыв", 0),
            Col("status", "Статус", 140, badge=lambda s: status_text("review", s)),
            Col("created_at", "Дата", 100, fmt=fmt.d),
            Col("edit", "", 140, widget=self.edit_cell, export=False)], multi_sort=False)
        self.table.set_rows(mine)
        self.add(self.table)
        self.stretch()

    def rateable(self):
        db, uid = self.db, self.s.uid
        seen, res = set(), []
        for o in db.user_orders(uid):
            eid = o["event_id"]
            if eid in seen:
                continue
            seen.add(eid)
            if db.can_review(uid, eid)[0] and not db.user_review(uid, eid):
                res.append(db.event(eid))
        return res

    def event_cell(self, r):
        e = self.db.event(r["event_id"])
        b = btn(e["title"], "link", on=lambda: self.go("event_details", event_id=e["id"]))
        b.setObjectName(f"review_event_{r['id']}")
        self.bind("my_reviews.event", b)
        return cell(b)

    def edit_cell(self, r):
        b = btn("Изменить", "secondary", icon="edit", icon_size=14, on=lambda: self.go("review_edit", event_id=r["event_id"]))
        b.setObjectName(f"review_edit_{r['id']}")
        self.bind("my_reviews.edit", b)
        return cell(b)


# ================================================================ F21 Отзыв и оценка (диалог)
RATING_WORDS = {0: "Выберите оценку", 1: "Ужасно", 2: "Плохо", 3: "Нормально", 4: "Хорошо", 5: "Отлично"}


@dialog("review_edit")
def review_dialog(ctx, params):
    db, uid = ctx.db, ctx.session.uid
    e = db.event(params["event_id"])
    ok_, why = db.can_review(uid, e["id"])
    d = GuardedDialog(ctx.shell, "Отзыв и оценка", f"{e['title']} · {fmt.dt(e['starts_at'])}", width=540, name="review_edit")
    mine = db.user_review(uid, e["id"])
    cancel = btn("Отмена", "secondary", on=d.reject)
    cancel.setObjectName("btn_review_cancel")
    d.bind("review_edit.cancel", cancel)
    if not ok_:
        d.add(note(why, "warning"))
        d.buttons(cancel)
        return d
    if mine and mine["status"] == "rejected":
        d.add(note(f"Предыдущий отзыв отклонён: {mine['reason']}. Исправьте текст и отправьте снова.", "error"))
    elif mine:
        d.add(note("Отзыв будет заново отправлен на проверку модератору.", "info"))
    stars = RatingInput(mine["rating"] if mine else 0, 34)
    stars.setObjectName("rating_input")
    word = lbl(RATING_WORDS[int(stars.value)], "muted")
    rate_err = lbl("Поставьте оценку от 1 до 5", "error")
    rate_err.setVisible(False)

    def on_rate(v):
        word.setText(RATING_WORDS[v])
        rate_err.setVisible(False)
    stars.changed.connect(on_rate)
    d.add(row(stars, word, STRETCH, spacing=12), rate_err)
    text = QTextEdit()
    text.setObjectName("review_text")
    text.setPlaceholderText("Что понравилось, что нет? От 20 до 1000 символов.")
    text.setFixedHeight(130)
    text.setAcceptRichText(False)
    text.setPlainText(mine["text"] if mine else "")
    counter = lbl("", "small")

    def rule():
        n = len(text.toPlainText().strip())
        if n < 20:
            return f"Напишите не меньше 20 символов (сейчас {n})"
        if n > 1000:
            return "Не больше 1000 символов"
        return ""
    f_text = Field("Ваш отзыв", text, rule=rule)
    text.textChanged.connect(lambda: counter.setText(f"{len(text.toPlainText())} / 1000"))
    counter.setText(f"{len(text.toPlainText())} / 1000")
    d.add(f_text, row(STRETCH, counter))
    init = (int(stars.value), text.toPlainText())
    d.dirty = lambda: (int(stars.value), text.toPlainText()) != init

    def submit():
        ok1 = bool(stars.value)
        rate_err.setVisible(not ok1)
        ok2 = f_text.check()
        if not (ok1 and ok2):
            return
        try:
            db.submit_review(uid, e["id"], int(stars.value), text.toPlainText().strip())
        except mock.MockError as ex:
            ctx.err(str(ex))
            return
        d._force = True
        d.accept()
        if not ctx.queued("review", "UPSERT", f"event_id={e['id']}, rating={int(stars.value)}"):
            ctx.ok("Отзыв отправлен на модерацию. Он появится на странице мероприятия после проверки.", title="Спасибо!")
        ctx.session.touch()
        ctx.router.refresh()
    ok = btn("Отправить на модерацию", on=submit)
    ok.setObjectName("btn_review_submit")
    d.bind("review_edit.submit", ok)
    d.buttons(cancel, ok)
    d.stars, d.text, d.submit_fn = stars, text, submit
    return d


# ================================================================ F22 Уведомления
NOTE_ICON = {"new_event": "calendar", "order": "receipt", "review": "star_rate", "system": "info"}
NOTE_TID = {"new_event": "notifications.new_event", "order": "notifications.order", "review": "notifications.review"}
NOTE_FILTERS = [("all", "Все"), ("unread", "Непрочитанные"), ("new_event", "Новые мероприятия"), ("order", "Заказы"),
                ("review", "Отзывы"), ("system", "Система")]


@page("notifications")
class NotificationsScreen(Screen):
    def build(self):
        self.flt = self.params.get("filter", "all")
        mark = btn("Отметить все прочитанными", "secondary", icon="check", on=self.mark_all)
        mark.setObjectName("btn_mark_all")
        tune = btn("Настроить типы", "secondary", icon="settings", on=lambda: self.go("profile", tab="notifications"))
        tune.setObjectName("btn_note_settings")
        self.bind("notifications.settings", tune)
        unread = self.s.unread
        self.header("Уведомления", f"Непрочитанных: {unread}", mark, tune)
        self.chips = ChipGroup(NOTE_FILTERS, multi=False, selected=[self.flt])
        self.chips.changed.connect(self.on_filter)
        self.add(self.chips)
        self.box = col(spacing=8)
        self.add(self.box)
        self.stretch()
        self.render()

    def mine(self):
        return sorted([n for n in self.db.notifications if n["user_id"] == self.s.uid], key=lambda n: n["created_at"], reverse=True)

    def on_filter(self):
        sel = self.chips.selected
        self.flt = sel[0] if sel else "all"
        self.render()

    def render(self):
        clear_layout(self.box.layout())
        items = self.mine()
        if self.flt == "unread":
            items = [n for n in items if not n["read"]]
        elif self.flt != "all":
            items = [n for n in items if n["type"] == self.flt]
        if not items:
            self.box.layout().addWidget(empty_state("Уведомлений нет", "Здесь появятся новости о мероприятиях, заказах и отзывах.", "bell"))
            return
        for n in items:
            self.box.layout().addWidget(self.item(n))

    def item(self, n):
        f = ClickableFrame()
        f.setProperty("card", "true")
        f.setProperty("hoverCard", "true")
        f.setObjectName(f"note_{n['id']}")
        lay = QHBoxLayout(f)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(12)
        ic = QLabel()
        ic.setPixmap(theme.pixmap(NOTE_ICON[n["type"]], "button" if not n["read"] else "text2", 22))
        lay.addWidget(ic, 0, Qt.AlignTop)
        body = QVBoxLayout()
        body.setSpacing(1)
        body.addWidget(lbl(n["title"], "h3" if not n["read"] else None, wrap=True))
        body.addWidget(lbl(n["text"], "small", wrap=True))
        lay.addLayout(body, 1)
        age = (mock.NOW - n["created_at"]).total_seconds()
        lay.addWidget(lbl(fmt.ago(age), "small"), 0, Qt.AlignTop)
        if not n["read"]:
            dot = QLabel("●")
            dot.setStyleSheet(f"color: {theme.c('accent')};")
            lay.addWidget(dot, 0, Qt.AlignTop)
        f.clicked.connect(lambda n=n: self.open(n))
        if n["type"] in NOTE_TID and n["ref"]:
            self.bind(NOTE_TID[n["type"]], f)
        return f

    def open(self, n):
        n["read"] = True
        self.s.touch()
        if n["ref"]:
            self.go(n["ref"][0], **n["ref"][1])
        else:
            self.render()

    def mark_all(self):
        for n in self.mine():
            n["read"] = True
        self.s.touch()
        self.ctx.ok("Все уведомления отмечены прочитанными.", timeout=3)
        self.on_refresh()

    def on_refresh(self):
        self.params["filter"] = self.flt
        self.rebuild()


# ================================================================ F23 Профиль и настройки
@page("profile")
class ProfileScreen(Screen):
    TABS = [("profile", "Профиль"), ("interests", "Интересы"), ("notifications", "Уведомления"), ("security", "Безопасность"),
            ("interface", "Интерфейс"), ("hotkeys", "Горячие клавиши")]

    def build(self):
        u = self.s.user
        self.dirty = False
        self.dirty_lbl = lbl("Есть несохранённые изменения", "small")
        self.dirty_lbl.setStyleSheet(f"color: {theme.c('warning')};")
        self.dirty_lbl.setVisible(False)
        save = btn("Сохранить", icon="save", on=self.save, shortcut_hint="Ctrl+S")
        save.setObjectName("btn_save_profile")
        self.bind("profile.save", save)
        out = btn("Выйти", "danger", icon="logout", on=self.logout)
        out.setObjectName("btn_logout")
        self.bind("profile.logout", out)
        self.header("Профиль и настройки", f"{u['full_name']} · {role_name(self.s.role)}", self.dirty_lbl, save, out)
        self.tabs = Tabs()
        self.tabs.add("profile", "Профиль", self.tab_profile())
        self.tabs.add("interests", "Интересы", self.tab_interests())
        self.tabs.add("notifications", "Уведомления", self.tab_notifications())
        self.tabs.add("security", "Безопасность", self.tab_security())
        self.tabs.add("interface", "Интерфейс", self.tab_interface())
        self.tabs.add("hotkeys", "Горячие клавиши", self.tab_hotkeys())
        self.add(self.tabs)
        self.stretch()
        tab = self.params.get("tab", "profile")
        if tab in self.tabs.keys:
            self.tabs.select(tab)
        self.tabs.stack.currentChanged.connect(lambda *_: self.fit_stack())
        self.fit_stack()

    def fit_stack(self):
        """QStackedWidget растягивается по самой высокой вкладке; подгоняем под текущую."""
        for i in range(self.tabs.stack.count()):
            w = self.tabs.stack.widget(i)
            from PySide6.QtWidgets import QSizePolicy
            w.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Ignored if i != self.tabs.stack.currentIndex() else QSizePolicy.Preferred)
        self.tabs.stack.updateGeometry()

    def mark_dirty(self, *_):
        self.dirty = True
        self.dirty_lbl.setVisible(True)

    def on_refresh(self):
        self.params["tab"] = self.tabs.current
        self.rebuild()

    # ---- вкладки
    def tab_profile(self):
        u = self.s.user
        self.e_name = line_edit(text=u["full_name"], max_len=80)
        self.e_email = line_edit(text=u["email"], max_len=80)
        self.c_city = combo(mock.CITIES, u["city_id"])
        self.f_name = Field("ФИО", self.e_name, required=True,
                            rule=lambda: "" if len(self.e_name.text().strip().split()) >= 2 else "Укажите имя и фамилию")

        def email_rule():
            t = self.e_email.text().strip()
            if "@" not in t or "." not in t.split("@")[-1]:
                return "Введите e-mail в формате name@example.com"
            if any(x["email"].lower() == t.lower() and x is not u for x in self.db.users):
                return "Этот e-mail уже занят"
            return ""
        self.f_email = Field("E-mail", self.e_email, required=True, rule=email_rule)
        for w in (self.e_name, self.e_email):
            w.textChanged.connect(self.mark_dirty)
        self.c_city.currentIndexChanged.connect(self.mark_dirty)
        ro = col(row(lbl("Логин", "small"), lbl(u["login"], "h3"), spacing=12),
                 row(lbl("Роль", "small"), badge(role_name(self.s.role), "info"), STRETCH, spacing=12),
                 row(lbl("Регистрация", "small"), lbl(fmt.d(u["created_at"]), None), spacing=12),
                 row(lbl("Последний вход", "small"), lbl(fmt.dt(u["last_login"]), None), spacing=12), spacing=8)
        for i in range(ro.layout().count()):
            ro.layout().itemAt(i).widget().layout().itemAt(0).widget().setFixedWidth(120)
        left = card(lbl("Личные данные", "h3"), self.f_name, self.f_email, Field("Город", self.c_city), margins=18, spacing=12)
        right = card(lbl("Учётная запись", "h3"), ro, hsep(),
                     lbl("Логин и роль изменить нельзя. Роль назначает администратор.", "small", wrap=True), margins=18, spacing=12)
        return row((col(left, STRETCH), 3), (col(right, STRETCH), 2), spacing=14)

    def tab_interests(self):
        u = self.s.user
        self.int_rows = {}
        by_cat = {}
        for iid, name, cid in mock.INTERESTS:
            by_cat.setdefault(cid, []).append((iid, name))
        cards = []
        for cid, cname in mock.CATEGORIES:
            if cid not in by_cat:
                continue
            rows = []
            for iid, name in by_cat[cid]:
                chk = QCheckBox(name)
                chk.setChecked(iid in u["interests"])
                chk.setObjectName(f"interest_{iid}")
                sl = QSlider(Qt.Horizontal)
                sl.setRange(1, 5)
                sl.setValue(u["interests"].get(iid, 3))
                sl.setFixedWidth(120)
                sl.setEnabled(chk.isChecked())
                val = lbl(str(sl.value()), "h3")
                chk.toggled.connect(lambda on, sl=sl: (sl.setEnabled(on), self.mark_dirty()))
                sl.valueChanged.connect(lambda v, val=val: (val.setText(str(v)), self.mark_dirty()))
                self.int_rows[iid] = (chk, sl)
                rows.append(row(chk, STRETCH, lbl("вес", "small"), sl, val, spacing=8))
            cards.append(card(lbl(cname, "h3"), *rows, margins=14, spacing=8))
        return col(note("Отметьте, что вам интересно, и задайте вес от 1 до 5: чем выше вес, тем выше такие мероприятия в рекомендациях.",
                        "info"), card_grid(cards, min_w=340, gap=12, max_cols=2), STRETCH, spacing=12)

    def tab_notifications(self):
        u = self.s.user
        self.sw = {}
        spec = [("new_event", "Новые мероприятия", "По вашим подпискам и интересам"),
                ("order", "Заказы и билеты", "Оплата, истечение резерва, возврат, отмена мероприятия"),
                ("review", "Отзывы", "Решение модератора по вашим отзывам"),
                ("system", "Системные сообщения", "Изменение правил, технические работы")]
        rows = []
        for key, title, desc in spec:
            sw = Switch(u["notify"].get(key, False), on_change=lambda *_: self.mark_dirty())
            sw.setObjectName(f"notify_{key}")
            self.sw[key] = sw
            rows.append(row(col(lbl(title, "h3"), lbl(desc, "small"), spacing=0), STRETCH, sw, spacing=12))
            rows.append(hsep())
        rows.pop()
        return col(card(lbl("Какие уведомления получать", "h3"), *rows, margins=18, spacing=12), STRETCH)

    def tab_security(self):
        u = self.s.user
        pw = btn("Сменить пароль", "secondary", icon="key", on=lambda: self.go("password_change"))
        pw.setObjectName("btn_change_password")
        self.bind("profile.password", pw)
        c1 = card(lbl("Пароль", "h3"),
                  lbl("Пароль хранится в виде хэша Argon2id; открытый пароль не сохраняется нигде. После смены остальные сессии завершаются.",
                      "muted", wrap=True), row(pw, STRETCH), margins=18, spacing=10)
        forced = u["role"] == "admin"
        sw = Switch(u["twofa"] or forced, on_change=self.toggle_2fa)
        sw.setEnabled(not forced)
        sw.setObjectName("switch_2fa")
        if forced:
            sw.setToolTip("Для администратора двухфакторная проверка обязательна")
        c2 = card(lbl("Двухфакторная аутентификация", "h3"),
                  row((lbl("При входе потребуется одноразовый код из приложения-аутентификатора.", "muted", wrap=True), 1), sw, spacing=12),
                  lbl("Обязательна для роли «Администратор»." if forced else "Рекомендуем включить.", "small"), margins=18, spacing=10)
        sess = self.db.user_sessions(u["id"])
        t = DataTable([Col("device", "Устройство", 0), Col("ip", "IP-адрес", 120), Col("started", "Начало", 140, fmt=fmt.dt),
                       Col("current", "Статус", 160, badge=lambda c: ("Это устройство", "success") if c else ("Активна", "neutral")),
                       Col("id", "", 140, widget=lambda s: cell(btn("Завершить", "secondary", on=lambda s=s: self.end_session(s))
                                                              if not s["current"] else lbl("", None)), export=False)], multi_sort=False)
        t.set_rows(sess)
        others = [s for s in sess if not s["current"]]
        end_all = btn("Завершить все остальные", "danger", on=self.end_others, enabled=bool(others))
        end_all.setObjectName("btn_end_others")
        c3 = card(row(lbl("Активные сессии", "h3"), STRETCH, end_all), t, margins=18, spacing=10)
        return col(c1, c2, c3, STRETCH, spacing=14)

    def toggle_2fa(self, on):
        u = self.s.user
        u["twofa"] = on
        self.db.audit_add(u["login"], "UPDATE", "user", u["id"], f"twofa={str(not on).lower()}", f"twofa={str(on).lower()}")
        if on:
            self.ctx.ok("Двухфакторная проверка включена. В прототипе принимается код 123456.", title="2FA включена")
        else:
            self.ctx.warn("Двухфакторная проверка отключена. Аккаунт защищён слабее.", title="2FA отключена")

    def end_session(self, s):
        s["revoked_at"] = mock.NOW
        self.db.audit_add(self.s.user["login"], "UPDATE", "user_session", s["id"], "revoked_at=NULL", "revoked_at=now()")
        self.ctx.ok(f"Сессия «{s['device']}» завершена.", timeout=3)
        self.on_refresh()

    def end_others(self):
        n = self.db.end_sessions(self.s.uid, keep_current=True)
        self.ctx.ok(f"Завершено сессий: {n}.", timeout=3)
        self.on_refresh()

    def tab_interface(self):
        shell = self.ctx.shell
        themes = ChipGroup([("light", "Светлая"), ("dark", "Тёмная")], multi=False, selected=[theme.T.name])
        themes.changed.connect(lambda: self.set_theme((themes.selected or ["light"])[0]))
        langs = ChipGroup([("ru", "Русский"), ("en", "English")], multi=False, selected=[self.s.lang])
        langs.changed.connect(lambda: self.set_lang((langs.selected or ["ru"])[0]))
        datef = combo([("DD.MM.YYYY", "24.10.2026 (ДД.ММ.ГГГГ)"), ("YYYY-MM-DD", "2026-10-24 (ГГГГ-ММ-ДД)"),
                       ("MM/DD/YYYY", "10/24/2026 (ММ/ДД/ГГГГ)")], fmt.SETTINGS["date_format"])
        datef.currentIndexChanged.connect(lambda *_: self.set_date_format(datef.currentData()))
        toast = combo([(3, "3 секунды"), (5, "5 секунд"), (10, "10 секунд")],
                      int((self.ctx.toasts.settings if self.ctx.toasts else {}).get("toast_sec", 5)))
        toast.currentIndexChanged.connect(lambda *_: self.set_toast(toast.currentData()))
        return col(card(lbl("Внешний вид", "h3"),
                        Field("Тема оформления", themes, "Переключается сразу; также доступно кнопкой ☾ в шапке."),
                        Field("Язык интерфейса", langs, "Переводятся меню и общие кнопки; содержимое экранов остаётся на русском."),
                        Field("Формат даты", datef), Field("Автоскрытие всплывающих уведомлений", toast), margins=18, spacing=14), STRETCH)

    def _keep_tab(self, tab="interface"):
        self.r.current = (self.r.current[0], {"tab": tab})

    def set_theme(self, name):
        if name != theme.T.name:
            self._keep_tab()
            self.ctx.shell.toggle_theme()

    def set_lang(self, code):
        if code != self.s.lang:
            self._keep_tab()
            self.ctx.shell.toggle_lang()

    def set_date_format(self, f):
        fmt.SETTINGS["date_format"] = f
        self.s.date_format = f
        self.ctx.info("Формат даты изменён.", timeout=2)

    def set_toast(self, sec):
        if self.ctx.toasts:
            self.ctx.toasts.settings["toast_sec"] = sec
        self.ctx.info(f"Уведомления будут скрываться через {sec} с.", timeout=sec)

    def tab_hotkeys(self):
        from ..shell import HOTKEY_DEFS
        self.hk_edits = {}
        rows = []
        for key, (label, default, conf) in HOTKEY_DEFS.items():
            if conf:
                ed = QKeySequenceEdit(QKeySequence(self.ctx.hotkeys.get(key, default)))
                ed.setMaximumSequenceLength(1)
                ed.setObjectName(f"hk_{key}")
                ed.setFixedWidth(190)
                ed.keySequenceChanged.connect(lambda seq, k=key, ed=ed: self.set_hotkey(k, seq, ed))
                self.hk_edits[key] = ed
                right = ed
            else:
                right = lbl(self.ctx.hotkeys.get(key, default).replace("Left", "←").replace("Right", "→") + "  (фиксировано)", "muted")
            rows.append(row(lbl(label, None), STRETCH, right, spacing=12))
            rows.append(hsep())
        rows.pop()
        reset = btn("Сбросить по умолчанию", "secondary", icon="undo", on=self.reset_hotkeys)
        reset.setObjectName("btn_reset_hotkeys")
        return col(card(row(lbl("Горячие клавиши", "h3"), STRETCH, reset), *rows,
                        lbl("Щёлкните по полю и нажмите нужное сочетание. Сочетания применяются сразу и не должны повторяться.", "small", wrap=True),
                        margins=18, spacing=10), STRETCH)

    def set_hotkey(self, key, seq, ed):
        s = seq.toString(QKeySequence.PortableText)
        if not s:
            return
        from ..shell import HOTKEY_DEFS
        clash = next((HOTKEY_DEFS[k][0] for k, v in self.ctx.hotkeys.items() if k != key and v == s), None)
        if clash:
            self.ctx.err(f"Сочетание {s} уже используется: «{clash}».", title="Конфликт горячих клавиш")
            ed.blockSignals(True)
            ed.setKeySequence(QKeySequence(self.ctx.hotkeys[key]))
            ed.blockSignals(False)
            return
        self.ctx.hotkeys[key] = s
        self.ctx.shell.bind_hotkeys()
        self.ctx.ok(f"Сочетание изменено: {s}.", timeout=2)

    def reset_hotkeys(self):
        from ..shell import HOTKEY_DEFS
        self.ctx.hotkeys = {k: v[1] for k, v in HOTKEY_DEFS.items()}
        self.ctx.shell.bind_hotkeys()
        self.ctx.ok("Горячие клавиши сброшены.", timeout=3)
        self.on_refresh()

    # ---- действия
    def save(self):
        if not all([self.f_name.check(), self.f_email.check()]):
            self.tabs.select("profile")
            self.ctx.err("Проверьте поля: в форме есть ошибки.")
            return True
        u = self.s.user
        before = f"full_name='{u['full_name']}', email='{u['email']}'"
        u["full_name"] = " ".join(self.e_name.text().split())
        u["email"] = self.e_email.text().strip()
        u["city_id"] = self.c_city.currentData()
        u["interests"] = {iid: sl.value() for iid, (chk, sl) in self.int_rows.items() if chk.isChecked()}
        u["notify"] = {k: sw.isChecked() for k, sw in self.sw.items()}
        self.db.audit_add(u["login"], "UPDATE", "user", u["id"], before, f"full_name='{u['full_name']}', email='{u['email']}'")
        if not self.ctx.queued("user", "UPDATE", "profile"):
            self.ctx.ok("Изменения сохранены.")
        self.s.touch()
        self.dirty = False
        self.on_refresh()
        return True

    def logout(self):
        self.ctx.shell.logout()
