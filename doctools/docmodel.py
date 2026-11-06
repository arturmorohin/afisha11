# -*- coding: utf-8 -*-
"""
Модель документа: Python собирает список «блоков» (JSON), render_docx.js превращает его в .docx.

Зачем так: содержание (тексты, таблицы, рисунки) удобно собирать из данных на Python, а вёрстку Word — одним
общим рендерером для всех документов проекта (UX, ТЗ). Нумерация рисунков и таблиц считается здесь, поэтому
ссылки в тексте («рисунок 12») всегда совпадают с подписями.

Мини-разметка в тексте: **полужирный**, `моноширинный`. Остальные символы выводятся как есть.
"""
import hashlib
import json
import math
import os

from PIL import Image

# --- поля страницы A4, как в отчёте по UML: слева 2,0 см; справа, сверху и снизу по 1,5 см
PORTRAIT_W_CM = 21.0 - 2.0 - 1.5          # 17,5 см полезной ширины
LANDSCAPE_W_CM = 29.7 - 2.0 - 1.5         # 26,2 см
PORTRAIT_H_CM = 29.7 - 1.5 - 1.5 - 1.2    # запас на колонтитулы и подпись
LANDSCAPE_H_CM = 21.0 - 1.5 - 1.5 - 1.2


class Doc:
    def __init__(self, cache_dir, dpi=170, quantize=True):
        self.blocks = []
        self.fig = 0
        self.tab = 0
        self.orient = "portrait"
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self.dpi = dpi
        self.quantize = quantize
        self.headings = []         # (уровень, текст) — для проверок

    # ------------------------------------------------------------------ вспомогательное
    @property
    def text_w(self):
        return PORTRAIT_W_CM if self.orient == "portrait" else LANDSCAPE_W_CM

    @property
    def text_h(self):
        return PORTRAIT_H_CM if self.orient == "portrait" else LANDSCAPE_H_CM

    def add(self, **b):
        self.blocks.append(b)
        return b

    def _img(self, path, w_cm, h_cm=None, max_h=None):
        """Подготовить рисунок: вписать в w_cm × max_h, уменьшить растр до нужной плотности, вернуть (путь, w, h)."""
        with Image.open(path) as im:
            pw, ph = im.size
            k = pw / ph
            w = w_cm
            h = w / k
            if max_h and h > max_h:
                h = max_h
                w = h * k
            target_px = int(math.ceil(w / 2.54 * self.dpi))
            with open(path, "rb") as fh:                      # ключ кеша зависит от содержимого файла: заменённый снимок не подменяется старой копией
                digest = hashlib.md5(fh.read()).hexdigest()[:10]
            key = os.path.join(self.cache_dir, f"{os.path.splitext(os.path.basename(path))[0]}__{target_px}__{digest}.png")
            if not os.path.exists(key):
                im2 = im.convert("RGB")
                if target_px < pw:
                    im2 = im2.resize((target_px, int(round(target_px / k))), Image.LANCZOS)
                if self.quantize:
                    im2 = im2.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
                im2.save(key, optimize=True)
        return key, round(w, 2), round(h, 2)

    # ------------------------------------------------------------------ текст
    def h1(self, text, pagebreak=True, toc=True):
        self.headings.append((1, text))
        return self.add(t="h", level=1, text=text, pagebreak=pagebreak, toc=toc)

    def h2(self, text, toc=True, pagebreak=False):
        self.headings.append((2, text))
        return self.add(t="h", level=2, text=text, toc=toc, pagebreak=pagebreak)

    def h3(self, text, toc=True):
        self.headings.append((3, text))
        return self.add(t="h", level=3, text=text, toc=toc)

    def h4(self, text):
        return self.add(t="h", level=4, text=text, toc=False)

    def p(self, text, **fmt):
        """Абзац. fmt: align (left|center|right|justify), size (пт), bold, italic, color, before, after, indent (см), keep (держать со следующим)."""
        return self.add(t="p", text=text, **fmt)

    def lines(self, lines, **fmt):
        for ln in lines:
            self.p(ln, **fmt)

    def bullets(self, items, size=None):
        """items: строки или (строка, [вложенные строки])."""
        return self.add(t="bullets", items=[list(i) if isinstance(i, tuple) else i for i in items], size=size)

    def numbered(self, items, size=None):
        return self.add(t="numbered", items=list(items), size=size)

    def code(self, lines, size=9, compact=False):
        """Блок кода. compact=True — после блока остаётся узкий зазор (для серий коротких примеров)."""
        return self.add(t="code", lines=list(lines), size=size, compact=bool(compact))

    def callout(self, text, kind="info", title=None):
        """Выноска: info (синяя), warn (жёлтая), ok (зелёная), bad (красная)."""
        return self.add(t="callout", kind=kind, title=title, text=text)

    def spacer(self, pt=6):
        return self.add(t="spacer", pt=pt)

    def pagebreak(self):
        return self.add(t="pagebreak")

    def section(self, orientation):
        """Новый раздел Word с книжной или альбомной ориентацией (начинается с новой страницы)."""
        self.orient = orientation
        return self.add(t="section", orientation=orientation)

    def toc(self, title="Содержание"):
        return self.add(t="toc", title=title)

    # ------------------------------------------------------------------ таблицы
    def table(self, header, rows, widths, caption=None, size=10, align=None, zebra=False, header_fill="E5E7EB", repeat=True,
              first_bold=False, keep_rows=True, together=False, compact=False):
        """header: список заголовков (или None); rows: список строк; ячейка — строка, dict(text=, bold=, fill=, color=, align=, span=, bullets=[...], img=...).
        widths — относительные ширины колонок. align — список l/c/r по колонкам. together=True — короткая таблица не разрывается между страницами."""
        n = None
        if caption:
            self.tab += 1
            n = self.tab
        self.add(t="table", header=header, rows=rows, widths=widths, caption=caption, num=n, size=size, align=align, zebra=zebra,
                 header_fill=header_fill, repeat=repeat, first_bold=first_bold, keep_rows=keep_rows, together=together, compact=bool(compact), orient=self.orient)
        return n

    def kv(self, rows, widths=(1, 3), size=10, caption=None):
        """Таблица «свойство — значение» без строки заголовка."""
        n = None
        if caption:
            self.tab += 1
            n = self.tab
        self.add(t="kv", rows=rows, widths=list(widths), size=size, caption=caption, num=n)
        return n

    # ------------------------------------------------------------------ рисунки
    def figure(self, path, caption, w_cm=None, max_h=None, numbered=True):
        w_cm = min(w_cm or self.text_w, self.text_w)
        max_h = max_h or (self.text_h - 1.6)
        key, w, h = self._img(path, w_cm, max_h=max_h)
        n = None
        if numbered:
            self.fig += 1
            n = self.fig
        self.add(t="figure", path=key, w=w, h=h, caption=caption, num=n)
        return n

    def gallery(self, items, cols=2, w_cm=None, max_h=9.0, size=9):
        """Сетка рисунков: items = [(путь, подпись)]. Подписи нумеруются сквозной нумерацией рисунков."""
        w_cm = w_cm or (self.text_w / cols - 0.5)
        cells = []
        nums = []
        for path, cap in items:
            key, w, h = self._img(path, w_cm, max_h=max_h)
            self.fig += 1
            nums.append(self.fig)
            cells.append(dict(path=key, w=w, h=h, caption=cap, num=self.fig))
        self.add(t="gallery", cols=cols, cells=cells, size=size, width_cm=self.text_w)
        return nums

    # ------------------------------------------------------------------ вывод
    def save(self, path, meta=None):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(dict(meta=meta or {}, blocks=self.blocks), f, ensure_ascii=False)
        return path
