from viz import *  # noqa
from matplotlib.patches import Ellipse

FS2 = 8.8


def _measure(cv, s, fs, weight="normal"):
    r = cv.fig.canvas.get_renderer()
    t = cv.ax.text(0, 0, s, fontsize=fs, fontweight=weight)
    bb = t.get_window_extent(r)
    t.remove()
    return bb.width


def wrap(cv, text, max_w, fs=FS2, weight="normal"):
    out = []
    for para in text.split("\n"):
        words = para.split(" ")
        cur = ""
        for wd in words:
            trial = (cur + " " + wd).strip()
            if _measure(cv, trial, fs, weight) <= max_w or not cur:
                cur = trial
            else:
                out.append(cur)
                cur = wd
        out.append(cur)
    return out


def act(cv, cx, cy, text, w=150, fs=FS2, fill=ACT_FILL, edge=ACT_EDGE, weight="normal", minh=30):
    lines = wrap(cv, text, w - 16, fs, weight)
    h = max(minh, len(lines) * fs * 1.62 + 12)
    return cv.action(cx, cy, w, h, "\n".join(lines), fill=fill, edge=edge, fs=fs, weight=weight)


def dec(cv, cx, cy, text, w=130, fs=8.4):
    lines = wrap(cv, text, w * 0.56, fs)
    h = max(48, len(lines) * fs * 1.6 + 26)
    return cv.decision(cx, cy, w, h, "\n".join(lines), fs=fs)


def obj(cv, cx, cy, text, w=90, fs=8.2):
    lines = wrap(cv, text, w - 10, fs)
    h = max(26, len(lines) * fs * 1.55 + 10)
    return cv.box(cx, cy, w, h, "\n".join(lines), fs=fs, lw=0.9)


def dl(cv, a, b):
    cv.arrow([a, b], dashed=True, head=False, lw=0.9)


def lbl(cv, x, y, s, fs=8.2):
    cv.text(x, y, s, fs=fs, bg="white")


# ---------- UML use case primitives ----------
def usecase(cv, cx, cy, text, w=190, fs=8.6, fill="white", edge=INK, weight="normal"):
    lines = wrap(cv, text, w * 0.78, fs, weight)
    h = max(36, len(lines) * fs * 1.6 + 20)
    cv.ax.add_patch(Ellipse((cx, cy), w, h, fc=fill, ec=edge, lw=1.2, zorder=3))
    cv.text(cx, cy, "\n".join(lines), fs=fs, weight=weight)
    return Node(cx, cy, w, h)


def ell_pt(n, tx, ty):
    """Point on ellipse border of node n in direction of (tx,ty)."""
    import math
    dx, dy = tx - n.cx, ty - n.cy
    a, b = n.w / 2, n.h / 2
    d = math.hypot(dx / a, dy / b) or 1
    return (n.cx + dx / d, n.cy + dy / d)


def assoc(cv, p, q, lw=1.0):
    cv.ax.plot([p[0], q[0]], [p[1], q[1]], color=INK, lw=lw, zorder=1)


def open_arrow(cv, pts, label=None, lpos=None, dashed=True, lw=1.0, fs=8):
    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
    ls = "--" if dashed else "-"
    if len(pts) > 2:
        cv.ax.plot(xs[:-1], ys[:-1], color=INK, lw=lw, ls=ls, zorder=2)
    cv.ax.annotate("", xy=pts[-1], xytext=pts[-2],
                   arrowprops=dict(arrowstyle="->,head_length=0.6,head_width=0.28", color=INK,
                                   lw=lw, ls=ls, shrinkA=0, shrinkB=0), zorder=2)
    if label:
        if lpos is None:
            a, b = pts[-2], pts[-1]
            lpos = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        cv.text(lpos[0], lpos[1], label, fs=fs, bg="white", style="italic")


def gen_arrow(cv, pts, lw=1.1):
    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
    if len(pts) > 2:
        cv.ax.plot(xs[:-1], ys[:-1], color=INK, lw=lw, zorder=2)
    cv.ax.annotate("", xy=pts[-1], xytext=pts[-2],
                   arrowprops=dict(arrowstyle="-|>,head_length=0.9,head_width=0.45", fc="white", ec=INK,
                                   lw=lw, shrinkA=0, shrinkB=0), zorder=2)


def actor2(cv, cx, cy, text, scale=1.0, fs=9, label_dy=12):
    """stick figure; cy = head center. Returns dict with anchor points."""
    r = 9 * scale
    ax = cv.ax
    ax.add_patch(Circle((cx, cy), r, fc="white", ec=INK, lw=1.3, zorder=3))
    ax.plot([cx, cx], [cy + r, cy + r + 24 * scale], color=INK, lw=1.3, zorder=3)
    ax.plot([cx - 14 * scale, cx + 14 * scale], [cy + r + 8 * scale] * 2, color=INK, lw=1.3, zorder=3)
    ax.plot([cx, cx - 12 * scale], [cy + r + 24 * scale, cy + r + 44 * scale], color=INK, lw=1.3, zorder=3)
    ax.plot([cx, cx + 12 * scale], [cy + r + 24 * scale, cy + r + 44 * scale], color=INK, lw=1.3, zorder=3)
    legs = cy + r + 44 * scale
    nlines = text.count("\n") + 1
    cv.text(cx, legs + label_dy + (nlines - 1) * 6, text, fs=fs)
    return dict(head_top=(cx, cy - r), body=(cx, cy + r + 10 * scale), legs=legs,
                label_bottom=legs + label_dy + nlines * 12 + 2, left=(cx - 14 * scale, cy + r + 8 * scale),
                right=(cx + 14 * scale, cy + r + 8 * scale), cx=cx, cy=cy)
