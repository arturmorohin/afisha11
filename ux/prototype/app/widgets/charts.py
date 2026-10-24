# -*- coding: utf-8 -*-
"""Простые диаграммы на QPainter в цветах темы: столбцы, линии, горизонтальные полосы."""
import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import theme


def nice_max(v):
    if v <= 0:
        return 1
    exp = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * exp:
            return m * exp
    return 10 * exp


class _Base(QWidget):
    def __init__(self, height, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(height)

    def font_px(self, px, bold=False):
        f = QFont(self.font())
        f.setPixelSize(px)
        f.setBold(bold)
        return f


class BarChart(_Base):
    """Столбцы: data = [(подпись, значение)]."""

    def __init__(self, data, color="button", height=200, unit="", parent=None):
        super().__init__(height, parent)
        self.data, self.color, self.unit = data, color, unit

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        L, R, T, B = 40, 8, 14, 26
        w, h = self.width() - L - R, self.height() - T - B
        mx = nice_max(max([v for _, v in self.data] + [1]))
        p.setFont(self.font_px(11))
        for i in range(5):
            y = T + h - h * i / 4
            p.setPen(QPen(theme.qc("border"), 1, Qt.DotLine if i else Qt.SolidLine))
            p.drawLine(L, int(y), L + w, int(y))
            p.setPen(theme.qc("text2"))
            p.drawText(QRect(0, int(y) - 8, L - 6, 16), Qt.AlignRight | Qt.AlignVCenter, f"{mx * i / 4:g}")
        n = max(1, len(self.data))
        slot = w / n
        bw = min(34, slot * 0.62)
        step = max(1, math.ceil(n / max(1, int(w // 46))))
        for i, (lab, v) in enumerate(self.data):
            x = L + slot * i + (slot - bw) / 2
            bh = h * v / mx
            path = QPainterPath()
            path.addRoundedRect(QRectF(x, T + h - bh, bw, max(bh, 0)), 4, 4)
            p.fillPath(path, theme.qc(self.color))
            if bw >= 22 and n <= 16 and v:
                p.setPen(theme.qc("text"))
                p.drawText(QRect(int(x - 6), int(T + h - bh - 16), int(bw + 12), 14), Qt.AlignCenter, f"{v:g}")
            if i % step == 0:
                p.setPen(theme.qc("text2"))
                p.drawText(QRect(int(x - 14), T + h + 6, int(bw + 28), 16), Qt.AlignCenter, str(lab))


class LineChart(_Base):
    """Линии: series = [(имя, [значения], ключ цвета)], labels — подписи оси X."""

    def __init__(self, series, labels, height=200, parent=None):
        super().__init__(height, parent)
        self.series, self.labels = series, labels

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        L, R, T, B = 40, 10, 26, 26
        w, h = self.width() - L - R, self.height() - T - B
        mx = nice_max(max([max(s[1]) for s in self.series if s[1]] + [1]))
        p.setFont(self.font_px(11))
        for i in range(5):
            y = T + h - h * i / 4
            p.setPen(QPen(theme.qc("border"), 1, Qt.DotLine if i else Qt.SolidLine))
            p.drawLine(L, int(y), L + w, int(y))
            p.setPen(theme.qc("text2"))
            p.drawText(QRect(0, int(y) - 8, L - 6, 16), Qt.AlignRight | Qt.AlignVCenter, f"{mx * i / 4:g}")
        n = max(2, len(self.labels))
        step = max(1, math.ceil(n / max(1, int(w // 52))))
        for i, lab in enumerate(self.labels):
            if i % step == 0:
                x = L + w * i / (n - 1)
                p.setPen(theme.qc("text2"))
                p.drawText(QRect(int(x - 24), T + h + 6, 48, 16), Qt.AlignCenter, str(lab))
        lx = L
        for name, vals, ckey in self.series:
            pts = [QPointF(L + w * i / (n - 1), T + h - h * v / mx) for i, v in enumerate(vals)]
            pen = QPen(theme.qc(ckey), 2.4)
            p.setPen(pen)
            for a, b in zip(pts, pts[1:]):
                p.drawLine(a, b)
            p.setBrush(theme.qc("card"))
            for pt in pts:
                p.drawEllipse(pt, 3.4, 3.4)
            p.setPen(Qt.NoPen)
            p.setBrush(theme.qc(ckey))
            p.drawEllipse(QPointF(lx + 5, 10), 5, 5)
            p.setPen(theme.qc("text"))
            p.drawText(QRect(lx + 14, 2, 160, 16), Qt.AlignLeft | Qt.AlignVCenter, name)
            lx += 24 + p.fontMetrics().horizontalAdvance(name) + 14


class HBars(_Base):
    """Горизонтальные полосы: items = [(подпись, значение, ключ цвета)]; значение справа."""

    def __init__(self, items, label_w=64, row_h=28, show_total=None, parent=None):
        super().__init__(max(row_h * len(items), 28), parent)
        self.items, self.label_w, self.row_h, self.total = items, label_w, row_h, show_total

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        mx = max([v for _, v, _ in self.items] + [1])
        p.setFont(self.font_px(12))
        right = 56
        bar_w = self.width() - self.label_w - right
        for i, (lab, v, ckey) in enumerate(self.items):
            y = i * self.row_h
            p.setPen(theme.qc("text"))
            p.drawText(QRect(0, y, self.label_w - 8, self.row_h), Qt.AlignLeft | Qt.AlignVCenter, str(lab))
            track = QRectF(self.label_w, y + 8, bar_w, 10)
            path = QPainterPath()
            path.addRoundedRect(track, 5, 5)
            p.fillPath(path, theme.qc("neutral_bg"))
            if v:
                fill = QPainterPath()
                fill.addRoundedRect(QRectF(self.label_w, y + 8, max(10, bar_w * v / mx), 10), 5, 5)
                p.fillPath(fill, theme.qc(ckey))
            p.setPen(theme.qc("text2"))
            p.drawText(QRect(self.label_w + bar_w + 8, y, right - 8, self.row_h), Qt.AlignLeft | Qt.AlignVCenter, f"{v}")
