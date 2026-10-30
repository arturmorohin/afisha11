# -*- coding: utf-8 -*-
"""
Тема оформления: палитры light/dark, генерация QSS, шрифты, иконки.

Две палитры (light и dark) строятся из одного набора токенов; контраст всех пар проверяется скриптом (см. doc/ux_data.py).
Цвета берутся везде одним способом:  theme.c("text")  ->  "#111827".
При смене темы вызывается theme.apply(app, "dark"): обновляется QSS и палитра Qt,
а текущий экран пересоздаёт оболочка (см. shell.py).

Иконки: файлы resources/icons/<имя>_dark.svg имеют ТЁМНЫЙ глиф (#111827) — для светлой темы,
<имя>_light.svg — СВЕТЛЫЙ глиф (#e3e3e3) — для тёмной темы.
"""
import os
import re
import tempfile

from PySide6.QtCore import QByteArray, QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer

ICON_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "resources", "icons")

MIN_WINDOW = (1024, 768)
SIDEBAR_W = 232
BASE_PX = 13            # базовый размер шрифта, px
RADIUS = 8

PALETTES = {
    "light": {
        "bg": "#F5F7FB", "card": "#FFFFFF", "card2": "#F3F4F6",
        "primary": "#172554", "button": "#2563EB", "button_hover": "#1D4ED8", "button_press": "#1E40AF",
        "on_button": "#FFFFFF", "accent": "#F97316", "accent_hover": "#EA580C",
        "text": "#111827", "text2": "#6B7280", "border": "#D1D5DB",
        "success": "#16A34A", "error": "#DC2626", "warning": "#D97706", "info": "#2563EB",
        "rating": "#FACC15", "focus": "#2563EB", "hover": "#EEF2FF", "selected": "#DBEAFE",
        "success_bg": "#DCFCE7", "error_bg": "#FEE2E2", "warning_bg": "#FEF3C7",
        "info_bg": "#DBEAFE", "neutral_bg": "#E5E7EB", "accent_bg": "#FFEDD5",
        "success_fg": "#15803D", "error_fg": "#B91C1C", "warning_fg": "#B45309",
        "info_fg": "#1D4ED8", "neutral_fg": "#374151", "accent_fg": "#C2410C",
        "banner_bg": "#FEF3C7", "banner_fg": "#92400E", "shadow": "#1F29371A",
        "on_accent": "#111827", "on_error": "#FFFFFF", "link": "#C2410C", "link_hover": "#9A3412",
    },
    "dark": {
        "bg": "#0F172A", "card": "#1E293B", "card2": "#273549",
        "primary": "#BFDBFE", "button": "#2563EB", "button_hover": "#1D4ED8", "button_press": "#1E40AF",
        "on_button": "#FFFFFF", "accent": "#F97316", "accent_hover": "#FB923C",
        "text": "#E3E3E3", "text2": "#94A3B8", "border": "#334155",
        "success": "#22C55E", "error": "#F87171", "warning": "#FBBF24", "info": "#60A5FA",
        "rating": "#FACC15", "focus": "#60A5FA", "hover": "#273549", "selected": "#1E3A8A",
        "success_bg": "#14532D", "error_bg": "#7F1D1D", "warning_bg": "#78350F",
        "info_bg": "#1E3A8A", "neutral_bg": "#334155", "accent_bg": "#7C2D12",
        "success_fg": "#86EFAC", "error_fg": "#FCA5A5", "warning_fg": "#FDE68A",
        "info_fg": "#BFDBFE", "neutral_fg": "#CBD5E1", "accent_fg": "#FDBA74",
        "banner_bg": "#78350F", "banner_fg": "#FDE68A", "shadow": "#00000055",
        "on_accent": "#0F172A", "on_error": "#0F172A", "link": "#F97316", "link_hover": "#FB923C",
    },
}


class _Theme(QObject):
    """Текущая тема (синглтон). Сигнал changed(name) уведомляет оболочку."""
    changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.name = "light"

    @property
    def colors(self):
        return PALETTES[self.name]


T = _Theme()


def c(key):
    """Цвет текущей темы по ключу, строка вида '#RRGGBB'."""
    return PALETTES[T.name][key]


def qc(key):
    """То же, но QColor (для QPainter)."""
    return QColor(c(key))


def is_dark():
    return T.name == "dark"


# ---------------------------------------------------------------- иконки
_icon_cache = {}


def pixmap(name, color=None, size=18):
    """Иконка как QPixmap. color — ключ палитры или '#hex'; None — штатный цвет темы."""
    key = (name, color, size, T.name)
    if key in _icon_cache:
        return _icon_cache[key]
    variant = "light" if is_dark() else "dark"
    path = os.path.join(ICON_DIR, f"{name}_{variant}.svg")
    with open(path, encoding="utf-8") as f:
        svg = f.read()
    if color:
        hexcol = PALETTES[T.name].get(color, color)
        svg = re.sub(r'fill="#[0-9a-fA-F]{3,8}"', f'fill="{hexcol}"', svg)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    scale = 2
    pm = QPixmap(size * scale, size * scale)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    renderer.render(p)
    p.end()
    pm.setDevicePixelRatio(scale)
    _icon_cache[key] = pm
    return pm


def icon(name, color=None, size=18):
    return QIcon(pixmap(name, color, size))


def check_glyph():
    """Белая галочка для QCheckBox: QSS принимает только файл, поэтому рисуем её один раз во временную папку."""
    d = os.path.join(tempfile.gettempdir(), "afisha11_ui")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "check_white.png")
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="14" height="14">'
           '<path fill="#FFFFFF" d="M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4L9 16.2z"/></svg>')
    pm = QPixmap(14, 14)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(p)
    p.end()
    pm.save(path, "PNG")
    return path.replace("\\", "/")


# ---------------------------------------------------------------- QSS
def build_qss(p):
    """Единая таблица стилей. Варианты кнопок задаются свойством variant."""
    return f"""
* {{ font-size: {BASE_PX}px; }}
QWidget {{ color: {p['text']}; }}
QMainWindow, QDialog, QWidget#screenHost, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {p['bg']}; }}
QDialog {{ background: {p['card']}; }}
QToolTip {{ background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']}; padding: 4px 8px; }}

QLabel {{ background: transparent; }}
QLabel[role="h1"] {{ font-size: 24px; font-weight: bold; color: {p['primary']}; }}
QLabel[role="h2"] {{ font-size: 18px; font-weight: bold; color: {p['primary']}; }}
QLabel[role="h3"] {{ font-size: 15px; font-weight: bold; color: {p['text']}; }}
QLabel[role="muted"] {{ color: {p['text2']}; }}
QLabel[role="small"] {{ color: {p['text2']}; font-size: 12px; }}
QLabel[role="error"] {{ color: {p['error_fg']}; font-size: 12px; }}
QLabel[role="ok"] {{ color: {p['success_fg']}; }}
QLabel[role="link"] {{ color: {p['link']}; }}
QLabel[role="brand"] {{ font-size: 26px; font-weight: bold; color: {p['primary']}; letter-spacing: 1px; }}
QLabel[role="kpi"] {{ font-size: 26px; font-weight: bold; color: {p['primary']}; }}

QFrame[card="true"] {{ background: {p['card']}; border: 1px solid {p['border']}; border-radius: 12px; }}
QFrame[card="true"] QLabel {{ border: none; }}
QFrame[card="flat"] {{ background: {p['card']}; border: none; border-radius: 12px; }}
QFrame[hoverCard="true"]:hover {{ border: 1px solid {p['focus']}; }}
QFrame[hoverCard="true"]:focus {{ border: 2px solid {p['focus']}; }}
QFrame[sep="true"] {{ background: {p['border']}; border: none; max-height: 1px; min-height: 1px; }}
QFrame#sidebar {{ background: {p['card']}; border: none; border-right: 1px solid {p['border']}; }}
QFrame#topbar {{ background: {p['card']}; border: none; border-bottom: 1px solid {p['border']}; }}
QFrame#statusbar {{ background: {p['card']}; border: none; border-top: 1px solid {p['border']}; }}
QFrame#footerbar {{ background: {p['card']}; border: none; border-top: 1px solid {p['border']}; }}
QFrame#banner {{ background: {p['banner_bg']}; border: none; border-bottom: 1px solid {p['warning']}; }}
QFrame#banner QLabel {{ color: {p['banner_fg']}; }}

QPushButton {{ background: {p['button']}; color: {p['on_button']}; border: 1px solid {p['button']};
    border-radius: {RADIUS}px; padding: 6px 16px; min-height: 20px; }}
QPushButton:hover {{ background: {p['button_hover']}; border-color: {p['button_hover']}; }}
QPushButton:pressed {{ background: {p['button_press']}; }}
QPushButton:disabled {{ background: {p['neutral_bg']}; color: {p['text2']}; border-color: {p['neutral_bg']}; }}
QPushButton:focus {{ border: 2px solid {p['focus']}; padding: 5px 15px; }}
QPushButton[variant="secondary"] {{ background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']}; }}
QPushButton[variant="secondary"]:hover {{ background: {p['hover']}; border-color: {p['focus']}; }}
QPushButton[variant="secondary"]:disabled {{ background: {p['card']}; color: {p['text2']}; border-color: {p['border']}; }}
QPushButton[variant="ghost"] {{ background: transparent; color: {p['text']}; border: 1px solid transparent; }}
QPushButton[variant="ghost"]:hover {{ background: {p['hover']}; }}
QPushButton[variant="ghost"]:disabled {{ background: transparent; color: {p['text2']}; }}
QPushButton[variant="danger"] {{ background: {p['card']}; color: {p['error']}; border: 1px solid {p['error']}; }}
QPushButton[variant="danger"]:hover {{ background: {p['error_bg']}; }}
QPushButton[variant="danger"]:disabled {{ background: {p['card']}; color: {p['text2']}; border-color: {p['border']}; }}
QPushButton[variant="dangerfill"] {{ background: {p['error']}; border-color: {p['error']}; color: {p['on_error']}; }}
QPushButton[variant="dangerfill"]:hover {{ background: {p['error_fg']}; border-color: {p['error_fg']}; }}
QPushButton[variant="accent"] {{ background: {p['accent']}; border-color: {p['accent']}; color: {p['on_accent']}; }}
QPushButton[variant="accent"]:hover {{ background: {p['accent_hover']}; border-color: {p['accent_hover']}; }}
QPushButton[variant="link"] {{ background: transparent; border: none; color: {p['link']}; padding: 2px 4px; min-height: 0; text-align: left; }}
QPushButton[variant="link"]:hover {{ background: transparent; text-decoration: underline; color: {p['link_hover']}; }}
QPushButton[variant="link"]:focus {{ border: none; padding: 2px 4px; text-decoration: underline; }}
QPushButton[variant="linkblue"] {{ background: transparent; border: none; color: {p['info']}; padding: 2px 4px; min-height: 0; text-align: left; }}
QPushButton[variant="linkblue"]:hover {{ background: transparent; text-decoration: underline; }}
QPushButton[variant="linkblue"]:focus {{ border: none; padding: 2px 4px; text-decoration: underline; }}
QPushButton[variant="icon"] {{ background: transparent; border: 1px solid transparent; padding: 4px; min-width: 22px; border-radius: 8px; }}
QPushButton[variant="icon"]:hover {{ background: {p['hover']}; }}
QPushButton[variant="chip"] {{ background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']};
    border-radius: 14px; padding: 4px 14px; min-height: 18px; }}
QPushButton[variant="chip"]:hover {{ border-color: {p['focus']}; background: {p['hover']}; }}
QPushButton[variant="chip"]:checked {{ background: {p['selected']}; border-color: {p['focus']}; color: {p['primary']}; font-weight: bold; }}
QPushButton[variant="tab"] {{ background: transparent; color: {p['text2']}; border: none; border-bottom: 2px solid transparent;
    border-radius: 0; padding: 8px 14px; }}
QPushButton[variant="tab"]:checked {{ color: {p['primary']}; border-bottom: 2px solid {p['button']}; font-weight: bold; }}
QPushButton[variant="nav"] {{ background: transparent; color: {p['text']}; border: none; border-radius: 8px;
    text-align: left; padding: 6px 12px; min-height: 18px; }}
QPushButton[variant="nav"]:hover {{ background: {p['hover']}; }}
QPushButton[variant="nav"][active="true"] {{ background: {p['selected']}; color: {p['primary']}; font-weight: bold; }}
QPushButton[variant="group"] {{ background: transparent; color: {p['text2']}; border: none; text-align: left;
    padding: 8px 12px 2px 12px; font-size: 11px; font-weight: bold; letter-spacing: 1px; min-height: 14px; }}
QPushButton[variant="group"]:hover {{ color: {p['text']}; background: transparent; }}

QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QDateEdit, QDateTimeEdit, QComboBox, QTimeEdit {{
    background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']}; border-radius: {RADIUS}px;
    padding: 5px 10px; min-height: 20px; selection-background-color: {p['selected']}; selection-color: {p['text']}; }}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus,
QDateTimeEdit:focus, QComboBox:focus, QTimeEdit:focus {{ border: 1px solid {p['focus']}; }}
QLineEdit[invalid="true"], QTextEdit[invalid="true"], QSpinBox[invalid="true"], QComboBox[invalid="true"],
QDateEdit[invalid="true"], QDateTimeEdit[invalid="true"], QDoubleSpinBox[invalid="true"] {{ border: 1px solid {p['error']}; }}
QLineEdit:disabled, QTextEdit:disabled, QSpinBox:disabled, QComboBox:disabled, QDateEdit:disabled {{ background: {p['card2']}; color: {p['text2']}; }}
QLineEdit[flat="true"] {{ border: none; background: transparent; padding: 4px 2px; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: none; border-left: 4px solid transparent; border-right: 4px solid transparent;
    border-top: 5px solid {p['text2']}; margin-right: 8px; }}
QComboBox QAbstractItemView {{ background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']};
    selection-background-color: {p['selected']}; selection-color: {p['text']}; outline: none; padding: 2px; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button,
QDateEdit::up-button, QDateEdit::down-button, QDateTimeEdit::up-button, QDateTimeEdit::down-button {{ width: 0; border: none; }}
QDateEdit::drop-down, QDateTimeEdit::drop-down {{ border: none; width: 22px; }}

QCheckBox, QRadioButton {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {p['border']}; border-radius: 4px; background: {p['card']}; }}
QCheckBox::indicator:checked {{ background: {p['button']}; border-color: {p['button']}; image: url({check_glyph()}); }}
QCheckBox::indicator:hover {{ border-color: {p['focus']}; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border: 1px solid {p['border']}; border-radius: 9px; background: {p['card']}; }}
QRadioButton::indicator:checked {{ background: {p['button']}; border: 4px solid {p['card']}; outline: 1px solid {p['button']}; }}

QTableWidget {{ background: {p['card']}; alternate-background-color: {p['card']}; border: 1px solid {p['border']};
    border-radius: 10px; gridline-color: {p['border']}; selection-background-color: {p['selected']};
    selection-color: {p['text']}; outline: none; }}
QTableWidget::item {{ padding: 4px 10px; border-bottom: 1px solid {p['border']}; }}
QTableWidget::item:hover {{ background: {p['hover']}; }}
QTableWidget::item:selected {{ background: {p['selected']}; color: {p['text']}; }}
QHeaderView {{ background: {p['card2']}; border: none; }}
QHeaderView::section {{ background: {p['card2']}; color: {p['neutral_fg']}; border: none; border-bottom: 1px solid {p['border']};
    padding: 8px 10px; font-weight: bold; font-size: 12px; }}
QTableCornerButton::section {{ background: {p['card2']}; border: none; }}

QListWidget {{ background: {p['card']}; border: 1px solid {p['border']}; border-radius: 10px; outline: none; }}
QListWidget::item {{ padding: 8px 10px; border-bottom: 1px solid {p['border']}; }}
QListWidget::item:hover {{ background: {p['hover']}; }}
QListWidget::item:selected {{ background: {p['selected']}; color: {p['text']}; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p['border']}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {p['text2']}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {p['border']}; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QProgressBar {{ background: {p['neutral_bg']}; border: none; border-radius: 6px; text-align: center; min-height: 12px;
    max-height: 14px; color: {p['text']}; font-size: 11px; }}
QProgressBar::chunk {{ background: {p['button']}; border-radius: 6px; }}

QMenu {{ background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 7px 22px 7px 14px; border-radius: 6px; }}
QMenu::item:selected {{ background: {p['selected']}; color: {p['text']}; }}
QMenu::separator {{ height: 1px; background: {p['border']}; margin: 4px 6px; }}

QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 4px 8px; }}
QToolButton:hover {{ background: {p['hover']}; }}
QToolButton::menu-indicator {{ image: none; }}

QGroupBox {{ border: 1px solid {p['border']}; border-radius: 10px; margin-top: 14px; padding: 12px; background: {p['card']}; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 6px; color: {p['text2']}; }}
QMessageBox {{ background: {p['card']}; }}

QLabel[badge] {{ border-radius: 9px; padding: 2px 10px; font-size: 12px; font-weight: bold; }}
QLabel[badge="success"] {{ background: {p['success_bg']}; color: {p['success_fg']}; }}
QLabel[badge="error"] {{ background: {p['error_bg']}; color: {p['error_fg']}; }}
QLabel[badge="warning"] {{ background: {p['warning_bg']}; color: {p['warning_fg']}; }}
QLabel[badge="info"] {{ background: {p['info_bg']}; color: {p['info_fg']}; }}
QLabel[badge="neutral"] {{ background: {p['neutral_bg']}; color: {p['neutral_fg']}; }}
QLabel[badge="accent"] {{ background: {p['accent_bg']}; color: {p['accent_fg']}; }}
QLabel[pill="true"] {{ background: {p['neutral_bg']}; color: {p['neutral_fg']}; border-radius: 10px; padding: 2px 10px; font-size: 12px; }}

QFrame#toast {{ background: {p['card']}; border: 1px solid {p['border']}; border-radius: 10px; }}
QFrame#toast[kind="success"] {{ border-left: 5px solid {p['success']}; }}
QFrame#toast[kind="error"] {{ border-left: 5px solid {p['error']}; }}
QFrame#toast[kind="warning"] {{ border-left: 5px solid {p['warning']}; }}
QFrame#toast[kind="info"] {{ border-left: 5px solid {p['info']}; }}
QFrame#toast QLabel {{ border: none; }}

QFrame[kpi="true"] {{ background: {p['card']}; border: 1px solid {p['border']}; border-radius: 12px; }}
QFrame[kpi="true"][clickable="true"]:hover {{ border: 1px solid {p['focus']}; background: {p['hover']}; }}
QFrame[kpi="true"][clickable="true"]:focus {{ border: 2px solid {p['focus']}; background: {p['hover']}; }}
QFrame[kpi="true"] QLabel {{ border: none; background: transparent; }}
QFrame[tile="true"] {{ background: {p['card']}; border: 1px solid {p['border']}; border-radius: 12px; }}
QFrame[tile="true"]:hover {{ border: 1px solid {p['focus']}; background: {p['hover']}; }}
QFrame[tile="true"]:focus {{ border: 2px solid {p['focus']}; background: {p['hover']}; }}
QFrame[tile="true"] QLabel {{ border: none; background: transparent; }}
QFrame[note="info"] {{ background: {p['info_bg']}; border: 1px solid {p['info']}; border-radius: 10px; }}
QFrame[note="warning"] {{ background: {p['warning_bg']}; border: 1px solid {p['warning']}; border-radius: 10px; }}
QFrame[note="error"] {{ background: {p['error_bg']}; border: 1px solid {p['error']}; border-radius: 10px; }}
QFrame[note="success"] {{ background: {p['success_bg']}; border: 1px solid {p['success']}; border-radius: 10px; }}
QFrame[note] QLabel {{ border: none; background: transparent; }}
QLabel[role="note_info"] {{ color: {p['info_fg']}; }}
QLabel[role="note_warning"] {{ color: {p['warning_fg']}; }}
QLabel[role="note_error"] {{ color: {p['error_fg']}; }}
QLabel[role="note_success"] {{ color: {p['success_fg']}; }}
QLabel[role="mono"] {{ font-family: "DejaVu Sans Mono", Consolas, monospace; font-size: 12px; }}
QLabel[role="big"] {{ font-size: 32px; font-weight: bold; color: {p['primary']}; }}
QLabel[role="price"] {{ font-size: 16px; font-weight: bold; color: {p['primary']}; }}

QSlider::groove:horizontal {{ height: 4px; background: {p['border']}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {p['button']}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {p['button']}; width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; }}
QSlider::handle:horizontal:hover {{ background: {p['button_hover']}; }}

QCalendarWidget QWidget {{ background: {p['card']}; color: {p['text']}; }}
QCalendarWidget QAbstractItemView:enabled {{ color: {p['text']}; selection-background-color: {p['button']}; selection-color: #FFFFFF; }}
QCalendarWidget QAbstractItemView:disabled {{ color: {p['text2']}; }}
QCalendarWidget QToolButton {{ color: {p['text']}; }}
QSplitter::handle {{ background: {p['border']}; }}
QTextEdit[mono="true"], QPlainTextEdit[mono="true"] {{ font-family: "DejaVu Sans Mono", Consolas, monospace; font-size: 12px; }}
QDialog QLabel[role="dlg_title"] {{ font-size: 18px; font-weight: bold; color: {p['primary']}; }}
"""


def apply(app, name):
    """Применить тему ко всему приложению (QSS + QPalette) и оповестить подписчиков."""
    T.name = name
    p = PALETTES[name]
    app.setStyle("Fusion")
    pal = QPalette()
    for role, key in [(QPalette.Window, "bg"), (QPalette.Base, "card"), (QPalette.AlternateBase, "card2"),
                      (QPalette.Text, "text"), (QPalette.WindowText, "text"), (QPalette.ButtonText, "text"),
                      (QPalette.Button, "card"), (QPalette.ToolTipBase, "card"), (QPalette.ToolTipText, "text"),
                      (QPalette.Highlight, "selected"), (QPalette.HighlightedText, "text"),
                      (QPalette.PlaceholderText, "text2")]:
        pal.setColor(role, QColor(p[key]))
    app.setPalette(pal)
    app.setStyleSheet(build_qss(p))
    T.changed.emit(name)


def setup_fonts(app):
    """Шрифт: Segoe UI/Inter, если есть в системе, иначе DejaVu Sans (кириллица есть)."""
    f = QFont()
    f.setFamilies(["Segoe UI", "Inter", "Roboto", "DejaVu Sans"])
    f.setPixelSize(BASE_PX)
    app.setFont(f)


def mono_font():
    f = QFont("DejaVu Sans Mono")
    f.setStyleHint(QFont.Monospace)
    f.setPixelSize(12)
    return f
