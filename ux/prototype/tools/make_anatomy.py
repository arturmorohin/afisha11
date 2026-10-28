# -*- coding: utf-8 -*-
"""
Схема «Анатомия окна»: нумерованные области поверх настоящего снимка экрана каталога (ux/screens/011_F06_events__tablica.png)
и лист иконок прототипа (ux/components/icons.png).

    QT_QPA_PLATFORM=offscreen python tools/make_anatomy.py

Номера на схеме соответствуют таблице 4.1 документа UX.
"""
import glob
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
UX = os.path.dirname(os.path.dirname(HERE))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
NAVY = (23, 37, 84, 255)
ORANGE = (249, 115, 22, 255)

# (номер, прямоугольник области x0,y0,x1,y1, центр кружка x,y) — координаты снимка 1280×860
AREAS = [
    (1, (2, 2, 230, 858), (116, 600)),
    (2, (8, 74, 222, 94), (206, 84)),
    (3, (8, 127, 222, 155), (210, 141)),
    (4, (8, 790, 222, 850), (208, 820)),
    (5, (248, 12, 312, 44), (280, 52)),
    (6, (985, 12, 1045, 44), (1015, 52)),
    (7, (1048, 12, 1078, 44), (1063, 52)),
    (8, (1095, 12, 1130, 44), (1112, 52)),
    (9, (1155, 10, 1250, 46), (1203, 52)),
    (10, (258, 66, 1262, 92), (800, 79)),
    (11, (240, 100, 1262, 826), (700, 112)),
    (12, (240, 832, 1262, 858), (700, 845)),
]


def anatomy():
    src = glob.glob(os.path.join(UX, "screens", "011_F06_events__*.png"))[0]
    im = Image.open(src).convert("RGBA")
    ov = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    font = ImageFont.truetype(FONT_BOLD, 15)
    for n, (x0, y0, x1, y1), (cx, cy) in AREAS:
        d.rectangle((x0, y0, x1, y1), outline=ORANGE, width=2)
    for n, _, (cx, cy) in AREAS:
        r = 12
        d.ellipse((cx - r - 2, cy - r - 2, cx + r + 2, cy + r + 2), fill=(255, 255, 255, 255))
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=NAVY)
        t = str(n)
        w = d.textlength(t, font=font)
        d.text((cx - w / 2, cy - 9), t, font=font, fill=(255, 255, 255, 255))
    out = Image.alpha_composite(im, ov).convert("RGB")
    path = os.path.join(UX, "components", "anatomy_shell.png")
    out.save(path)
    print("записано", path, out.size)


def icon_sheet():
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    names = sorted({os.path.basename(p).rsplit("_", 1)[0] for p in glob.glob(os.path.join(HERE, "..", "resources", "icons", "*_dark.svg"))})
    cols, cell_w, cell_h, pad = 10, 118, 92, 14
    rows = (len(names) + cols - 1) // cols
    W, H = cols * cell_w + 2 * pad, rows * cell_h + 2 * pad
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 12)
    for i, name in enumerate(names):
        x = pad + (i % cols) * cell_w
        y = pad + (i // cols) * cell_h
        svg = os.path.join(HERE, "..", "resources", "icons", f"{name}_dark.svg")
        q = QImage(96, 96, QImage.Format_ARGB32)
        q.fill(0)
        p = QPainter(q)
        QSvgRenderer(svg).render(p)
        p.end()
        buf = q.constBits().tobytes()
        ic = Image.frombuffer("RGBA", (96, 96), buf, "raw", "BGRA", 0, 1).resize((36, 36), Image.LANCZOS)
        img.paste(ic, (x + (cell_w - 36) // 2, y + 8), ic)
        w = d.textlength(name, font=small)
        d.text((x + (cell_w - w) / 2, y + 54), name, font=small, fill=(55, 65, 81))
    path = os.path.join(UX, "components", "icons.png")
    img.save(path)
    print("записано", path, img.size, len(names), "иконок")
    return names


if __name__ == "__main__":
    anatomy()
    icon_sheet()
