# -*- coding: utf-8 -*-
"""
Базовые виджеты прототипа: компоновка (col/row/card), подписи и кнопки, бейджи статусов, рейтинг-звёзды,
постер мероприятия, поле формы с валидацией, вкладки, фишки, пагинация, переключатель и т. п.
Все цвета берутся из theme.c(...), поэтому виджеты одинаково выглядят в светлой и тёмной темах.
"""
import hashlib

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QCursor, QFont, QFontMetrics, QIcon, QLinearGradient, QPainter, QPainterPath,
                           QPen)
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit,
                               QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from .. import fmt, theme
from ..i18n import tr

STRETCH = object()      # «пружина» в col()/row()


# ================================================================ компоновка
def _fill(layout, items):
    for it in items:
        if it is None:
            continue
        if it is STRETCH:
            layout.addStretch(1)
        elif isinstance(it, int):
            layout.addSpacing(it)
        elif isinstance(it, QLayout):
            layout.addLayout(it)
        elif isinstance(it, tuple):
            w, st = it
            layout.addWidget(w, st)
        else:
            layout.addWidget(it)


def _margins(m):
    if isinstance(m, int):
        return m, m, m, m
    if len(m) == 2:
        return m[0], m[1], m[0], m[1]
    return m


def col(*items, spacing=8, margins=0):
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(*_margins(margins))
    lay.setSpacing(spacing)
    _fill(lay, items)
    return w


def row(*items, spacing=8, margins=0, align=None):
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(*_margins(margins))
    lay.setSpacing(spacing)
    if align:
        lay.setAlignment(align)
    _fill(lay, items)
    return w


def flow(*items, spacing=8):
    """Ряд виджетов, который переносится на следующую строку, когда ширины не хватает (кнопки действий в узком окне)."""
    w = QWidget()
    lay = FlowLayout(w, margin=0, hspacing=spacing, vspacing=spacing)
    for it in items:
        if it is not None:
            lay.addWidget(it)
    return w


def repolish(w):
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


def card(*items, spacing=10, margins=16, hover=False, flat=False):
    f = QFrame()
    f.setProperty("card", "flat" if flat else "true")
    if hover:
        f.setProperty("hoverCard", "true")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(*_margins(margins))
    lay.setSpacing(spacing)
    _fill(lay, items)
    return f


class ClickableFrame(QFrame):
    """Рамка-кнопка: карточка мероприятия, плитка категории, KPI-плитка."""
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setFocusPolicy(Qt.StrongFocus)

    def hasHeightForWidth(self):
        return bool(self.layout() and self.layout().hasHeightForWidth())

    def heightForWidth(self, width):
        if self.layout():
            height = self.layout().totalHeightForWidth(max(1, width))
            if height >= 0: return height
        return super().heightForWidth(width)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(e)


def hsep():
    f = QFrame()
    f.setProperty("sep", "true")
    f.setFixedHeight(1)
    return f


# ================================================================ подписи и кнопки
class ElidedLabel(QLabel):
    """Однострочная подпись, которая при нехватке места обрезается с «…» (полный текст — в подсказке).
    Нужна заголовкам с длинными названиями мероприятий: они не должны расширять экран за пределы окна 1024×768."""

    def __init__(self, text="", parent=None):
        super().__init__("", parent)
        self._full = text
        self._busy = False
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._apply()

    def setText(self, text):
        self._full = text
        self._apply()

    def text(self):
        return self._full

    def sizeHint(self):
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance(self._full) + 2 * self.margin() + 2, super().sizeHint().height())

    def minimumSizeHint(self):
        return QSize(48, super().minimumSizeHint().height())

    def resizeEvent(self, e):
        self._apply()
        super().resizeEvent(e)

    def _apply(self):
        if self._busy:
            return
        self._busy = True
        try:
            w = max(0, self.contentsRect().width() - 2 * self.margin())
            shown = self.fontMetrics().elidedText(self._full, Qt.ElideRight, w) if w > 0 else self._full
            if QLabel.text(self) != shown:
                QLabel.setText(self, shown)
            self.setToolTip(self._full if shown != self._full else "")
        finally:
            self._busy = False


def lbl(text="", role=None, wrap=False, align=None, selectable=False, rich=False, elide=False):
    w = ElidedLabel(text) if elide else QLabel(text)
    w.setTextFormat(Qt.RichText if rich else Qt.PlainText)
    if role:
        w.setProperty("role", role)
    if wrap:
        w.setWordWrap(True)
    if align:
        w.setAlignment(align)
    if selectable:
        w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return w


_ICON_COLOR = {None: "on_button", "primary": "on_button", "accent": "on_button", "dangerfill": "on_button",
               "danger": "error", "link": "accent", "linkblue": "info", "secondary": None, "ghost": None,
               "icon": None, "chip": None, "tab": None, "nav": None}


def btn(text="", variant=None, icon=None, on=None, tip=None, checkable=False, checked=False, enabled=True,
        width=None, icon_size=16, shortcut_hint=None):
    b = QPushButton(text.replace("&", "&&"))        # «&» в тексте кнопки — не мнемоника (названия вроде «Data & AI Summit»)
    if variant:
        b.setProperty("variant", variant)
    if icon:
        ic = theme.icon(icon, _ICON_COLOR.get(variant), icon_size)
        if _ICON_COLOR.get(variant) == "on_button":      # у недоступной кнопки иконка серая, а не белая на сером
            ic.addPixmap(theme.pixmap(icon, "text2", icon_size), QIcon.Disabled)
        b.setIcon(ic)
        b.setIconSize(QSize(icon_size, icon_size))
    if tip:
        b.setToolTip(tip + (f"  ({shortcut_hint})" if shortcut_hint else ""))
    elif shortcut_hint:
        b.setToolTip(shortcut_hint)
    if checkable:
        b.setCheckable(True)
        b.setChecked(checked)
    if width:
        b.setFixedWidth(width)
    b.setEnabled(enabled)
    b.setCursor(QCursor(Qt.PointingHandCursor))
    if on is not None:
        b.clicked.connect(lambda _=False: on())
    return b


def icon_btn(icon, tip="", on=None, color=None, size=18):
    b = QPushButton()
    b.setProperty("variant", "icon")
    b.setIcon(theme.icon(icon, color, size))
    b.setIconSize(QSize(size, size))
    b.setToolTip(tip)
    b.setCursor(QCursor(Qt.PointingHandCursor))
    if on is not None:
        b.clicked.connect(lambda _=False: on())
    return b


def badge(text, kind="neutral"):
    w = QLabel(text)
    w.setProperty("badge", kind)
    w.setAlignment(Qt.AlignCenter)
    w.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    return w


# домен → статус → (текст, вид)
STATUS = {
    "event": {"draft": ("Черновик", "neutral"), "published": ("Опубликовано", "success"),
              "finished": ("Завершено", "info"), "cancelled": ("Отменено", "error")},
    "order": {"new": ("Ожидает оплаты", "warning"), "paid": ("Оплачен", "success"), "completed": ("Завершён", "info"),
              "cancelled": ("Отменён", "neutral"), "refunded": ("Возвращён", "accent")},
    "ticket": {"valid": ("Действителен", "success"), "used": ("Использован", "neutral"),
               "refunded": ("Возвращён", "accent"), "cancelled": ("Отменён", "neutral")},
    "review": {"pending": ("На проверке", "warning"), "approved": ("Опубликован", "success"),
               "rejected": ("Отклонён", "error")},
    "user": {"active": ("Активен", "success"), "blocked": ("Заблокирован", "error"), "deleted": ("Удалён", "neutral")},
    "cache": {"fresh": ("Актуален", "success"), "stale": ("Устарел", "warning"), "error": ("Ошибка", "error"),
              "invalidated": ("Инвалидирован", "neutral")},
    "sync": {"pending": ("Ожидает", "warning"), "applied": ("Применено", "success"),
             "conflict": ("Конфликт", "error"), "failed": ("Ошибка", "error")},
    "level": {"DEBUG": ("DEBUG", "neutral"), "INFO": ("INFO", "info"), "WARNING": ("WARNING", "warning"),
              "ERROR": ("ERROR", "error")},
    "http": {},
}


def status_text(domain, status):
    return STATUS[domain].get(status, (str(status), "neutral"))


def status_badge(domain, status):
    t, k = status_text(domain, status)
    return badge(t, k)


def http_badge(code):
    return badge(str(code), "success" if 200 <= code < 300 else ("warning" if code == 429 else "error"))


# ================================================================ рейтинг
class Stars(QWidget):
    """Пять звёзд, значение 0..5 (с половинками)."""

    def __init__(self, value=0.0, size=16, parent=None):
        super().__init__(parent)
        self.value = value
        self.size_px = size
        self.setFixedSize(size * 5 + 4 * 2, size)

    def set_value(self, v):
        self.value = v
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for i in range(5):
            if self.value >= i + 0.75:
                pm = theme.pixmap("star_rate_fill", "rating", self.size_px)
            elif self.value >= i + 0.25:
                pm = theme.pixmap("star_rate_half", "rating", self.size_px)
            else:
                pm = theme.pixmap("star_rate", "border", self.size_px)
            p.drawPixmap(i * (self.size_px + 2), 0, pm)


class RatingInput(Stars):
    """Выбор оценки 1–5 щелчком; наведение показывает предварительный выбор."""
    changed = Signal(int)

    def __init__(self, value=0, size=30, parent=None):
        super().__init__(value, size, parent)
        self._hover = 0
        self.setMouseTracking(True)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setFocusPolicy(Qt.StrongFocus)

    def _idx(self, x):
        return max(1, min(5, int(x // (self.size_px + 2)) + 1))

    def mouseMoveEvent(self, e):
        self._hover = self._idx(e.position().x())
        self.update()

    def leaveEvent(self, _):
        self._hover = 0
        self.update()

    def mousePressEvent(self, e):
        self.set_rating(self._idx(e.position().x()))

    def keyPressEvent(self, e):
        if Qt.Key_1 <= e.key() <= Qt.Key_5:
            self.set_rating(e.key() - Qt.Key_0)
        elif e.key() == Qt.Key_Right:
            self.set_rating(min(5, int(self.value) + 1))
        elif e.key() == Qt.Key_Left:
            self.set_rating(max(1, int(self.value) - 1))
        else:
            super().keyPressEvent(e)

    def set_rating(self, v):
        self.value = v
        self.changed.emit(int(v))
        self.update()

    def paintEvent(self, _):
        shown = self._hover or self.value
        p = QPainter(self)
        for i in range(5):
            pm = theme.pixmap("star_rate_fill" if shown >= i + 1 else "star_rate",
                              "rating" if shown >= i + 1 else "border", self.size_px)
            p.drawPixmap(i * (self.size_px + 2), 0, pm)


def rating_row(value, count=None, size=14):
    """Звёзды + число + (N отзывов)."""
    items = [Stars(value, size), lbl(fmt.rating(value) if value else "нет оценок", "h3" if value else "muted")]
    if count is not None and value:
        items.append(lbl(f"({count} {fmt.plural(count, 'отзыв', 'отзыва', 'отзывов')})", "small"))
    items.append(STRETCH)
    return row(*items, spacing=6)


# ================================================================ постер, аватар
POSTER = {1: ("#1D4ED8", "#7C3AED"), 2: ("#9D174D", "#F97316"), 3: ("#0E7490", "#14B8A6"), 4: ("#B45309", "#F59E0B"),
          5: ("#1E3A8A", "#38BDF8"), 6: ("#166534", "#84CC16"), 7: ("#3F3F46", "#8B5CF6"), 8: ("#BE123C", "#FB923C")}


class Poster(QWidget):
    """Постер вместо картинки: градиент категории, крупная буква названия, плашка с датой."""

    def __init__(self, title, category_id, category_name="", starts_at=None, h=140, radius=10, parent=None):
        super().__init__(parent)
        self.title, self.cid, self.cname, self.starts_at, self.radius = title, category_id, category_name, starts_at, radius
        self.setFixedHeight(h)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c1, c2 = POSTER.get(self.cid, ("#1D4ED8", "#7C3AED"))
        r = self.rect()
        path = QPainterPath()
        path.addRoundedRect(r, self.radius, self.radius)
        p.setClipPath(path)
        g = QLinearGradient(0, 0, r.width(), r.height())
        g.setColorAt(0, QColor(c1))
        g.setColorAt(1, QColor(c2))
        p.fillRect(r, g)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 38))
        p.drawEllipse(QPoint(int(r.width() * 0.82), int(r.height() * 0.2)), int(r.height() * 0.55), int(r.height() * 0.55))
        p.setBrush(QColor(255, 255, 255, 24))
        p.drawEllipse(QPoint(int(r.width() * 0.15), int(r.height() * 0.95)), int(r.height() * 0.7), int(r.height() * 0.7))
        f = QFont(self.font())
        f.setPixelSize(int(r.height() * 0.62))
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(255, 255, 255, 70))
        letter = next((ch for ch in self.title if ch.isalpha()), "A").upper()
        p.drawText(QRect(r.width() - int(r.height() * 0.9), int(r.height() * 0.1), int(r.height() * 0.8), int(r.height() * 0.8)),
                   Qt.AlignCenter, letter)
        if self.cname:
            f2 = QFont(self.font())
            f2.setPixelSize(11)
            f2.setBold(True)
            f2.setLetterSpacing(QFont.AbsoluteSpacing, 1)
            p.setFont(f2)
            p.setPen(QColor(255, 255, 255, 230))
            p.drawText(QRect(12, r.height() - 28, r.width() - 24, 20), Qt.AlignLeft | Qt.AlignVCenter, self.cname.upper())
        if self.starts_at:
            box = QRect(10, 10, 46, 44)
            p.setBrush(QColor(255, 255, 255, 245))
            p.drawRoundedRect(box, 8, 8)
            f3 = QFont(self.font())
            f3.setPixelSize(18)
            f3.setBold(True)
            p.setFont(f3)
            p.setPen(QColor("#172554"))
            p.drawText(QRect(box.x(), box.y() + 3, box.width(), 24), Qt.AlignCenter, str(self.starts_at.day))
            f4 = QFont(self.font())
            f4.setPixelSize(11)
            p.setFont(f4)
            p.setPen(QColor("#6B7280"))
            p.drawText(QRect(box.x(), box.y() + 24, box.width(), 16), Qt.AlignCenter, fmt.MONTHS_SHORT[self.starts_at.month - 1])


class Avatar(QWidget):
    def __init__(self, name, size=32, parent=None):
        super().__init__(parent)
        self.name, self.px = name, size
        self.setFixedSize(size, size)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = int(hashlib.md5(self.name.encode()).hexdigest()[:6], 16)
        col_ = QColor.fromHsv(h % 360, 140, 190)
        p.setBrush(col_)
        p.setPen(Qt.NoPen)
        p.drawEllipse(self.rect())
        parts = [x for x in self.name.split() if x]
        ini = (parts[0][0] + (parts[1][0] if len(parts) > 1 else "")).upper() if parts else "?"
        f = QFont(self.font())
        f.setPixelSize(int(self.px * 0.4))
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#FFFFFF"))
        p.drawText(self.rect(), Qt.AlignCenter, ini)


# ================================================================ поля форм
class Field(QWidget):
    """Подпись + элемент ввода + строка подсказки/ошибки. Ошибка подсвечивает рамку элемента (invalid=true)."""

    def __init__(self, label, widget, hint="", required=False, rule=None, parent=None):
        super().__init__(parent)
        self.widget = widget
        self.rule = rule
        self._hint = hint
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        if label:
            self.label = lbl(label + (" *" if required else ""), "small")
            lay.addWidget(self.label)
        lay.addWidget(widget)
        self.msg = lbl(hint, "small", wrap=True)
        self.msg.setVisible(bool(hint))
        lay.addWidget(self.msg)
        self._touched = False
        if rule is not None:
            self._connect_instant(widget)

    def _connect_instant(self, w):
        """Мгновенная проверка (SRS 3.3): правило срабатывает при каждом изменении значения, начиная с первой правки."""
        if hasattr(w, "textChanged"):
            w.textChanged.connect(lambda *_: self._on_change())
        elif hasattr(w, "currentIndexChanged"):
            w.currentIndexChanged.connect(lambda *_: self._on_change())
        elif hasattr(w, "stateChanged"):
            w.stateChanged.connect(lambda *_: self._on_change())
        elif hasattr(w, "valueChanged"):
            w.valueChanged.connect(lambda *_: self._on_change())

    def _on_change(self):
        self._touched = True
        self.check()

    def check(self):
        """True, если значение допустимо; иначе показывает сообщение."""
        if self.rule is None:
            return True
        err = self.rule()
        if err:
            self.set_error(err)
            return False
        self.clear_error()
        return True

    def set_error(self, text):
        self.widget.setProperty("invalid", True)
        repolish(self.widget)
        self.msg.setText(text)
        self.msg.setProperty("role", "error")
        repolish(self.msg)
        self.msg.setVisible(True)

    def clear_error(self):
        self.widget.setProperty("invalid", False)
        repolish(self.widget)
        self.msg.setText(self._hint)
        self.msg.setProperty("role", "small")
        repolish(self.msg)
        self.msg.setVisible(bool(self._hint))


def line_edit(placeholder="", text="", password=False, max_len=None, read_only=False):
    e = QLineEdit(text)
    e.setPlaceholderText(placeholder)
    if max_len:
        e.setMaxLength(max_len)
    e.setReadOnly(read_only)
    if password:
        e.setEchoMode(QLineEdit.Password)
        act = e.addAction(theme.icon("visibility_off", "text2", 18), QLineEdit.TrailingPosition)
        act.setToolTip("Показать пароль")

        def toggle():
            show = e.echoMode() == QLineEdit.Password
            e.setEchoMode(QLineEdit.Normal if show else QLineEdit.Password)
            act.setIcon(theme.icon("visibility_on" if show else "visibility_off", "text2", 18))
        act.triggered.connect(toggle)
    return e


def search_edit(placeholder="Поиск…"):
    e = QLineEdit()
    e.setPlaceholderText(placeholder)
    e.setClearButtonEnabled(True)
    e.addAction(theme.icon("search", "text2", 18), QLineEdit.LeadingPosition)
    return e


def password_strength(pw):
    """(0..4, текст) — индикатор надёжности пароля и сама проверка политики.
    Политика: не меньше 8 символов, строчные и заглавные буквы, цифра. Уровень 3 («Хороший») значит, что все три
    требования выполнены — пароль принимается; уровень 4 («Надёжный») — дополнительно есть специальный символ."""
    base = sum([len(pw) >= 8, any(c.islower() for c in pw) and any(c.isupper() for c in pw), any(c.isdigit() for c in pw)])
    score = base + (1 if base == 3 and any(not c.isalnum() for c in pw) else 0)
    return score, ["Слишком простой", "Слабый", "Средний", "Хороший", "Надёжный"][score]


class StrengthBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.score = 0
        self.setFixedHeight(18)

    def set_password(self, pw):
        self.score = password_strength(pw)[0] if pw else 0
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        colors = ["error", "error", "warning", "success", "success"]
        w = (self.width() - 3 * 6) / 4
        for i in range(4):
            p.setBrush(theme.qc(colors[self.score]) if i < self.score else theme.qc("neutral_bg"))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRect(int(i * (w + 6)), 2, int(w), 6), 3, 3)
        if self.score or True:
            p.setPen(theme.qc("text2"))
            f = QFont(self.font())
            f.setPixelSize(11)
            p.setFont(f)
            txt = password_strength("x" * 0)[1] if not self.score else ["", "Слабый", "Средний", "Хороший", "Надёжный"][self.score]
            p.drawText(QRect(0, 8, self.width(), 12), Qt.AlignLeft | Qt.AlignVCenter, txt)


class Switch(QPushButton):
    """Переключатель on/off на иконках toggle_on / toggle_off."""

    def __init__(self, checked=False, on_change=None, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setProperty("variant", "icon")
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setIconSize(QSize(38, 38))
        self.toggled.connect(self._icon)
        self._icon(checked)
        if on_change:
            self.toggled.connect(on_change)

    def _icon(self, on):
        self.setIcon(theme.icon("toggle_on" if on else "toggle_off", "button" if on else "text2", 38))


# ================================================================ вкладки, фишки
class Tabs(QWidget):
    """Горизонтальные вкладки + стек страниц. add(key, title, widget)."""
    changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.bar = QHBoxLayout()
        self.bar.setSpacing(0)
        self.bar.setContentsMargins(0, 0, 0, 0)
        holder = QWidget()
        holder.setLayout(self.bar)
        lay.addWidget(holder)
        lay.addWidget(hsep())
        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.keys = []
        self._btns = {}
        self.bar.addStretch(1)

    def add(self, key, title, widget):
        b = btn(title, "tab", checkable=True)
        self.group.addButton(b)
        self.bar.insertWidget(len(self.keys), b)
        self.keys.append(key)
        self._btns[key] = b
        self.stack.addWidget(widget)
        b.clicked.connect(lambda _=False, k=key: self.select(k))
        if len(self.keys) == 1:
            b.setChecked(True)
        return widget

    def select(self, key):
        self._btns[key].setChecked(True)
        self.stack.setCurrentIndex(self.keys.index(key))
        self.changed.emit(key)

    @property
    def current(self):
        return self.keys[self.stack.currentIndex()]


class ChipGroup(QWidget):
    """Набор «фишек»; multi=True — несколько выбранных. items = [(key, text)]."""
    changed = Signal()

    def __init__(self, items, multi=True, selected=(), parent=None):
        super().__init__(parent)
        self.multi = multi
        self.btns = {}
        lay = FlowLayout(self, margin=0, hspacing=8, vspacing=8)
        self.group = QButtonGroup(self)
        self.group.setExclusive(not multi)
        for key, text in items:
            b = btn(text, "chip", checkable=True, checked=key in selected)
            self.btns[key] = b
            self.group.addButton(b)
            b.toggled.connect(lambda *_: self.changed.emit())
            lay.addWidget(b)

    @property
    def selected(self):
        return [k for k, b in self.btns.items() if b.isChecked()]

    def set_selected(self, keys):
        for k, b in self.btns.items():
            b.setChecked(k in keys)


# ================================================================ раскладки
class FlowLayout(QLayout):
    """Перенос по строкам (для фишек и тегов)."""

    def __init__(self, parent=None, margin=0, hspacing=8, vspacing=8):
        super().__init__(parent)
        self._items, self._h, self._v = [], hspacing, vspacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._do(QRect(0, 0, w, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return s + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do(self, rect, test):
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, lh = eff.x(), eff.y(), 0
        for it in self._items:
            sh = it.sizeHint()
            nx = x + sh.width() + self._h
            if nx - self._h > eff.right() + 1 and lh > 0:
                x = eff.x()
                y += lh + self._v
                nx = x + sh.width() + self._h
                lh = 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), sh))
            x = nx
            lh = max(lh, sh.height())
        return y + lh - rect.y() + m.bottom()


class CardGrid(QLayout):
    """Сетка карточек равной ширины: число колонок зависит от ширины окна (адаптивная вёрстка)."""

    def __init__(self, parent=None, min_w=250, gap=14, max_cols=6):
        super().__init__(parent)
        self._items, self.min_w, self.gap, self.max_cols = [], min_w, gap, max_cols
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def cols(self, w):
        return max(1, min(self.max_cols, (w + self.gap) // (self.min_w + self.gap)))

    def heightForWidth(self, w):
        return self._do(QRect(0, 0, w, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do(rect, False)

    def sizeHint(self):
        return QSize(self.min_w, 100)

    def minimumSize(self):
        return QSize(self.min_w, 60)

    def _do(self, rect, test):
        if not self._items:
            return 0
        n = self.cols(rect.width())
        cw = (rect.width() - self.gap * (n - 1)) // n
        y, rh = rect.y(), 0
        for i, it in enumerate(self._items):
            c = i % n
            if c == 0 and i:
                y += rh + self.gap
                rh = 0
            h = it.heightForWidth(cw) if it.hasHeightForWidth() else it.sizeHint().height()
            if not test:
                it.setGeometry(QRect(rect.x() + c * (cw + self.gap), y, cw, h))
            rh = max(rh, h)
        return y + rh - rect.y()


def card_grid(widgets, min_w=250, gap=14, max_cols=6):
    w = QWidget()
    lay = CardGrid(w, min_w=min_w, gap=gap, max_cols=max_cols)
    for x in widgets:
        lay.addWidget(x)
    return w


# ================================================================ составные блоки
def note(text, kind="info", title=None, action=None):
    """Информационная плашка: info / warning / error / success."""
    f = QFrame()
    f.setProperty("note", kind)
    lay = QHBoxLayout(f)
    lay.setContentsMargins(12, 10, 12, 10)
    lay.setSpacing(10)
    ic = QLabel()
    ic.setPixmap(theme.pixmap({"info": "info", "warning": "warning", "error": "error", "success": "check_circle"}[kind],
                              {"info": "info_fg", "warning": "warning_fg", "error": "error_fg", "success": "success_fg"}[kind], 20))
    ic.setAlignment(Qt.AlignTop)
    lay.addWidget(ic, 0, Qt.AlignTop)
    body = QVBoxLayout()
    body.setSpacing(2)
    if title:
        t = lbl(title, "h3")
        body.addWidget(t)
    body.addWidget(lbl(text, f"note_{kind}", wrap=True))
    lay.addLayout(body, 1)
    if action:
        lay.addWidget(action, 0, Qt.AlignVCenter)
    return f


def empty_state(title, text="", icon="search", action=None):
    inner = [lbl("", align=Qt.AlignCenter)]
    pm = QLabel()
    pm.setPixmap(theme.pixmap(icon, "text2", 44))
    pm.setAlignment(Qt.AlignCenter)
    items = [pm, lbl(title, "h3", align=Qt.AlignCenter)]
    if text:
        items.append(lbl(text, "muted", wrap=True, align=Qt.AlignCenter))
    if action:
        items.append(row(STRETCH, action, STRETCH))
    return card(*items, spacing=8, margins=(24, 32))


def kpi(title, value, sub="", clickable=False, icon=None, kind=None):
    """Плитка-показатель. Возвращает ClickableFrame; clicked срабатывает, если clickable."""
    f = ClickableFrame()
    f.setProperty("kpi", "true")
    f.setProperty("clickable", "true" if clickable else "false")
    if not clickable:
        f.setCursor(QCursor(Qt.ArrowCursor))
        f.setFocusPolicy(Qt.NoFocus)
    lay = QVBoxLayout(f)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(2)
    head = QHBoxLayout()
    head.addWidget(lbl(title, "small", elide=True), 1)          # длинное название обрезается с «…» и показывается в подсказке
    if icon:
        ic = QLabel()
        ic.setPixmap(theme.pixmap(icon, kind or "text2", 18))
        head.addWidget(ic)
    lay.addLayout(head)
    v = lbl(str(value), "kpi")
    if kind:
        v.setStyleSheet(f"color: {theme.c(kind)};")
    lay.addWidget(v)
    if sub:
        lay.addWidget(lbl(sub, "small", wrap=True))
    return f


class PageBar(QWidget):
    """Пагинация: «Показано 1–12 из 45» + кнопки страниц."""
    page_changed = Signal(int)

    def __init__(self, total=0, page_size=12, page=1, parent=None):
        super().__init__(parent)
        self.total, self.size, self.page = total, page_size, page
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(0, 4, 0, 0)
        self.lay.setSpacing(6)
        self._build()

    @property
    def pages(self):
        return max(1, -(-self.total // self.size))

    def set_total(self, total, page=None):
        self.total = total
        if page is not None:
            self.page = page
        self.page = min(self.page, self.pages)
        self._build()

    def go(self, p):
        p = max(1, min(self.pages, p))
        if p != self.page:
            self.page = p
            self._build()
            self.page_changed.emit(p)

    def _build(self):
        while self.lay.count():
            it = self.lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        a = (self.page - 1) * self.size + 1 if self.total else 0
        b = min(self.total, self.page * self.size)
        self.lay.addWidget(lbl(f"Показано {a}–{b} из {self.total}" if self.total else "Нет записей", "small"))
        self.lay.addStretch(1)
        if self.pages > 1:
            self.prev_btn = icon_btn("chevron_left", "Предыдущая страница", lambda: self.go(self.page - 1))
            self.prev_btn.setEnabled(self.page > 1)
            self.lay.addWidget(self.prev_btn)
            shown = sorted({1, self.pages, self.page - 1, self.page, self.page + 1} & set(range(1, self.pages + 1)))
            last = 0
            for p in shown:
                if p - last > 1:
                    self.lay.addWidget(lbl("…", "muted"))
                b_ = btn(str(p), "chip", checkable=True, checked=(p == self.page), on=lambda p=p: self.go(p))
                b_.setFixedWidth(36)
                self.lay.addWidget(b_)
                last = p
            self.next_btn = icon_btn("chevron_right", "Следующая страница", lambda: self.go(self.page + 1))
            self.next_btn.setEnabled(self.page < self.pages)
            self.lay.addWidget(self.next_btn)


def paginate(rows, page, size):
    return rows[(page - 1) * size: page * size]


class StepBar(QWidget):
    """Индикатор шагов мастера: ① Файл — ② Сопоставление — ③ Проверка — ④ Готово."""

    def __init__(self, steps, current=0, parent=None):
        super().__init__(parent)
        self.steps, self.current = steps, current
        self.setFixedHeight(48)

    def set_current(self, i):
        self.current = i
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        n = len(self.steps)
        pad = 64
        span = max(1, self.width() - 2 * pad)
        xs = [pad + (span * i // (n - 1) if n > 1 else span // 2) for i in range(n)]
        f = QFont(self.font())
        f.setPixelSize(12)
        for i, name in enumerate(self.steps):
            cx = xs[i]
            done, cur = i < self.current, i == self.current
            if i < n - 1:
                p.setPen(QPen(theme.qc("success" if done else "border"), 2))
                p.drawLine(cx + 19, 18, xs[i + 1] - 19, 18)
            p.setPen(Qt.NoPen)
            p.setBrush(theme.qc("success") if done else (theme.qc("button") if cur else theme.qc("card2")))
            p.drawEllipse(QPoint(cx, 18), 13, 13)
            p.setPen(QColor("#FFFFFF") if (done or cur) else theme.qc("text2"))
            fb = QFont(self.font())
            fb.setPixelSize(12)
            fb.setBold(True)
            p.setFont(fb)
            p.drawText(QRect(cx - 13, 5, 26, 26), Qt.AlignCenter, "✓" if done else str(i + 1))
            p.setFont(f)
            p.setPen(theme.qc("text") if cur else theme.qc("text2"))
            p.drawText(QRect(cx - 60, 33, 120, 14), Qt.AlignCenter, name)


class Countdown(QLabel):
    """Обратный отсчёт mm:ss; по истечении испускает expired."""
    expired = Signal()

    def __init__(self, seconds, parent=None):
        super().__init__(parent)
        self.left = int(seconds)
        self.setProperty("role", "kpi")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self._show()
        self.timer.start(1000)

    def _show(self):
        self.setText(f"{self.left // 60:02d}:{self.left % 60:02d}")
        self.setStyleSheet(f"color: {theme.c('error' if self.left < 120 else 'primary')};")

    def _tick(self):
        self.left -= 1
        self._show()
        if self.left <= 0:
            self.timer.stop()
            self.expired.emit()

    def stop(self):
        self.timer.stop()


class StateFlow(QWidget):
    """Диаграмма состояний: пройденный путь закрашен, допустимые следующие состояния показаны пунктиром.
    path = [(ключ, подпись, вид)], nxt = [(ключ, подпись)]; вид — success/error/accent/info/neutral/warning.
    vertical=True — узлы друг под другом (для узких боковых панелей)."""

    NODE_W, NODE_H, GAP = 118, 34, 26

    def __init__(self, path, nxt=(), vertical=False, parent=None):
        super().__init__(parent)
        self.path, self.nxt, self.vertical = path, list(nxt), vertical
        n = len(path) + len(self.nxt)
        if vertical:
            self.setFixedHeight(n * self.NODE_H + (n - 1) * 18 + 6)
            self.setMinimumWidth(self.NODE_W + 40)
        else:
            self.setFixedHeight(64)
            self.setMinimumWidth(self.NODE_W * n + self.GAP * (n - 1) + 4)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        nodes = [(k, t, kind, True) for k, t, kind in self.path] + [(k, t, "neutral", False) for k, t in self.nxt]
        w, h, gap = self.NODE_W, self.NODE_H, (18 if self.vertical else self.GAP)
        x, y = 2, (2 if self.vertical else 14)
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setBold(True)
        p.setFont(f)
        for i, (k, t, kind, done) in enumerate(nodes):
            r = QRect(x, y, w, h)
            if i:
                p.setPen(QPen(theme.qc("text2"), 1.5, Qt.SolidLine if done else Qt.DashLine))
                if self.vertical:
                    cx = x + w // 2
                    p.drawLine(cx, y - gap + 2, cx, y - 2)
                    p.drawLine(cx - 4, y - 8, cx, y - 2)
                    p.drawLine(cx + 4, y - 8, cx, y - 2)
                else:
                    p.drawLine(x - gap + 2, y + h // 2, x - 2, y + h // 2)
                    p.drawLine(x - 8, y + h // 2 - 4, x - 2, y + h // 2)
                    p.drawLine(x - 8, y + h // 2 + 4, x - 2, y + h // 2)
            if done:
                last = i == len(self.path) - 1
                bg = theme.qc(kind + "_bg")
                fg = theme.qc(kind + "_fg")
                p.setBrush(bg)
                p.setPen(QPen(theme.qc(kind if kind != "neutral" else "border"), 2 if last else 1))
            else:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(theme.qc("border"), 1.4, Qt.DashLine))
                fg = theme.qc("text2")
            p.drawRoundedRect(r, 9, 9)
            p.setPen(fg)
            p.drawText(r, Qt.AlignCenter, t)
            if self.vertical:
                y += h + gap
            else:
                x += w + gap


class QrPlaceholder(QWidget):
    """Псевдо-QR из кода билета (детерминированный узор + три поисковых квадрата). В боевой версии — настоящий QR (qrcode)."""

    def __init__(self, code, size=210, parent=None):
        super().__init__(parent)
        self.code, self.px = code, size
        self.setFixedSize(size, size)

    def paintEvent(self, _):
        p = QPainter(self)
        n = 29
        cell = self.px / n
        p.fillRect(self.rect(), QColor("#FFFFFF"))
        seed = hashlib.sha256(self.code.encode()).digest()
        bits = []
        for b in seed * 4:
            bits += [(b >> i) & 1 for i in range(8)]
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#111827"))

        def finder(ox, oy):
            p.setBrush(QColor("#111827"))
            p.drawRect(int(ox * cell), int(oy * cell), int(7 * cell), int(7 * cell))
            p.setBrush(QColor("#FFFFFF"))
            p.drawRect(int((ox + 1) * cell), int((oy + 1) * cell), int(5 * cell), int(5 * cell))
            p.setBrush(QColor("#111827"))
            p.drawRect(int((ox + 2) * cell), int((oy + 2) * cell), int(3 * cell), int(3 * cell))
        k = 0
        for y in range(n):
            for x in range(n):
                if (x < 8 and y < 8) or (x > n - 9 and y < 8) or (x < 8 and y > n - 9):
                    continue
                if bits[k % len(bits)]:
                    p.drawRect(int(x * cell), int(y * cell), int(cell) + 1, int(cell) + 1)
                k += 1
        finder(0, 0)
        finder(n - 7, 0)
        finder(0, n - 7)
