import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Polygon, Circle, Rectangle, Ellipse

plt.rcParams["font.family"] = "Liberation Sans"

INK = "#1f2937"
ACT_FILL, ACT_EDGE = "#E8F0FB", "#3B5B8C"
DEC_FILL, DEC_EDGE = "#FFF4CC", "#A07A00"
BAD_FILL, BAD_EDGE = "#FBE0DE", "#B04A44"
DOC_FILL = "#FFFFFF"
LANE_HEAD = "#E5E7EB"
FS = 8.5


class Node:
    def __init__(self, cx, cy, w, h):
        self.cx, self.cy, self.w, self.h = cx, cy, w, h

    @property
    def top(self): return (self.cx, self.cy - self.h / 2)
    @property
    def bottom(self): return (self.cx, self.cy + self.h / 2)
    @property
    def left(self): return (self.cx - self.w / 2, self.cy)
    @property
    def right(self): return (self.cx + self.w / 2, self.cy)


class Canvas:
    def __init__(self, W, H):
        self.W, self.H = W, H
        self.fig = plt.figure(figsize=(W / 100, H / 100), dpi=100)
        self.ax = self.fig.add_axes([0, 0, 1, 1])
        self.ax.set_xlim(0, W)
        self.ax.set_ylim(H, 0)
        self.ax.axis("off")

    def text(self, x, y, s, fs=FS, weight="normal", ha="center", va="center",
             color=INK, bg=None, style="normal", ls=1.15):
        kw = {}
        if bg:
            kw["bbox"] = dict(facecolor=bg, edgecolor="none", pad=1.2)
        return self.ax.text(x, y, s, fontsize=fs, fontweight=weight, ha=ha, va=va,
                            color=color, style=style, linespacing=ls, zorder=8, **kw)

    def title(self, s, x0, x1, y0=10, y1=36):
        self.ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, fc="white", ec=INK, lw=1.2))
        self.text((x0 + x1) / 2, (y0 + y1) / 2, s, fs=10.5, weight="bold")

    def lanes(self, specs, y_top, y_bottom, head_h=28):
        for x0, x1, t in specs:
            self.ax.add_patch(Rectangle((x0, y_top), x1 - x0, head_h, fc=LANE_HEAD, ec=INK, lw=1))
            self.text((x0 + x1) / 2, y_top + head_h / 2, t, fs=9, weight="bold")
            self.ax.add_patch(Rectangle((x0, y_top + head_h), x1 - x0, y_bottom - y_top - head_h,
                                        fc="none", ec=INK, lw=1, zorder=0))

    def action(self, cx, cy, w, h, s, fill=ACT_FILL, edge=ACT_EDGE, fs=FS, weight="normal"):
        n = Node(cx, cy, w, h)
        r = min(h / 2, 16)
        self.ax.add_patch(FancyBboxPatch((cx - w / 2 + r, cy - h / 2 + r), w - 2 * r, h - 2 * r,
                                         boxstyle=f"round,pad={r},rounding_size={r}",
                                         fc=fill, ec=edge, lw=1.2, zorder=3))
        self.text(cx, cy, s, fs=fs, weight=weight)
        return n

    def box(self, cx, cy, w, h, s, fill=DOC_FILL, edge=INK, fs=FS, weight="normal",
            lw=1.1, dashed=False, round_=False):
        n = Node(cx, cy, w, h)
        if round_:
            self.ax.add_patch(FancyBboxPatch((cx - w / 2 + 6, cy - h / 2 + 6), w - 12, h - 12,
                                             boxstyle="round,pad=6,rounding_size=6",
                                             fc=fill, ec=edge, lw=lw, zorder=3,
                                             ls="--" if dashed else "-"))
        else:
            self.ax.add_patch(Rectangle((cx - w / 2, cy - h / 2), w, h, fc=fill, ec=edge, lw=lw,
                                        zorder=3, ls="--" if dashed else "-"))
        self.text(cx, cy, s, fs=fs, weight=weight)
        return n

    def doc(self, cx, cy, w, h, s, fs=8):
        return self.box(cx, cy, w, h, s, fs=fs, lw=0.9)

    def decision(self, cx, cy, w, h, s, fs=8):
        n = Node(cx, cy, w, h)
        self.ax.add_patch(Polygon([(cx, cy - h / 2), (cx + w / 2, cy), (cx, cy + h / 2), (cx - w / 2, cy)],
                                  fc=DEC_FILL, ec=DEC_EDGE, lw=1.2, zorder=3))
        self.text(cx, cy, s, fs=fs)
        return n

    def initial(self, cx, cy, r=9):
        self.ax.add_patch(Circle((cx, cy), r, fc=INK, ec=INK, zorder=3))
        return Node(cx, cy, 2 * r, 2 * r)

    def final(self, cx, cy, r=11):
        self.ax.add_patch(Circle((cx, cy), r, fc="white", ec=INK, lw=1.4, zorder=3))
        self.ax.add_patch(Circle((cx, cy), r - 4.5, fc=INK, ec=INK, zorder=4))
        return Node(cx, cy, 2 * r, 2 * r)

    def bar(self, cx, cy, w, t=5):
        self.ax.add_patch(Rectangle((cx - w / 2, cy - t / 2), w, t, fc=INK, ec=INK, zorder=3))
        return Node(cx, cy, w, t)

    def arrow(self, pts, label=None, lpos=None, dashed=False, head=True, lw=1.1, fs=8,
              color=INK, lseg=0):
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        ls = "--" if dashed else "-"
        if head and len(pts) >= 2:
            if len(pts) > 2:
                self.ax.plot(xs[:-1], ys[:-1], color=color, lw=lw, ls=ls, zorder=2,
                             solid_capstyle="butt")
            self.ax.annotate("", xy=pts[-1], xytext=pts[-2],
                             arrowprops=dict(arrowstyle="-|>,head_length=0.55,head_width=0.22",
                                             color=color, lw=lw, ls=ls, shrinkA=0, shrinkB=0),
                             zorder=2)
        else:
            self.ax.plot(xs, ys, color=color, lw=lw, ls=ls, zorder=2)
        if label:
            if lpos is None:
                a, b = pts[lseg], pts[lseg + 1]
                lpos = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            self.text(lpos[0], lpos[1], label, fs=fs, bg="white")

    def save(self, path):
        self.fig.savefig(path, dpi=220, facecolor="white")
        plt.close(self.fig)
