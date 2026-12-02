# -*- coding: utf-8 -*-
"""Общие элементы экранов: карточка мероприятия, избранное, двухколоночная раскладка, фильтр дат."""
from datetime import date, timedelta

from PySide6.QtCore import QDate, QEvent, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QComboBox, QDateEdit, QGridLayout, QSizePolicy, QVBoxLayout, QWidget

from .. import fmt, mock
from .. import theme
from ..widgets.basic import (STRETCH, ClickableFrame, Poster, Stars, badge, btn, col, icon_btn, lbl, row, status_badge)

SORTS = [("date", "По дате"), ("rating", "По рейтингу"), ("price", "По цене")]
AGES = [(99, "Любой возраст"), (0, "0+"), (6, "6+"), (12, "12+"), (16, "16+"), (18, "18+")]


def require_login(screen, reason=True):
    """Для гостя — перейти на вход с возвратом на текущий экран (GUARD_LOGIN). True, если вход уже выполнен."""
    if screen.s.is_auth:
        return True
    screen.s.return_to = screen.r.current
    screen.go("login", reason="need_login")
    return False


def toggle_favorite(screen, e, button=None):
    if not require_login(screen):
        return None
    uid = screen.s.uid
    on = screen.db.toggle_fav(uid, e["id"])         # локальная копия меняется сразу, на сервер уходит через очередь
    if button is not None:
        set_heart(button, on)
    if not screen.ctx.queued("favorite", "INSERT" if on else "DELETE", f"event_id={e['id']}"):
        screen.ctx.ok("Добавлено в избранное" if on else "Удалено из избранного",
                      action=None if on else ("Отменить", lambda: (screen.db.toggle_fav(uid, e["id"]), screen.on_refresh())))
    screen.s.touch()
    return on


def set_heart(button, on):
    from .. import theme
    from PySide6.QtCore import QSize
    button.setIcon(theme.icon("favorite_fill" if on else "favorite", "error" if on else "text2", 20))
    button.setIconSize(QSize(20, 20))
    button.setToolTip("Убрать из избранного" if on else "В избранное")


def heart_button(screen, e):
    b = icon_btn("favorite", "В избранное")
    b.setObjectName(f"heart_{e['id']}")
    set_heart(b, screen.s.is_auth and screen.db.is_fav(screen.s.uid, e["id"]))
    b.clicked.connect(lambda _=False: toggle_favorite(screen, e, b))
    return b


def price_text(db, e):
    if "_api" in e:
        return db.price_text(e)
    prices = [t["price"] for t in e["types"]]
    if not prices:
        return "—"
    lo, hi = min(prices), max(prices)
    return f"от {fmt.money(lo)}" if lo != hi else fmt.money(lo)


def availability(db, e):
    """(текст, вид бейджа) по остатку билетов."""
    if "_api" in e:
        return db.availability(e)
    left = db.stock(e)
    if e["status"] == "cancelled":
        return "Отменено", "error"
    if e["status"] == "draft":
        return "Черновик", "neutral"
    if e["starts_at"] < mock.NOW and e["ends_at"] < mock.NOW:
        return "Завершено", "info"
    if left <= 0:
        return "Распродано", "error"
    if left <= 20:
        return f"Осталось {left}", "warning"
    return "В продаже", "success"


def venue_button(screen, e, tid=None):
    v = screen.db.venue(e["venue_id"])
    b = btn(v["name"], "linkblue", icon="place", icon_size=14)
    if getattr(screen.ctx, "live", False):
        b.setEnabled(False)
        b.setToolTip(v["name"] + " — просмотр площадки будет доступен в следующем блоке")
        b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
    else:
        b.clicked.connect(lambda _=False: screen.go("venue_details", venue_id=v["id"]))
    b.setObjectName(f"venue_link_{v['id']}")
    return b


def event_card(screen, e, tid_open, tid_venue=None, tid_fav=None, extra=None, why=None, show_heart=True):
    """Карточка мероприятия (щелчок — переход в карточку мероприятия)."""
    db = screen.db
    f = ClickableFrame()
    f.setProperty("card", "true")
    f.setProperty("hoverCard", "true")
    f.setObjectName(f"event_card_{e['id']}")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(10, 10, 10, 12)
    lay.setSpacing(6)
    lay.addWidget(Poster(e["title"], e["category_id"], db.category(e["category_id"]), e["starts_at"], h=124))
    t = lbl(e["title"], "h3", wrap=True)
    f.title_label = t
    t.setMinimumHeight(40)
    if getattr(screen.ctx, "live", False):
        t.setTextFormat(Qt.PlainText)
        t.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        t.setToolTip(e["title"])
        t.setAttribute(Qt.WA_TransparentForMouseEvents)
        f.setAccessibleName("Открыть мероприятие: " + e["title"])
    else:
        t.setMaximumHeight(44)
    lay.addWidget(t)
    vb = venue_button(screen, e)
    lay.addWidget(vb)
    lay.addWidget(lbl(db.event_date(e) if "_api" in e else fmt.long(e["starts_at"]), "small", wrap=True))
    txt, kind = availability(db, e)
    heart = heart_button(screen, e) if show_heart else None
    lay.addWidget(row(Stars(e["rating"], 13), lbl(fmt.rating(e["rating"]) if e["rating"] else "новое", "small"), STRETCH, heart, spacing=5))
    lay.addWidget(row(lbl(price_text(db, e), "price"), STRETCH, badge(txt, kind), spacing=6))
    if why:
        lay.addWidget(lbl(why, "small", wrap=True))
    if extra is not None:
        lay.addWidget(extra)
    f.clicked.connect(lambda: screen.go("event_details", event_id=e["id"]))
    screen.bind(tid_open, f)
    if tid_venue:
        screen.bind(tid_venue, vb)
    if tid_fav:
        screen.bind(tid_fav, heart)
    if not getattr(screen.ctx, "live", False):
        f.setMinimumHeight(f.sizeHint().height())
    return f


def event_or_404(screen, key="event_id"):
    """Событие по параметру экрана; None, если нет доступа (черновик чужой организатора) или не существует."""
    if getattr(screen.ctx, "live", False):
        return screen.db.detail
    e = screen.db.event(screen.params.get(key, 0)) if screen.params.get(key) else None
    if e is None or e["deleted_at"]:
        return None
    if e["status"] == "draft" and not (screen.s.role == "admin" or (screen.s.user or {}).get("organizer_id") == e["organizer_id"]):
        return None
    return e


class TwoCol(QWidget):
    """Две колонки: слева основное содержимое, справа боковая панель фиксированной ширины.
    Колонки встают друг под другом, когда ширины не хватает: меньше breakpoint ИЛИ меньше суммы реальных
    минимальных ширин колонок. Минимальная ширина самого блока — ширина «одной колонки», иначе в окне 1024×768
    блок не смог бы сузиться и правая панель обрезалась бы по краю окна."""

    def __init__(self, left, right, right_w=330, breakpoint=880, parent=None):
        super().__init__(parent)
        self.left, self.right, self.rw, self.bp = left, right, right_w, breakpoint
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(18)
        self.grid.setVerticalSpacing(16)
        right.setMaximumWidth(10000)
        self._wide = None
        self._place(False)

    @staticmethod
    def _min_w(w):
        return max(w.minimumWidth(), w.minimumSizeHint().width())

    def _need(self):
        """Ширина, с которой две колонки помещаются рядом без обрезки."""
        return max(self.bp, self._min_w(self.left) + self.grid.horizontalSpacing() + self.rw)

    def _place(self, wide):
        if wide == self._wide:
            return
        self._wide = wide
        for w in (self.left, self.right):
            self.grid.removeWidget(w)
        if wide:
            self.grid.addWidget(self.left, 0, 0, Qt.AlignTop)
            self.grid.addWidget(self.right, 0, 1, Qt.AlignTop)
            self.grid.setColumnStretch(0, 1)
            self.grid.setColumnStretch(1, 0)
            self.grid.setColumnMinimumWidth(1, self.rw)
            self.right.setFixedWidth(self.rw)
        else:
            self.grid.addWidget(self.left, 0, 0)
            self.grid.addWidget(self.right, 1, 0)
            self.grid.setColumnStretch(0, 1)
            self.grid.setColumnStretch(1, 0)
            self.grid.setColumnMinimumWidth(1, 0)
            self.right.setMinimumWidth(0)
            self.right.setMaximumWidth(16777215)

    def minimumSizeHint(self):
        s = super().minimumSizeHint()
        return QSize(max(self._min_w(self.left), self._min_w(self.right) if not self._wide else 0), s.height())

    def resizeEvent(self, e):
        self._place(e.size().width() >= self._need())
        super().resizeEvent(e)

    def event(self, ev):
        if ev.type() == QEvent.LayoutRequest and self.width() > 0:      # содержимое слева изменилось — пересчитать
            self._place(self.width() >= self._need())
        return super().event(ev)


def date_filter(tip=""):
    """Поле даты с пустым значением «Любая» (специальный текст на минимальной дате)."""
    d = QDateEdit()
    d.setCalendarPopup(True)
    d.setDisplayFormat("dd.MM.yyyy")
    d.setMinimumDate(QDate(2020, 1, 1))
    d.setSpecialValueText("Любая")
    d.setDate(d.minimumDate())
    d.setToolTip(tip)
    return d


def date_value(d):
    if d.date() == d.minimumDate():
        return None
    q = d.date()
    return date(q.year(), q.month(), q.day())


def qdate(d):
    return QDate(d.year, d.month, d.day)


def section(title, link_text=None, on=None, count=None):
    """Заголовок раздела + ссылка справа."""
    items = [lbl(title, "h2")]
    if count is not None:
        items.append(lbl(str(count), "muted"))
    items.append(STRETCH)
    link = None
    if link_text:
        link = btn(link_text, "link", on=on)
        items.append(link)
    return row(*items, spacing=8), link


def combo(items, current=None):
    """QComboBox из пар (значение, подпись); currentData() вернёт значение."""
    c = QComboBox()
    for val, text in items:
        c.addItem(text, val)
    if current is not None:
        i = c.findData(current)
        if i >= 0:
            c.setCurrentIndex(i)
    return c


class MapPlaceholder(QWidget):
    """Заглушка карты: схематичные улицы и маркер. В боевой версии — виджет карты OpenStreetMap (QtWebEngine / staticmap)."""

    def __init__(self, lat, lon, parent=None):
        super().__init__(parent)
        self.lat, self.lon = lat, lon
        self.setFixedHeight(150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect()
        p.fillRect(r, QColor("#DDE7F3" if not theme.is_dark() else "#24344D"))
        pen = QPen(QColor("#FFFFFF" if not theme.is_dark() else "#3B4F6E"), 5)
        p.setPen(pen)
        w, h = r.width(), r.height()
        for x in (0.15, 0.4, 0.7, 0.9):
            p.drawLine(int(w * x), 0, int(w * (x - 0.12)), h)
        for y in (0.2, 0.55, 0.85):
            p.drawLine(0, int(h * y), w, int(h * (y + 0.1)))
        p.setPen(QPen(QColor("#CFE0C8" if not theme.is_dark() else "#2E4A3B"), 1))
        p.setBrush(QColor("#CFE0C8" if not theme.is_dark() else "#2E4A3B"))
        p.drawRoundedRect(int(w * 0.5), int(h * 0.08), int(w * 0.22), int(h * 0.3), 6, 6)
        cx, cy = int(w * 0.46), int(h * 0.55)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.c("accent")))
        p.drawEllipse(cx - 10, cy - 22, 20, 20)
        p.drawPolygon([__import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(cx - 7, cy - 8),
                       __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(cx + 7, cy - 8),
                       __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(cx, cy + 4)])
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(cx - 4, cy - 16, 8, 8)
        p.setPen(QColor(theme.c("text2")))
        p.drawText(r.adjusted(8, 0, -8, -6), Qt.AlignRight | Qt.AlignBottom, f"{self.lat:.4f}, {self.lon:.4f}")
