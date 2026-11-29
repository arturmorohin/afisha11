from viz2 import *
import os
os.makedirs("img", exist_ok=True)

# ====================== Рис. 1. Физическая диаграмма ======================
cv = Canvas(1100, 700)
cv.title("Физическая диаграмма приложения «Афиша 11»", 10, 1090)
app = cv.box(550, 350, 320, 96, "", fill="#DCE8FA", edge=ACT_EDGE, lw=1.6)
cv.text(550, 336, "Настольное приложение «Афиша 11»", fs=11.5, weight="bold")
cv.text(550, 364, "клиент (PySide6) + серверная часть (FastAPI)", fs=8.8, color="#374151")

top = [
    (140, "Пользователь\n(оператор)", "просматривает мероприятия,\nоформляет заказы,\nоставляет отзывы"),
    (390, "Организатор", "создает и редактирует\nмероприятия, импортирует\nи экспортирует данные"),
    (710, "Модератор", "проверяет\nпользовательские\nотзывы"),
    (960, "Администратор", "управляет пользователями,\nнастраивает API,\nсмотрит журнал аудита"),
]
starts = [440, 500, 600, 660]
for (x, name, lab), sx in zip(top, starts):
    a = actor2(cv, x, 95, name, scale=1.1, fs=9.5, label_dy=16)
    p = (x, a["label_bottom"] + 4)
    q = (sx, app.top[1])
    cv.ax.plot([p[0], q[0]], [p[1], q[1]], color=INK, lw=1.2, zorder=1)
    cv.text((p[0] + q[0]) / 2, (p[1] + q[1]) / 2 + 2, lab, fs=8.6, bg="white")

bottom = [
    (170, "Внешний API-сервис\n(KudaGo)", "возвращает справочные данные\n(категории, мероприятия)",
     "отправляет HTTP-запросы"),
    (550, "Файловая система", "читает файлы импорта,\nсохраняет файлы экспорта\n(CSV, Excel, JSON)", None),
    (930, "СУБД\n(PostgreSQL)", "читает и пишет данные,\nхранит кеш ответов API\nи журнал аудита", None),
]
bstarts = [470, 550, 630]
for (x, name, lab, _), sx in zip(bottom, bstarts):
    a = actor2(cv, x, 560, name, scale=1.1, fs=9.5, label_dy=16)
    p = a["head_top"]
    q = (sx, app.bottom[1])
    cv.ax.plot([p[0], q[0]], [p[1], q[1]], color=INK, lw=1.2, zorder=1)
    cv.text((p[0] + q[0]) / 2, (p[1] + q[1]) / 2, lab, fs=8.6, bg="white")
cv.save("img/n01_physical.png")

# ====================== Рис. 2. Диаграмма прецедентов ======================
W, H = 1250, 830
cv = Canvas(W, H)
cv.title("Диаграмма прецедентов приложения «Афиша 11»", 10, W - 10)
# граница системы
cv.ax.add_patch(Rectangle((200, 52), 800, 760, fc="#FAFAFA", ec=INK, lw=1.4, zorder=0))
cv.text(600, 68, "Система «Афиша 11»", fs=10.5, weight="bold")

LX, MX, RX = 320, 600, 880
U = {}
def uc(key, x, y, text, w=190, **kw):
    U[key] = usecase(cv, x, y, text, w=w, **kw)
    return U[key]

# левая колонка
uc("reg", LX, 112, "Регистрация")
uc("auth", LX, 168, "Аутентификация")
uc("list", LX, 262, "Просмотр списка мероприятий")
uc("find", LX, 318, "Поиск и фильтрация")
uc("order", LX, 374, "Оформление заказа билетов")
uc("review", LX, 430, "Оставление отзыва")
uc("create", LX, 524, "Создание мероприятия")
uc("edit", LX, 580, "Редактирование мероприятия")
uc("delete", LX, 636, "Удаление мероприятия (мягкое)")
uc("imp", LX, 702, "Импорт данных")
uc("exp", LX, 772, "Экспорт данных")
# средняя колонка
uc("valid", MX, 640, "Валидация данных", w=170)
uc("rights", MX, 702, "Проверка прав", w=170)
uc("cols", MX, 772, "Выбор колонок", w=170)
# правая колонка
uc("moder", RX, 112, "Модерация отзывов")
uc("adm", RX, 262, "Администрирование", weight="bold")
uc("users", RX, 338, "Управление пользователями")
uc("audit", RX, 394, "Просмотр журнала аудита")
uc("api", RX, 450, "Настройка API")
uc("cache", RX, 506, "Управление кешем")
uc("sync", RX, 702, "Синхронизация с внешним API")

# ---- актёры слева (цепочка обобщения)
g = actor2(cv, 80, 100, "Гость", scale=1.0)
p = actor2(cv, 80, 300, "Пользователь", scale=1.0)
o = actor2(cv, 80, 615, "Организатор", scale=1.0)
gen_arrow(cv, [(80, p["head_top"][1]), (80, g["label_bottom"] + 4)])
gen_arrow(cv, [(80, o["head_top"][1]), (80, p["label_bottom"] + 4)])

def link_actor(a, key, side):
    n = U[key]
    start = a["right"] if side == "L" else a["left"]
    end = ell_pt(n, start[0], start[1])
    assoc(cv, start, end)

for k in ("reg", "auth"):
    link_actor(g, k, "L")
for k in ("list", "find", "order", "review"):
    link_actor(p, k, "L")
for k in ("create", "edit", "delete", "imp", "exp"):
    link_actor(o, k, "L")

# ---- актёры справа
m = actor2(cv, 1130, 100, "Модератор", scale=1.0)
ad = actor2(cv, 1130, 380, "Администратор", scale=1.0)
ext = actor2(cv, 1130, 640, "Внешняя система\n(KudaGo API)", scale=1.0)
gen_arrow(cv, [(1130, ad["head_top"][1]), (1130, m["label_bottom"] + 4)])
link_actor(m, "moder", "R")
link_actor(ad, "adm", "R")
link_actor(ad, "sync", "R")
link_actor(ext, "sync", "R")

# ---- связи между прецедентами
# extend: Поиск и фильтрация -> Просмотр списка
a = U["find"]; b = U["list"]
open_arrow(cv, [(a.cx, a.cy - a.h / 2), (b.cx, b.cy + b.h / 2)], "«extend»", lpos=(a.cx + 52, (a.cy + b.cy) / 2 + 2))
# extend: Выбор колонок -> Экспорт
a = U["cols"]; b = U["exp"]
open_arrow(cv, [(a.cx - a.w / 2, a.cy), (b.cx + b.w / 2, b.cy)], "«extend»", lpos=((a.cx - a.w / 2 + b.cx + b.w / 2) / 2, a.cy - 9))
# include: Импорт -> Проверка прав / Валидация
a = U["imp"]; b = U["rights"]
open_arrow(cv, [(a.cx + a.w / 2, a.cy), (b.cx - b.w / 2, b.cy)], "«include»", lpos=((a.cx + a.w / 2 + b.cx - b.w / 2) / 2, a.cy - 9))
b = U["valid"]
pa = ell_pt(a, b.cx, b.cy); pb = ell_pt(b, a.cx, a.cy)
open_arrow(cv, [pa, pb], "«include»", lpos=((pa[0] + pb[0]) / 2 - 4, (pa[1] + pb[1]) / 2 - 8))
# include: Синхронизация -> Проверка прав
a = U["sync"]; b = U["rights"]
open_arrow(cv, [(a.cx - a.w / 2, a.cy), (b.cx + b.w / 2, b.cy)], "«include»", lpos=((a.cx - a.w / 2 + b.cx + b.w / 2) / 2, a.cy - 9))
# generalization: управление пользователями и др. -> Администрирование
parent = U["adm"]
trunk = 745
kids = ["users", "audit", "api", "cache"]
cv.ax.plot([trunk, trunk], [U["users"].cy, parent.cy], color=INK, lw=1.1, zorder=2)
for k in kids:
    n = U[k]
    cv.ax.plot([trunk, n.cx - n.w / 2], [n.cy, n.cy], color=INK, lw=1.1, zorder=2)
cv.ax.plot([trunk, trunk], [kids and U[kids[-1]].cy, U["users"].cy], color=INK, lw=1.1, zorder=2)
gen_arrow(cv, [(trunk, parent.cy), (parent.cx - parent.w / 2, parent.cy)])

# примечание
cv.text(600, 800, "", fs=8)
cv.save("img/n02_usecase.png")
print("ok")
