# -*- coding: utf-8 -*-
"""F31 Модерация отзывов · F32 Проверка отзыва (диалог)"""
import re
from datetime import timedelta

from PySide6.QtWidgets import QFrame, QTextEdit, QVBoxLayout

from .. import fmt, mock
from ..registry import dialog, page
from ..screen import Screen
from ..widgets.basic import (STRETCH, Avatar, ChipGroup, Field, Stars, badge, btn, col, empty_state, kpi, lbl, note, row,
                             search_edit, status_text)
from ..widgets.dialogs import Dialog
from ..widgets.table import Col, DataTable
from .social import cell

REASONS = ["Оскорбления и грубая лексика", "Реклама и ссылки на сторонние ресурсы", "Отзыв не по теме мероприятия",
           "Спам или повтор", "Недостоверная информация"]
STATUS_FILTERS = [("pending", "На проверке"), ("approved", "Опубликованные"), ("rejected", "Отклонённые"), ("all", "Все")]


def review_flags(text):
    """Автоматические подсказки модератору (решение всегда за человеком)."""
    flags = []
    if re.search(r"https?://|www\.|t\.me/|\.(ru|com|org)\b", text, re.I):
        flags.append("Ссылка в тексте")
    if text.count("!") >= 3:
        flags.append("Много восклицательных знаков")
    letters = [c for c in text if c.isalpha()]
    if len(letters) > 12 and sum(c.isupper() for c in letters) / len(letters) > 0.5:
        flags.append("Текст заглавными буквами")
    if len(text.strip()) < 30:
        flags.append("Очень короткий отзыв")
    return flags


def review_rows(db, status, q=""):
    rows = []
    q = q.strip().lower()
    for r in db.reviews:
        if status != "all" and r["status"] != status:
            continue
        e, u = db.event(r["event_id"]), db.user(r["user_id"])
        if q and q not in (r["text"] + e["title"] + u["login"] + u["full_name"]).lower():
            continue
        fl = review_flags(r["text"])
        rows.append(dict(id=r["id"], created_at=r["created_at"], event=e["title"], author=db.user_name(u["id"]), login=u["login"],
                         rating=r["rating"], text=("⚠ " if fl else "") + r["text"], flags=fl, status=r["status"]))
    return rows


@page("moderation")
class ModerationScreen(Screen):
    def build(self):
        db = self.db
        self.status = getattr(self, "status", None) or self.params.get("status", "pending")
        allr = db.reviews
        pend = [r for r in allr if r["status"] == "pending"]
        oldest = max((mock.NOW - r["created_at"] for r in pend), default=timedelta(0))
        self.header("Модерация отзывов", "Проверьте отзыв перед публикацией: одобренный отзыв влияет на рейтинг мероприятия, "
                                         "при отклонении автор получает причину.")
        self.add(row(*[(k, 1) for k in (
            kpi("На проверке", len(pend), "самый старый: " + (f"{oldest.days} дн." if oldest.days else "сегодня") if pend else "очередь пуста", icon="clock",
                kind="warning" if pend else "success"),
            kpi("Опубликовано", len([r for r in allr if r["status"] == "approved"]), "влияют на рейтинг", icon="check_circle", kind="success"),
            kpi("Отклонено", len([r for r in allr if r["status"] == "rejected"]), "автор уведомлён", icon="cancel_fill"))], spacing=12))
        counts = {k: len([r for r in allr if r["status"] == k]) if k != "all" else len(allr) for k, _ in STATUS_FILTERS}
        self.chips = ChipGroup([(k, f"{t} ({counts[k]})") for k, t in STATUS_FILTERS], multi=False, selected=[self.status])
        self.chips.changed.connect(self.filter_changed)
        self.search = search_edit("Поиск по тексту, мероприятию, автору…")
        self.search.setObjectName("mod_search")
        self.search.setText(getattr(self, "_q", ""))
        self.search.textChanged.connect(self.query_changed)
        self.search.setFixedWidth(320)
        self.add(row((self.chips, 1), self.search, spacing=12))
        self.table_host = col(spacing=0)
        self.add(self.table_host)
        self.fill()
        self.stretch()

    def filter_changed(self):
        self.status = (self.chips.selected or ["pending"])[0]
        self.fill()

    def query_changed(self, text):
        self._q = text
        self.fill()

    def fill(self):
        lay = self.table_host.layout()
        while lay.count():
            w = lay.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        rows = review_rows(self.db, self.status, self.search.text())
        if not rows:
            lay.addWidget(empty_state("Очередь пуста" if self.status == "pending" and not self.search.text() else "Ничего не найдено",
                                      "Все отзывы проверены." if self.status == "pending" and not self.search.text() else "Измените фильтр или строку поиска.",
                                      "check_circle" if self.status == "pending" else "search"))
            return
        t = DataTable([
            Col("created_at", "Получен", 130, fmt=fmt.dt),
            Col("event", "Мероприятие", 0),
            Col("author", "Автор", 90),
            Col("rating", "Оценка", 104, widget=lambda r: cell(Stars(r["rating"], 14)), sort=lambda v: v, export=False),
            Col("text", "Текст отзыва", 0, fmt=None),
            Col("status", "Статус", 144, badge=lambda s: status_text("review", s)),
            Col("id", "", 134, widget=self.open_cell, export=False)], activate="click", multi_sort=True)
        t.sort_keys = [(0, self.status == "pending")]         # очередь — от старых к новым
        t.set_rows(rows)
        t.row_activated.connect(lambda r: self.dlg("moderation_review", review_id=r["id"], on_done=self.on_refresh))
        self.bind("moderation.open", t)
        self.table = t
        lay.addWidget(t)
        lay.addWidget(lbl("Нажмите на строку, чтобы открыть отзыв целиком. ⚠ — у отзыва есть подозрительные признаки (ссылки, капслок). "
                          "Столбцы можно сортировать (Shift — несколько).", "small", wrap=True))

    def open_cell(self, r):
        b = btn("Проверить" if r["status"] == "pending" else "Открыть", "secondary" if r["status"] != "pending" else None,
                on=lambda: self.dlg("moderation_review", review_id=r["id"], on_done=self.on_refresh))
        b.setObjectName(f"review_open_{r['id']}")
        self.bind("moderation.open", b)
        return cell(b)

    def on_refresh(self):
        self._q = self.search.text()
        self.rebuild()


# ================================================================ F32 Проверка отзыва (диалог)
@dialog("moderation_review")
def moderation_review_dialog(ctx, params):
    db, me = ctx.db, ctx.session.user
    r = next((x for x in db.reviews if x["id"] == params.get("review_id")), None)
    if r is None:
        d = Dialog(ctx.shell, "Отзыв не найден", "", width=420, name="moderation_review")
        d.add(note("Отзыв удалён автором или уже не существует. Обновите список.", "error"))
        d.buttons(btn("Закрыть", "secondary", on=d.accept))
        return d
    e, u = db.event(r["event_id"]), db.user(r["user_id"])
    d = Dialog(ctx.shell, "Проверка отзыва", f"{e['title']} · {fmt.dt(e['starts_at'])}", width=620, name="moderation_review")

    # --- автор
    order = next((o for o in db.orders if o["user_id"] == u["id"] and o["event_id"] == e["id"] and o["status"] in ("paid", "completed")), None)
    author = row(Avatar(u["full_name"], 36), col(lbl(f"{u['full_name']} ({u['login']})", "h3"),
                                                  lbl(f"На сервисе с {fmt.d(u['created_at'])} · отзывов: {len([x for x in db.reviews if x['user_id'] == u['id']])}", "small"), spacing=0),
                 STRETCH, badge(f"Билет куплен · заказ №{order['id']}" if order else "Покупка не найдена", "success" if order else "error"), spacing=10)
    # --- текст
    box = QFrame()
    box.setProperty("kpi", "true")
    bl = QVBoxLayout(box)
    bl.setContentsMargins(14, 12, 14, 12)
    bl.setSpacing(8)
    bl.addWidget(row(Stars(r["rating"], 18), lbl(f"{r['rating']} из 5", "h3"), STRETCH, lbl(fmt.dt(r["created_at"]), "small"), spacing=8))
    txt = lbl(r["text"], wrap=True, selectable=True)
    txt.setObjectName("review_text")
    bl.addWidget(txt)
    flags = review_flags(r["text"])
    auto = (note("; ".join(flags) + ". Решение всегда принимает модератор.", "warning", "Автоматические подсказки")
            if flags else note("Подозрительных признаков не найдено (ссылки, капслок, повторы).", "success", "Автопроверка"))
    d.add(author, box, auto)

    can_decide = r["status"] in ("pending", "approved")
    if r["status"] != "pending":
        who = db.user(r["moderator_id"]) if r.get("moderator_id") else None
        when = fmt.dt(r["moderated_at"]) if r.get("moderated_at") else ""
        line = f"{status_text('review', r['status'])[0]} · проверил {db.user_name(who['id']) if who else '—'}" + (f", {when}" if when else "")
        d.add(note(line + (f"; причина: {r['reason']}" if r["reason"] else ""), "success" if r["status"] == "approved" else "error", "Решение принято"))
    if r["status"] == "rejected":
        d.add(note("Вернуть отклонённый отзыв в публикацию нельзя: автор должен исправить его и отправить заново (повторная модерация).", "info"))

    # --- причина отклонения
    reason_edit = QTextEdit()
    reason_edit.setObjectName("reject_reason")
    reason_edit.setFixedHeight(76)
    reason_edit.setPlaceholderText("Причина отклонения — её увидит автор отзыва")
    chips = ChipGroup([(i, t) for i, t in enumerate(REASONS)], multi=False, selected=[])

    def pick():
        sel = chips.selected
        if sel:
            reason_edit.setPlainText(REASONS[sel[0]])
    chips.changed.connect(pick)
    f_reason = Field("Причина отклонения" if r["status"] == "pending" else "Причина снятия с публикации", reason_edit, required=True,
                     hint="Обязательна при отклонении; автор получит её в уведомлении.",
                     rule=lambda: "Укажите причину отклонения — без неё автор не поймёт, что исправить" if len(reason_edit.toPlainText().strip()) < 5 else "")
    if can_decide:
        d.add(lbl("Быстрый выбор причины", "small"), chips, f_reason)

    def done(msg, kind="ok"):
        d.accept()
        getattr(ctx, kind)(msg)
        if params.get("on_done"):
            params["on_done"]()

    def approve():
        if not ctx.need_online("Модерация"):
            return
        try:
            db.moderate(r["id"], True, "", me)
        except mock.MockError as ex:
            ctx.err(str(ex))
            return
        done(f"Отзыв опубликован. Рейтинг «{e['title']}» пересчитан: {fmt.rating(e['rating'])}.")

    def reject():
        if not ctx.need_online("Модерация"):
            return
        if not f_reason.check():
            reason_edit.setFocus()
            return
        try:
            db.moderate(r["id"], False, reason_edit.toPlainText(), me)
        except mock.MockError as ex:
            ctx.err(str(ex))
            return
        done("Отзыв отклонён, автор получил уведомление с причиной.", "warn")

    close = btn("Закрыть", "secondary", on=d.reject)
    close.setObjectName("btn_mod_close")
    bs = [close]
    if can_decide:
        rj = btn("Отклонить" if r["status"] == "pending" else "Снять с публикации", "dangerfill", icon="cancel_fill", on=reject)
        rj.setObjectName("btn_mod_reject")
        d.bind("moderation_review.reject", rj)
        bs.append(rj)
    if r["status"] == "pending":
        ok = btn("Одобрить", icon="check_circle", on=approve)
        ok.setObjectName("btn_mod_approve")
        d.bind("moderation_review.approve", ok)
        bs.append(ok)
    d.buttons(*bs)
    d.reason_edit, d.approve_fn, d.reject_fn = reason_edit, approve, reject
    return d
