# -*- coding: utf-8 -*-
"""
Моковые данные и «серверная» логика прототипа. Всё хранится в памяти и изменяется:
покупка уменьшает остаток, возврат — увеличивает, модерация пересчитывает рейтинг и т.д.

Структура сущностей близка к БД (PostgreSQL, схема afisha), но имена полей совпадают не везде:
starts_at ↔ event.start_at, reserve_until ↔ order_header.expires_at, code ↔ ticket.ticket_code и т. д.
Полное соответствие — в техническом задании (приложение «Сопоставление экранов, данных и API»).
Когда я подключу FastAPI, методы класса MockDB заменю вызовами HTTP-клиента с теми же сигнатурами,
а экраны останутся без изменений.

Методы, которые могут «не получиться» по бизнес-правилам, бросают MockError с понятным текстом.
"""
import random
from datetime import date, datetime, time, timedelta

TODAY = date.today()
NOW = datetime.combine(TODAY, time(10, 30))       # «сейчас» в прототипе — сегодня 10:30
LAST_SYNC = NOW.replace(hour=10, minute=24)
LAST_RECO = NOW.replace(hour=10, minute=20)


class MockError(Exception):
    """Бизнес-ошибка (аналог HTTP 4xx с сообщением)."""


def at(days, hh=19, mm=0):
    """Дата-время относительно «сегодня»."""
    return datetime.combine(TODAY + timedelta(days=days), time(hh, mm))


CITIES = [(1, "Москва"), (2, "Санкт-Петербург"), (3, "Казань"), (4, "Екатеринбург"), (5, "Нижний Новгород")]

CATEGORIES = [(1, "Концерты"), (2, "Театр"), (3, "Выставки"), (4, "Стендап"), (5, "Лекции и образование"),
              (6, "Спорт"), (7, "Кино"), (8, "Фестивали")]

# id, название, id категории
INTERESTS = [(1, "Рок", 1), (2, "Джаз", 1), (3, "Классика", 1), (4, "Электронная музыка", 1),
             (5, "Драма", 2), (6, "Мюзикл", 2), (7, "Балет", 2), (8, "Современное искусство", 3),
             (9, "Стендап", 4), (10, "IT и данные", 5), (11, "История", 5), (12, "Наука", 5),
             (13, "Футбол", 6), (14, "Хоккей", 6), (15, "Авторское кино", 7), (16, "Open-air", 8)]

# id, название, город, адрес, вместимость, широта, долгота
VENUES = [
    (1, "Крокус Сити Холл", 1, "МКАД, 66-й км, Красногорск", 6200, 55.8270, 37.3870),
    (2, "ВТБ Арена", 1, "Ленинградский проспект, 36", 12000, 55.7915, 37.5596),
    (3, "Театр на Таганке", 1, "ул. Земляной Вал, 76/21", 700, 55.7414, 37.6525),
    (4, "БКЗ «Октябрьский»", 2, "Лиговский проспект, 6", 3800, 59.9314, 30.3622),
    (5, "Ледовый дворец", 2, "проспект Пятилеток, 1", 12300, 59.9033, 30.4838),
    (6, "Московская консерватория", 1, "ул. Большая Никитская, 13/6", 1500, 55.7573, 37.6049),
    (7, "Лекторий «Знание»", 1, "ул. Новая Басманная, 18", 200, 55.7708, 37.6624),
    (8, "Татнефть Арена", 3, "проспект Ямашева, 115", 8942, 55.8302, 49.1105),
    (9, "Екатеринбург Арена", 4, "ул. Репина, 5", 35000, 56.8318, 60.5745),
    (10, "Нижегородский театр драмы", 5, "ул. Большая Покровская, 13", 650, 56.3178, 43.9985),
    (11, "Галерея «Современник»", 1, "Крымский Вал, 9", 400, 55.7312, 37.5985),
    (12, "Клуб «Икра»", 1, "ул. Большая Дмитровка, 18", 450, 55.7650, 37.6139),
    (13, "Парк «Лужники»", 1, "Лужнецкая набережная, 24", 80000, 55.7158, 37.5535),
    (14, "Кинотеатр «Иллюзион»", 1, "Котельническая набережная, 1/15", 300, 55.7466, 37.6444),
]

ORGANIZERS = [(1, "Elena Productions"), (2, "Московская филармония"), (3, "KudaGo (внешний источник)")]

STATUS_ORDER = ["new", "paid", "completed", "cancelled", "refunded"]

SETTINGS_DEFAULT = dict(reserve_minutes=15, refund_hours=24, reco_ttl_min=60, max_attempts=5,
                        lockout_min=15, audit_keep_days=365, notify_new_event=True, notify_orders=True,
                        notify_reviews=True, notify_system=False, cache_ttl_min=60, page_size=12)


_DEFAULT_CATALOGS = (list(CITIES), list(CATEGORIES), list(INTERESTS))      # справочники можно менять в экране «Справочники»


class MockDB:
    def __init__(self):
        self.rnd = random.Random(42)
        self._seed()

    # ================================================================ справочники
    def city(self, cid):
        return next((x[1] for x in CITIES if x[0] == cid), "—")

    def category(self, cid):
        return next((x[1] for x in CATEGORIES if x[0] == cid), "—")

    def interest(self, iid):
        return next((x[1] for x in INTERESTS if x[0] == iid), "—")

    def venue(self, vid):
        return self.venues.get(vid)

    def organizer(self, oid):
        return next((x[1] for x in ORGANIZERS if x[0] == oid), "—")

    def user(self, uid):
        return next((u for u in self.users if u["id"] == uid), None)

    def user_by_login(self, login):
        return next((u for u in self.users if u["login"].lower() == login.lower() and u["status"] != "deleted"), None)

    def check_password(self, login, password):
        return self.passwords.get(login) == password

    def register_user(self, login, email, full_name, city_id, password):
        if self.user_by_login(login):
            raise MockError("Этот логин уже занят")
        if any(u["email"].lower() == email.lower() for u in self.users):
            raise MockError("Пользователь с таким e-mail уже зарегистрирован")
        u = dict(id=max(x["id"] for x in self.users) + 1, login=login, email=email, full_name=full_name, role="user",
                 status="active", city_id=city_id, created_at=datetime.now().replace(microsecond=0), last_login=None,
                 twofa=False, must_change_password=False, interests={}, organizer_id=None,
                 notify={"new_event": True, "order": True, "review": True, "system": False})
        self.users.append(u)
        self.passwords[login] = password
        self.audit_add(login, "INSERT", "user", u["id"], "—", f"login='{login}'")
        return u

    def user_name(self, uid):
        u = self.user(uid)
        if not u:
            return "—"
        parts = u["full_name"].split()
        return f"{parts[0]} {parts[1][0]}." if len(parts) > 1 else parts[0]

    # ================================================================ посев данных
    def _seed(self):
        s = self
        s.settings = dict(SETTINGS_DEFAULT)
        s.venues = {v[0]: dict(id=v[0], name=v[1], city_id=v[2], address=v[3], capacity=v[4], lat=v[5], lon=v[6])
                    for v in VENUES}
        s._seed_users()
        s._seed_events()
        s._seed_orders()
        s._seed_social()
        s._seed_admin()

    def _seed_users(self):
        def u(i, login, email, name, role, city, created, last, **kw):
            d = dict(id=i, login=login, email=email, full_name=name, role=role, status="active", city_id=city,
                     created_at=at(-created, 12), last_login=at(-last, 9, 30), twofa=(role == "admin"),
                     must_change_password=False, interests={}, organizer_id=None,
                     notify={"new_event": True, "order": True, "review": True, "system": False})
            d.update(kw)
            return d
        self.users = [
            u(1, "artur", "artur@example.com", "Артур Каримов", "user", 1, 200, 0, interests={2: 5, 1: 3, 9: 2, 10: 4}),
            u(2, "sofia", "sofia@example.com", "София Левина", "user", 2, 150, 1, interests={7: 5, 3: 4, 15: 3}),
            u(3, "elena", "elena@example.com", "Елена Орлова", "organizer", 1, 300, 0, organizer_id=1,
              interests={2: 3, 6: 3}),
            u(4, "maxim", "maxim@example.com", "Максим Игнатьев", "moderator", 1, 280, 2),
            u(5, "admin", "admin@example.com", "Администратор Системы", "admin", 1, 365, 0),
            u(6, "ivan", "ivan@example.com", "Иван Петров", "user", 3, 90, 5, interests={13: 5, 14: 4}),
            u(7, "olga", "olga@example.com", "Ольга Смирнова", "user", 1, 60, 12, interests={5: 4, 6: 3}),
            u(8, "dmitry", "dmitry@example.com", "Дмитрий Волков", "user", 4, 45, 30, status="blocked",
              interests={4: 5}),
            u(9, "anna", "anna@example.com", "Анна Белова", "user", 5, 20, 3, interests={8: 5, 15: 4}),
            u(10, "pavel", "pavel@example.com", "Павел Зайцев", "organizer", 2, 120, 8, organizer_id=2),
            u(11, "marina", "marina@example.com", "Марина Козлова", "user", 1, 10, 1, must_change_password=True),
            u(12, "test_user", "test@example.com", "Тестовый Пользователь", "user", 1, 5, 4),
        ]
        # демо-пароли: «Логин#2026» (в БД хранятся только Argon2id-хэши)
        self.passwords = {x["login"]: x["login"].capitalize() + "#2026" for x in self.users}
        self.sessions = []
        for usr in self.users[:6]:
            self.add_session(usr, device="Windows · Прототип", ip="192.168.1.%d" % (10 + usr["id"]), age_h=2)
        self.add_session(self.users[0], device="Ubuntu · Прототип", ip="10.0.0.5", age_h=50)
        self.add_session(self.users[0], device="Android · Афиша 11", ip="85.140.2.31", age_h=120)

    def add_session(self, user, device="Прототип · это устройство", ip="127.0.0.1", age_h=0):
        sid = max([x["id"] for x in getattr(self, "sessions", [])] + [0]) + 1
        self.sessions.append(dict(id=sid, user_id=user["id"], device=device, ip=ip,
                                  started=NOW - timedelta(hours=age_h), revoked_at=None, current=(age_h == 0 and device.startswith("Прототип"))))

    def _seed_events(self):
        lorem = ("Подробное описание мероприятия: программа, участники, длительность около двух часов с антрактом. "
                 "Открытие дверей за час до начала. Возможны изменения в составе исполнителей.")
        # (title, cat, venue, interests, day, hh, dur_h, age, status, source, rating, n, org, [(тип, цена, всего, продано)], описание)
        E = [
            ("Би-2: Большой концерт", 1, 1, [1], 5, 19, 3, 16, "published", "local", 4.6, 212, 1,
             [("Стандарт", 3500, 1500, 1210), ("VIP", 9000, 200, 140), ("Танцпол", 5200, 800, 800)],
             "Юбилейный тур легендарной группы: хиты разных лет, живые струнные и световое шоу."),
            ("Джазовый вечер на Таганке", 1, 3, [2], 0, 20, 2, 12, "published", "local", 4.8, 96, 1,
             [("Партер", 3000, 200, 150), ("Балкон", 1800, 150, 100)],
             "Квартет Алексея Козлова играет стандарты и авторские композиции. Камерная атмосфера."),
            ("Щелкунчик. Балет в двух действиях", 2, 4, [7], 9, 18, 2, 6, "published", "local", 4.9, 310, 2,
             [("Партер", 5500, 600, 380), ("Амфитеатр", 3200, 900, 500), ("Балкон", 1800, 700, 200)],
             "Классическая постановка на музыку Чайковского. Новый состав солистов."),
            ("Мюзикл «Чикаго»", 2, 3, [6], 14, 19, 3, 16, "published", "local", 4.4, 58, 1,
             [("Партер", 4200, 250, 120), ("Балкон", 2500, 200, 60), ("VIP-ложа", 8000, 20, 4)],
             "Бродвейская классика в новой русскоязычной версии."),
            ("Гамлет", 2, 10, [5], 20, 19, 3, 12, "published", "local", 4.7, 41, 2,
             [("Партер", 2800, 300, 90), ("Бельэтаж", 2000, 200, 45)],
             "Трагедия Шекспира в режиссуре современного автора."),
            ("Выставка «Цифровой ренессанс»", 3, 11, [8], 1, 11, 8, 0, "published", "local", 4.5, 87, 1,
             [("Взрослый", 800, 500, 210), ("Студенческий", 400, 300, 150), ("Семейный", 1500, 100, 12)],
             "Интерактивные инсталляции на стыке искусства и технологий. Работает ежедневно."),
            ("Стендап-вечер: Новые лица", 4, 12, [9], 3, 21, 2, 18, "published", "local", 4.2, 77, 1,
             [("Входной", 1500, 300, 280), ("Столик на двоих", 4000, 40, 40)],
             "Девять комиков, по десять минут нового материала."),
            ("Data & AI Summit 2026", 5, 7, [10], 12, 10, 8, 12, "published", "KudaGo", 4.5, 33, 3,
             [("Участник", 2500, 150, 70), ("Онлайн", 900, 500, 120), ("Pro-пакет", 6000, 30, 8)],
             "Конференция о данных и машинном обучении: 20 докладов, воркшопы, нетворкинг."),
            ("Лекция «История Москвы в 100 зданиях»", 5, 7, [11], 6, 19, 2, 6, "published", "KudaGo", 4.6, 28, 3,
             [("Стандарт", 600, 120, 75)], "Прогулка по истории города от Кремля до современных башен."),
            ("Хоккей: Ак Барс — СКА", 6, 8, [14], 4, 19, 3, 6, "published", "KudaGo", 4.5, 64, 3,
             [("Сектор A", 1800, 3000, 2900), ("Сектор B", 1200, 4000, 2100), ("Ложа", 7500, 100, 100)],
             "Матч регулярного чемпионата КХЛ."),
            ("Футбол: Урал — Динамо", 6, 9, [13], 11, 17, 2, 6, "published", "KudaGo", 4.1, 22, 3,
             [("Восток", 700, 8000, 2500), ("Запад", 1100, 8000, 3000)], "Матч чемпионата страны."),
            ("Осенний Open-Air", 8, 13, [16, 4], 25, 14, 10, 16, "published", "local", 4.7, 140, 1,
             [("Входной", 2900, 5000, 3100), ("Fast Track", 4900, 800, 300), ("VIP", 12000, 100, 35)],
             "Двадцать артистов на трёх сценах. Еда, ярмарка, зона отдыха."),
            ("Кинопоказ: «Солярис» с лекцией", 7, 14, [15], 7, 20, 3, 12, "published", "KudaGo", 4.8, 54, 3,
             [("Стандарт", 700, 150, 90), ("Пара", 1200, 40, 20)], "Фильм Тарковского и лекция киноведа."),
            ("Electronic Night: Techno Bunker", 1, 5, [4], 16, 22, 6, 18, "published", "local", 4.3, 49, 2,
             [("Ранний билет", 1500, 500, 500), ("Стандарт", 2200, 1500, 900)], "Ночь техно: четыре сцены, лайнап из Берлина."),
            ("Симфонический оркестр: Рахманинов", 1, 6, [3], 8, 19, 2, 6, "published", "local", 4.9, 120, 1,
             [("Партер", 2600, 500, 260), ("Амфитеатр", 1500, 600, 210), ("Балкон", 900, 400, 80)],
             "Второй фортепианный концерт и Симфонические танцы."),
            ("Джаз в Консерватории", 1, 6, [2], -10, 19, 2, 12, "finished", "local", 4.7, 85, 1,
             [("Партер", 2200, 400, 380), ("Балкон", 1200, 300, 250)], "Прошедший вечер джаза — можно оставить отзыв."),
            ("Хоккей: СКА — ЦСКА", 6, 5, [14], -5, 19, 3, 6, "finished", "local", 4.4, 52, 2,
             [("Сектор A", 1900, 3000, 2800), ("Сектор B", 1300, 3500, 3000)], "Матч состоялся."),
            ("Выставка «Русский авангард»", 3, 11, [8], -20, 11, 8, 0, "finished", "local", 4.6, 64, 1,
             [("Взрослый", 700, 400, 380), ("Студенческий", 350, 200, 170)], "Завершённая выставка: можно оставить отзыв."),
            ("Лекция «Архитектура Москвы»", 5, 7, [11], -3, 19, 2, 6, "finished", "KudaGo", 4.2, 18, 3,
             [("Стандарт", 500, 150, 120)], "Лекция состоялась три дня назад."),
            ("Рок-фестиваль «Гроза»", 1, 1, [1, 16], 13, 15, 8, 16, "cancelled", "local", 0, 0, 1,
             [("Стандарт", 3000, 2000, 400), ("VIP", 7000, 200, 30)], "Отменён организатором из-за технических причин."),
            ("Мастер-класс: Основы Data Science", 5, 7, [12, 10], 30, 18, 3, 12, "draft", "local", 0, 0, 1,
             [("Участник", 1800, 40, 0)], "Черновик: практический курс для начинающих."),
            ("Новогодний мюзикл", 2, 3, [6], 70, 18, 2, 0, "draft", "local", 0, 0, 1,
             [("Партер", 3500, 250, 0), ("Балкон", 2000, 200, 0)], "Черновик новогоднего представления."),
        ]
        self.events = []
        tid = 1
        for i, e in enumerate(E, start=1):
            (title, cat, ven, ints, day, hh, dur, age, status, src, rt, n, org, types, desc) = e
            start = at(day, hh)
            ev = dict(id=i, title=title, description=desc + " " + lorem, category_id=cat, venue_id=ven,
                      organizer_id=org, starts_at=start, ends_at=start + timedelta(hours=dur), age=age,
                      status=status, source=src, source_url=("https://kudago.com/event/%d/" % (1000 + i)) if src == "KudaGo" else "",
                      source_updated=LAST_SYNC if src == "KudaGo" else None, interests=ints, rating=rt, reviews_n=n,
                      deleted_at=None, types=[], created_at=at(-30), updated_at=at(-2))
            for (nm, price, total, sold) in types:
                ev["types"].append(dict(id=tid, event_id=i, name=nm, price=price, total=total, sold=sold))
                tid += 1
            self.events.append(ev)
        # удалённые (корзина организатора)
        for j, (title, days_ago) in enumerate([("Тестовое мероприятие", 3), ("Старый концерт (дубль)", 12)], start=1):
            i = len(self.events) + 1
            start = at(40 + j, 19)
            ev = dict(id=i, title=title, description="Удалено организатором.", category_id=1, venue_id=1, organizer_id=1,
                      starts_at=start, ends_at=start + timedelta(hours=2), age=0, status="draft", source="local",
                      source_url="", source_updated=None, interests=[1], rating=0, reviews_n=0,
                      deleted_at=at(-days_ago, 15), types=[dict(id=tid, event_id=i, name="Стандарт", price=1000, total=100, sold=0)],
                      created_at=at(-40), updated_at=at(-days_ago))
            tid += 1
            self.events.append(ev)
        self._next_type_id = tid

    def event(self, eid):
        return next((e for e in self.events if e["id"] == int(eid)), None)

    def ev_type(self, type_id):
        for e in self.events:
            for t in e["types"]:
                if t["id"] == type_id:
                    return e, t
        return None, None

    @staticmethod
    def stock(e):
        return sum(max(0, t["total"] - t["sold"]) for t in e["types"])

    @staticmethod
    def capacity_total(e):
        return sum(t["total"] for t in e["types"])

    @staticmethod
    def min_price(e):
        return min((t["price"] for t in e["types"]), default=0)

    def _seed_orders(self):
        self.orders = []
        self.tickets = []
        self._oid = 1000
        self._tkid = 0

        def mk(uid, status, items, created_days, **kw):
            self._oid += 1
            its = []
            for (tid, qty) in items:
                ev, tp = self.ev_type(tid)
                its.append(dict(type_id=tid, event_id=ev["id"], type_name=tp["name"], qty=qty, price=tp["price"]))
            o = dict(id=self._oid, user_id=uid, status=status, items=its, created_at=at(-created_days, 14),
                     total=sum(i["qty"] * i["price"] for i in its), event_id=its[0]["event_id"],
                     reserve_until=None, payment_method=None, paid_at=None)
            o.update(kw)
            self.orders.append(o)
            if status in ("paid", "completed", "refunded"):
                o["payment_method"] = "card"
                o["paid_at"] = o["created_at"] + timedelta(minutes=3)
                for it in its:
                    for _ in range(it["qty"]):
                        self._issue_ticket(o, it, "used" if status == "completed" else ("refunded" if status == "refunded" else "valid"))
            return o

        t = lambda ev_id, idx=0: self.event(ev_id)["types"][idx]["id"]
        mk(1, "completed", [(t(16), 2)], 12)                      # 1001 — джаз в Консерватории, отзыв опубликован
        mk(1, "paid", [(t(2, 0), 2)], 3)                          # 1002 — сегодня вечером (возврат нельзя)
        mk(1, "paid", [(t(1, 0), 2), (t(1, 1), 1)], 2)            # 1003 — через 5 дней (возврат можно)
        mk(1, "new", [(t(3, 1), 2)], 0, created_at=NOW - timedelta(minutes=3), reserve_until=datetime.now() + timedelta(minutes=12))   # 1004 — ждёт оплаты
        mk(1, "cancelled", [(t(4, 0), 1)], 20)                    # 1005
        mk(1, "refunded", [(t(14, 0), 2)], 9)                     # 1006
        mk(2, "paid", [(t(12, 0), 2)], 4)                         # 1007
        mk(2, "completed", [(t(17, 0), 1)], 8)                    # 1008 — матч
        mk(9, "paid", [(t(6, 0), 1)], 1)                          # 1009
        mk(6, "paid", [(t(10, 1), 3)], 2)                         # 1010
        mk(7, "paid", [(t(7, 0), 2), (t(7, 1), 1)], 1)            # 1011
        mk(1, "completed", [(t(17, 0), 1)], 8)                    # 1012 — матч прошёл: можно оставить отзыв
        mk(1, "completed", [(t(18, 0), 1)], 22)                   # 1013 — выставка: отзыв на проверке
        mk(1, "completed", [(t(19, 0), 1)], 5)                    # 1014 — лекция: отзыв отклонён
        mk(7, "completed", [(t(16, 0), 1)], 11)                   # 1015
        mk(9, "completed", [(t(16, 1), 1)], 11)                   # 1016
        mk(6, "completed", [(t(17, 1), 1)], 7)                    # 1017
        mk(9, "completed", [(t(18, 0), 1)], 21)                   # 1018

    def _issue_ticket(self, order, item, status):
        self._tkid += 1
        code = "AF11-%04X-%04X" % (self.rnd.randint(0, 0xFFFF), 0x1000 + self._tkid)
        self.tickets.append(dict(id=self._tkid, order_id=order["id"], event_id=item["event_id"], type_id=item["type_id"],
                                 type_name=item["type_name"], user_id=order["user_id"], code=code, status=status,
                                 price=item["price"]))

    def _seed_social(self):
        self.favorites = {1: {1, 3, 12}, 2: {3, 14}}
        self.subscriptions = [
            dict(id=1, user_id=1, kind="category", target_id=1, active=True, created_at=at(-30)),
            dict(id=2, user_id=1, kind="interest", target_id=2, active=True, created_at=at(-25)),
            dict(id=3, user_id=1, kind="venue", target_id=3, active=False, created_at=at(-12)),
            dict(id=4, user_id=1, kind="organizer", target_id=1, active=True, created_at=at(-5)),
            dict(id=5, user_id=2, kind="interest", target_id=7, active=True, created_at=at(-9)),
        ]
        self.hidden_recs = {}       # user_id -> set(event_id)
        self.saved_filters = {1: [dict(name="Джаз в Москве", q="", category_id=1, city_id=1, interest_id=2),
                                  dict(name="Бесплатные лекции", q="", category_id=5, city_id=0, interest_id=0)]}
        rv = []

        def r(eid, uid, rating, text, status, reason="", d=5):
            rv.append(dict(id=len(rv) + 1, event_id=eid, user_id=uid, rating=rating, text=text, status=status,
                           reason=reason, created_at=at(-d, 18), moderator_id=4 if status != "pending" else None,
                           moderated_at=at(-max(d - 1, 0), 11) if status != "pending" else None))
        r(16, 1, 5, "Прекрасный вечер: звук в зале Консерватории безупречный, программа продуманная.", "approved", d=9)
        r(16, 7, 4, "Очень понравилось, только гардероб работал медленно и пришлось долго ждать.", "pending", d=8)
        r(16, 9, 3, "Нормально, но ожидал большего. Антракт слишком короткий для такого зала.", "pending", d=8)
        r(17, 2, 5, "Отличный матч, организация на высоте, парковка и вход продуманы.", "approved", d=4)
        r(17, 6, 1, "Ужасно!!! Всё плохо, никому не советую, деньги на ветер и обман.", "rejected",
          "Оскорбительная лексика без аргументации", d=4)
        r(18, 1, 4, "Интересные инсталляции, особенно зал с проекциями. Хотелось бы больше пояснений.", "pending", d=2)
        r(18, 9, 5, "Рекомендую всем, кто интересуется искусством начала XX века. Отличная экспозиция!", "pending", d=1)
        r(19, 1, 2, "Подробный разбор этой лекции на моём канале t.me/example_channel — заходите, подписывайтесь!", "rejected",
          "Реклама и ссылки на сторонние ресурсы", d=3)
        r(1, 9, 5, "Ходил на предыдущий тур этой группы, лучшее живое выступление, что я слышал.", "approved", d=6)
        r(2, 7, 5, "Камерная атмосфера, отличные музыканты. Рекомендую к посещению всем любителям джаза!", "approved", d=7)
        r(15, 9, 5, "Рахманинов в таком исполнении — это событие. Слушала на предыдущем концерте.", "approved", d=15)
        self.reviews = rv
        self.notifications = []
        n = lambda uid, typ, title, text, ago_h, read, ref: self.notifications.append(
            dict(id=len(self.notifications) + 1, user_id=uid, type=typ, title=title, text=text,
                 created_at=NOW - timedelta(hours=ago_h), read=read, ref=ref))
        n(1, "new_event", "Новое мероприятие: Симфонический оркестр: Рахманинов", "Подписка на категорию «Концерты»", 3, False, ("event_details", {"event_id": 15}))
        n(1, "order", "Заказ №1003 оплачен", "Билеты доступны в разделе «Мои билеты»", 48, False, ("order_details", {"order_id": 1003}))
        n(1, "review", "Отзыв опубликован", "Ваш отзыв на «Джаз в Консерватории» одобрен модератором", 72, True, ("my_reviews", {}))
        n(1, "new_event", "Новое мероприятие: Джазовый вечер на Таганке", "Подписка на интерес «Джаз»", 100, True, ("event_details", {"event_id": 2}))
        n(1, "system", "Изменены условия возврата", "Срок возврата билетов — 24 часа до начала", 200, True, None)
        n(1, "order", "Заказ №1004 ждёт оплаты", "Резерв билетов истекает через 12 минут", 0.2, False, ("order_details", {"order_id": 1004}))
        n(2, "new_event", "Новое мероприятие: Щелкунчик", "Подписка на интерес «Балет»", 5, False, ("event_details", {"event_id": 3}))
        n(3, "review", "Новый отзыв на ваше мероприятие", "Пользователь оставил отзыв на «Джаз в Консерватории»", 8, False, ("my_reviews", {}))
        n(4, "system", "В очереди 4 отзыва", "Требуют проверки", 1, False, None)

    def _seed_admin(self):
        rnd = self.rnd
        self.audit = []
        acts = [("elena", "UPDATE", "event", 1, "status=draft", "status=published"),
                ("elena", "INSERT", "event", 22, "—", "title='Новогодний мюзикл'"),
                ("maxim", "UPDATE", "review", 3, "status=pending", "status=approved"),
                ("admin", "UPDATE", "user", 8, "status=active", "status=blocked"),
                ("artur", "INSERT", "order", 1004, "—", "status=new"),
                ("artur", "UPDATE", "order", 1003, "status=new", "status=paid"),
                ("maxim", "UPDATE", "review", 5, "status=pending", "status=rejected"),
                ("admin", "UPDATE", "api_source", 1, "ttl=30", "ttl=60"),
                ("elena", "DELETE", "event", 23, "deleted_at=NULL", "deleted_at=now()"),
                ("admin", "UPDATE", "user", 11, "must_change_password=false", "must_change_password=true"),
                ("sofia", "INSERT", "favorite", 14, "—", "event_id=14"),
                ("admin", "UPDATE", "settings", 0, "reserve_minutes=10", "reserve_minutes=15"),
                ("elena", "UPDATE", "event", 20, "status=published", "status=cancelled"),
                ("artur", "UPDATE", "order", 1006, "status=paid", "status=refunded"),
                ("admin", "INSERT", "template", 3, "—", "name='Экспорт продаж'")]
        for i, a in enumerate(acts):
            self.audit.append(dict(id=i + 1, ts=NOW - timedelta(hours=i * 7 + rnd.randint(0, 5), minutes=rnd.randint(0, 59)),
                                   user=a[0], action=a[1], entity=a[2], entity_id=a[3], before=a[4], after=a[5]))
        self.audit.sort(key=lambda x: x["ts"], reverse=True)

        # Источники и их параметры совпадают с таблицей api_source комплекта БД (первые три — в V010__reference_data, ticketmaster — в seed_demo.sql):
        # 1 kudago, 2 nominatim, 3 open_meteo, 4 ticketmaster; ttl и interval — в минутах (в БД cache_ttl_sec / sync_interval_min).
        self.api_sources = [
            dict(id=1, name="KudaGo (афиша: события, площадки, категории)", url="https://kudago.com/public-api/v1.4/", auth="Без ключа", key="",
                 timeout=10, retries=3, rps=5, ttl=60, auto=True, interval=360, status="ok"),
            dict(id=2, name="Nominatim (геокодирование площадок)", url="https://nominatim.openstreetmap.org/search",
                 auth="User-Agent", key="Afisha11/1.0 (student project)", timeout=15, retries=2, rps=1, ttl=43200, auto=False,
                 interval=1440, status="ok"),
            dict(id=3, name="Open-Meteo (прогноз погоды)", url="https://api.open-meteo.com/v1/forecast", auth="Без ключа",
                 key="", timeout=10, retries=3, rps=2, ttl=180, auto=False, interval=180, status="ok"),
            dict(id=4, name="Ticketmaster Discovery (пример, отключён)", url="https://app.ticketmaster.com/discovery/v2/events.json",
                 auth="API-ключ", key="", timeout=10, retries=3, rps=5, ttl=60, auto=False, interval=720, status="disabled"),
        ]
        for src in self.api_sources:
            src["enabled"] = src["status"] != "disabled"
            src["cache_src"] = {1: "KudaGo", 2: "Nominatim", 3: "Open-Meteo", 4: "Ticketmaster"}[src["id"]]
            src["limit_note"] = {1: "Ориентир ≈5 запросов/с — уточнить в документации KudaGo перед запуском в промышленную эксплуатацию.",
                                 2: "Политика OSM: не более 1 запроса/с, обязателен идентифицирующий User-Agent, результаты кешируются (30 суток), "
                                    "на экранах с картой — подпись «© участники OpenStreetMap».",
                                 3: "Бесплатный тариф для некоммерческого использования; ключ не нужен.",
                                 4: "Подключается при наличии ключа партнёра: добавьте ключ и включите источник."}[src["id"]]
        self.api_log = []
        eps = [("kudago.com/public-api/v1.4/events/?location=msk&page=1", 200, False),
               ("kudago.com/public-api/v1.4/events/?location=spb&page=1", 200, False),
               ("kudago.com/public-api/v1.4/places/?location=msk", 200, True),
               ("nominatim.openstreetmap.org/search?q=Крокус+Сити+Холл", 200, False),
               ("api.open-meteo.com/v1/forecast?latitude=55.75", 200, True),
               ("kudago.com/public-api/v1.4/events/?location=kzn", 503, False),
               ("kudago.com/public-api/v1.4/events/?location=ekb", 429, False),
               ("nominatim.openstreetmap.org/search?q=Ак+Барс", 200, False)]
        for i in range(28):
            ep = eps[rnd.randrange(len(eps))]
            self.api_log.append(dict(id=i + 1, ts=NOW - timedelta(minutes=i * 9 + rnd.randint(0, 5)), url=ep[0], status=ep[1],
                                     ms=rnd.randint(80, 900) if ep[1] == 200 else rnd.randint(900, 5000), cached=ep[2]))
        self.cache = [
            dict(id=1, key="kudago:events:msk:p1", source="KudaGo", size_kb=412, records=100, fetched=LAST_SYNC, ttl=60, status="fresh"),
            dict(id=2, key="kudago:events:spb:p1", source="KudaGo", size_kb=288, records=70, fetched=LAST_SYNC - timedelta(minutes=90), ttl=60, status="stale"),
            dict(id=3, key="kudago:events:kzn:p1", source="KudaGo", size_kb=0, records=0, fetched=LAST_SYNC - timedelta(minutes=30), ttl=60, status="error"),
            dict(id=4, key="kudago:places:msk", source="KudaGo", size_kb=640, records=250, fetched=at(-1, 3), ttl=60, status="stale"),
            dict(id=5, key="nominatim:geocode:крокус", source="Nominatim", size_kb=2, records=1, fetched=at(-6, 12), ttl=43200, status="fresh"),
            dict(id=6, key="nominatim:geocode:татнефть", source="Nominatim", size_kb=2, records=1, fetched=at(-6, 12), ttl=43200, status="fresh"),
            dict(id=7, key="openmeteo:forecast:msk", source="Open-Meteo", size_kb=14, records=7, fetched=NOW - timedelta(hours=4), ttl=180, status="stale"),
            dict(id=8, key="kudago:events:ekb:p1", source="KudaGo", size_kb=120, records=30, fetched=LAST_SYNC - timedelta(hours=7), ttl=60, status="invalidated"),
        ]
        self.cache_schedule = dict(enabled=True, every_min=60)
        self.queue = [
            dict(id=1, ts=NOW - timedelta(minutes=50), entity="favorite", action="INSERT", payload="event_id=14", status="applied", client="", server="", error=""),
            dict(id=2, ts=NOW - timedelta(minutes=34), entity="event", action="UPDATE", payload="title: «Гамлет»", status="conflict",
                 client="Гамлет (новая редакция)", server="Гамлет", error="Запись изменена на сервере"),
            dict(id=3, ts=NOW - timedelta(minutes=20), entity="review", action="INSERT", payload="event_id=17, rating=5", status="pending", client="", server="", error=""),
            dict(id=4, ts=NOW - timedelta(minutes=18), entity="subscription", action="UPDATE", payload="id=3, active=false", status="failed",
                 client="", server="", error="HTTP 503 Service Unavailable"),
            dict(id=5, ts=NOW - timedelta(minutes=5), entity="event", action="UPDATE", payload="price: VIP 9000 → 9500", status="conflict",
                 client="9500", server="9200", error="Цена изменена другим пользователем"),
        ]
        self.templates = [
            dict(id=1, name="Импорт афиши (KudaGo CSV)", kind="import", format="CSV", encoding="UTF-8", delimiter=";", schedule="—",
                 mapping={"Название": "title", "Дата": "starts_at", "Площадка": "venue", "Цена": "price"}),
            dict(id=2, name="Импорт из Excel организатора", kind="import", format="XLSX", encoding="UTF-8", delimiter="—", schedule="—",
                 mapping={"Мероприятие": "title", "Начало": "starts_at", "Место": "venue"}),
            dict(id=3, name="Экспорт продаж", kind="export", format="CSV", encoding="Windows-1251", delimiter=";", schedule="ежедневно в 03:00", mapping={}),
            dict(id=4, name="Экспорт афиши в JSON", kind="export", format="JSON", encoding="UTF-8", delimiter="—", schedule="—", mapping={}),
        ]
        self.logs = []
        msgs = [("INFO", "http: GET /events 200 34 ms"), ("INFO", "sync: KudaGo events: получено 100 записей"),
                ("DEBUG", "cache: hit kudago:events:msk:p1"), ("WARNING", "api: KudaGo ответил 429, повтор через 2 с"),
                ("ERROR", "api: KudaGo events kzn: HTTP 503 после 3 попыток"), ("INFO", "auth: вход artur (user)"),
                ("DEBUG", "db: SELECT * FROM event WHERE status='published'"), ("INFO", "orders: создан заказ №1004, резерв 15 мин"),
                ("WARNING", "orders: резерв заказа истекает, осталось 3 мин"), ("INFO", "reco: пересчёт рекомендаций user=1"),
                ("ERROR", "geo: Nominatim timeout 15 с (Ак Барс)"), ("INFO", "audit: запись 12 добавлена")]
        for i in range(70):
            lv, m = msgs[rnd.randrange(len(msgs))]
            self.logs.append((NOW - timedelta(minutes=i * 6 + rnd.randint(0, 3)), lv, m))
        self.logs.sort(key=lambda x: x[0])

    # ================================================================ вспомогательное
    def log(self, level, msg):
        self.logs.append((datetime.now().replace(microsecond=0), level, msg))
        self.logs = self.logs[-400:]

    def audit_add(self, user, action, entity, entity_id, before="—", after="—"):
        self.audit.insert(0, dict(id=max([a["id"] for a in self.audit] + [0]) + 1, ts=datetime.now().replace(microsecond=0),
                                  user=user, action=action, entity=entity, entity_id=entity_id, before=before, after=after))

    def enqueue(self, entity, action, payload):
        """Офлайн-очередь: изменение сохраняется локально и ждёт синхронизации."""
        self.queue.append(dict(id=max([q["id"] for q in self.queue] + [0]) + 1, ts=datetime.now().replace(microsecond=0),
                               entity=entity, action=action, payload=payload, status="pending", client="", server="", error=""))

    def queue_pending(self):
        return sum(1 for q in self.queue if q["status"] in ("pending", "failed"))

    def unread_count(self, uid):
        return sum(1 for n in self.notifications if n["user_id"] == uid and not n["read"])

    def notify(self, uid, typ, title, text, ref=None):
        self.notifications.insert(0, dict(id=max([n["id"] for n in self.notifications] + [0]) + 1, user_id=uid, type=typ,
                                          title=title, text=text, created_at=datetime.now().replace(microsecond=0), read=False, ref=ref))

    # ================================================================ каталог
    def public_events(self):
        return [e for e in self.events if e["status"] == "published" and not e["deleted_at"]]

    def search_events(self, q="", category_id=0, city_id=0, interest_id=0, date_from=None, date_to=None,
                      price_from=None, price_to=None, age=None, only_free=False, sort="date", statuses=("published",),
                      venue_id=0, organizer_id=0):
        res = []
        q = (q or "").strip().lower()
        for e in self.events:
            if e["deleted_at"] or e["status"] not in statuses:
                continue
            v = self.venue(e["venue_id"])
            if q and q not in e["title"].lower() and q not in v["name"].lower() and q not in self.category(e["category_id"]).lower():
                continue
            if category_id and e["category_id"] != category_id:
                continue
            if venue_id and e["venue_id"] != venue_id:
                continue
            if organizer_id and e["organizer_id"] != organizer_id:
                continue
            if city_id and v["city_id"] != city_id:
                continue
            if interest_id and interest_id not in e["interests"]:
                continue
            if date_from and e["starts_at"].date() < date_from:
                continue
            if date_to and e["starts_at"].date() > date_to:
                continue
            mp = self.min_price(e)
            if price_from is not None and mp < price_from:
                continue
            if price_to is not None and mp > price_to:
                continue
            if age is not None and e["age"] > age:
                continue
            if only_free and self.stock(e) <= 0:
                continue
            res.append(e)
        if sort == "rating":
            res.sort(key=lambda e: (-e["rating"], e["starts_at"]))
        elif sort == "price":
            res.sort(key=lambda e: self.min_price(e))
        else:
            res.sort(key=lambda e: e["starts_at"])
        return res

    def upcoming(self, limit=6):
        return [e for e in self.search_events() if e["starts_at"] >= NOW][:limit]

    def popular(self, limit=4):
        return self.search_events(sort="rating")[:limit]

    def venue_events(self, vid):
        return [e for e in self.public_events() if e["venue_id"] == vid]

    def venue_rating(self, vid):
        evs = [e for e in self.events if e["venue_id"] == vid and e["rating"] and not e["deleted_at"]]
        if not evs:
            return 0.0, 0
        n = sum(e["reviews_n"] for e in evs)
        return sum(e["rating"] * e["reviews_n"] for e in evs) / max(1, n), n

    def weather(self, e):
        """Прогноз на дату (мок вместо Open-Meteo)."""
        k = (e["starts_at"].day + e["id"]) % 5
        return [("+14°", "дождь"), ("+11°", "облачно"), ("+16°", "ясно"), ("+9°", "дождь со снегом"), ("+12°", "переменная облачность")][k]

    def rating_hist(self, eid):
        e = self.event(eid)
        n = e["reviews_n"]
        if not n:
            return {5: 0, 4: 0, 3: 0, 2: 0, 1: 0}
        r = e["rating"]
        w5 = max(0.1, (r - 3) / 2) * 0.8
        parts = {5: w5, 4: (1 - w5) * 0.5, 3: (1 - w5) * 0.25, 2: (1 - w5) * 0.15, 1: (1 - w5) * 0.10}
        return {k: int(round(v * n)) for k, v in parts.items()}

    def event_reviews(self, eid, status="approved"):
        return [r for r in self.reviews if r["event_id"] == eid and (status is None or r["status"] == status)]

    # ================================================================ покупки
    def create_order(self, user, event_id, items):
        """items: {type_id: qty}. Резервирует билеты на reserve_minutes. Возвращает заказ."""
        e = self.event(event_id)
        if not e or e["status"] != "published":
            raise MockError("Мероприятие недоступно для покупки")
        its = []
        for tid, qty in items.items():
            if qty <= 0:
                continue
            _, tp = self.ev_type(tid)
            free = tp["total"] - tp["sold"]
            if qty > free:
                raise MockError(f"Недостаточно билетов «{tp['name']}»: осталось {free}", ) from None
            its.append(dict(type_id=tid, event_id=event_id, type_name=tp["name"], qty=qty, price=tp["price"]))
        if not its:
            raise MockError("Выберите хотя бы один билет")
        for it in its:
            self.ev_type(it["type_id"])[1]["sold"] += it["qty"]
        self._oid += 1
        o = dict(id=self._oid, user_id=user["id"], status="new", items=its, created_at=datetime.now().replace(microsecond=0),
                 total=sum(i["qty"] * i["price"] for i in its), event_id=event_id,
                 reserve_until=datetime.now() + timedelta(minutes=self.settings["reserve_minutes"]), payment_method=None, paid_at=None)
        self.orders.append(o)
        self.audit_add(user["login"], "INSERT", "order", o["id"], "—", "status=new")
        return o

    def order(self, oid):
        return next((o for o in self.orders if o["id"] == int(oid)), None)

    def pay_order(self, oid, method):
        o = self.order(oid)
        if not o or o["status"] != "new":
            raise MockError("Заказ нельзя оплатить в текущем статусе")
        o["status"] = "paid"
        o["payment_method"] = method
        o["paid_at"] = datetime.now().replace(microsecond=0)
        o["reserve_until"] = None
        for it in o["items"]:
            for _ in range(it["qty"]):
                self._issue_ticket(o, it, "valid")
        self.audit_add(self.user(o["user_id"])["login"], "UPDATE", "order", o["id"], "status=new", "status=paid")
        self.notify(o["user_id"], "order", f"Заказ №{o['id']} оплачен", "Билеты доступны в разделе «Мои билеты»",
                    ("order_details", {"order_id": o["id"]}))
        return o

    def cancel_order(self, oid, reason="cancelled"):
        o = self.order(oid)
        if not o or o["status"] != "new":
            raise MockError("Отменить можно только неоплаченный заказ")
        o["status"] = "cancelled"
        o["reserve_until"] = None
        for it in o["items"]:
            self.ev_type(it["type_id"])[1]["sold"] -= it["qty"]
        self.audit_add(self.user(o["user_id"])["login"], "UPDATE", "order", o["id"], "status=new", "status=cancelled")
        return o

    def can_refund(self, o):
        """(можно ли, причина). Возврат: заказ paid и до начала больше refund_hours часов."""
        if o["status"] != "paid":
            return False, "Вернуть можно только оплаченный заказ"
        e = self.event(o["event_id"])
        hours = (e["starts_at"] - datetime.now().replace(hour=10, minute=30)).total_seconds() / 3600
        if hours < self.settings["refund_hours"]:
            return False, f"Возврат возможен не позднее чем за {self.settings['refund_hours']} ч до начала"
        return True, ""

    def refund_order(self, oid):
        o = self.order(oid)
        ok, why = self.can_refund(o)
        if not ok:
            raise MockError(why)
        o["status"] = "refunded"
        for it in o["items"]:
            self.ev_type(it["type_id"])[1]["sold"] -= it["qty"]
        for t in self.tickets:
            if t["order_id"] == o["id"]:
                t["status"] = "refunded"
        self.audit_add(self.user(o["user_id"])["login"], "UPDATE", "order", o["id"], "status=paid", "status=refunded")
        return o

    def expire_orders(self):
        """Отменяет заказы с истёкшим резервом (вызывается таймером). Возвращает номера отменённых заказов."""
        done = []
        for o in self.orders:
            if o["status"] == "new" and o["reserve_until"] and o["reserve_until"] < datetime.now():
                self.cancel_order(o["id"])
                done.append(o["id"])
        return done

    def user_orders(self, uid):
        return sorted([o for o in self.orders if o["user_id"] == uid], key=lambda o: o["created_at"], reverse=True)

    def user_tickets(self, uid):
        return [t for t in self.tickets if t["user_id"] == uid]

    # ================================================================ отзывы
    def can_review(self, uid, eid):
        """Отзыв можно оставить, если куплен билет и мероприятие уже началось."""
        e = self.event(eid)
        if uid is None:
            return False, "Войдите, чтобы оставить отзыв"
        has = any(o["user_id"] == uid and o["event_id"] == eid and o["status"] in ("paid", "completed") for o in self.orders)
        if not has:
            return False, "Отзыв доступен только покупателям билетов"
        if e["starts_at"] > NOW:
            return False, "Отзыв можно оставить после начала мероприятия"
        return True, ""

    def user_review(self, uid, eid):
        return next((r for r in self.reviews if r["user_id"] == uid and r["event_id"] == eid), None)

    def submit_review(self, uid, eid, rating, text):
        if not 1 <= rating <= 5:
            raise MockError("Поставьте оценку от 1 до 5")
        if len(text.strip()) < 20:
            raise MockError("Текст отзыва — не короче 20 символов")
        r = self.user_review(uid, eid)
        if r:
            r.update(rating=rating, text=text, status="pending", reason="")
        else:
            r = dict(id=max([x["id"] for x in self.reviews] + [0]) + 1, event_id=eid, user_id=uid, rating=rating, text=text,
                     status="pending", reason="", created_at=datetime.now().replace(microsecond=0), moderator_id=None)
            self.reviews.append(r)
        self.audit_add(self.user(uid)["login"], "UPSERT", "review", r["id"], "—", "status=pending")
        return r

    def moderate(self, rid, approve, reason, moderator):
        """Решение модератора. Допустимо: pending → approved | rejected, approved → rejected (снятие с публикации);
        rejected → approved нельзя — автор должен исправить отзыв (таблица status_transition в БД)."""
        r = next(x for x in self.reviews if x["id"] == rid)
        before = r["status"]
        target = "approved" if approve else "rejected"
        if (before, target) not in (("pending", "approved"), ("pending", "rejected"), ("approved", "rejected")):
            raise MockError("Недопустимый переход статуса: %s → %s" % (before, target))
        if not approve and not reason.strip():
            raise MockError("Укажите причину отклонения")
        e = self.event(r["event_id"])
        r["status"] = target
        r["reason"] = "" if approve else reason.strip()
        r["moderator_id"] = moderator["id"]
        r["moderated_at"] = datetime.now().replace(microsecond=0)
        if approve:   # пересчёт рейтинга мероприятия
            e["rating"] = round((e["rating"] * e["reviews_n"] + r["rating"]) / (e["reviews_n"] + 1), 2)
            e["reviews_n"] += 1
        elif before == "approved":
            n = e["reviews_n"]
            e["rating"] = round((e["rating"] * n - r["rating"]) / (n - 1), 2) if n > 1 else 0
            e["reviews_n"] = max(0, n - 1)
        self.audit_add(moderator["login"], "UPDATE", "review", rid, f"status={before}", f"status={r['status']}")
        self.notify(r["user_id"], "review", "Отзыв " + ("опубликован" if approve else "отклонён"),
                    e["title"] + ("" if approve else f" — {reason}"), ("my_reviews", {}))
        return r

    # ================================================================ избранное, подписки, рекомендации
    def is_fav(self, uid, eid):
        return eid in self.favorites.get(uid, set())

    def toggle_fav(self, uid, eid):
        s = self.favorites.setdefault(uid, set())
        if eid in s:
            s.discard(eid)
            return False
        s.add(eid)
        return True

    def favs(self, uid):
        return [self.event(i) for i in sorted(self.favorites.get(uid, set())) if self.event(i)]

    def user_subs(self, uid):
        return [s for s in self.subscriptions if s["user_id"] == uid]

    def sub_target_name(self, s):
        return {"category": self.category, "interest": self.interest, "organizer": self.organizer,
                "venue": lambda i: self.venues[i]["name"]}[s["kind"]](s["target_id"])

    def add_sub(self, uid, kind, target_id):
        if any(s for s in self.subscriptions if s["user_id"] == uid and s["kind"] == kind and s["target_id"] == target_id):
            raise MockError("Такая подписка уже есть")
        s = dict(id=max([x["id"] for x in self.subscriptions] + [0]) + 1, user_id=uid, kind=kind, target_id=target_id,
                 active=True, created_at=datetime.now().replace(microsecond=0))
        self.subscriptions.append(s)
        return s

    def recommendations(self, user):
        """Список (событие, score, [причины]); score 0..100 по формуле: интересы 40 + подписки 20 + рейтинг 20 + популярность 20."""
        hidden = self.hidden_recs.get(user["id"], set())
        subs = [s for s in self.user_subs(user["id"]) if s["active"]]
        res = []
        max_sold = max([sum(t["sold"] for t in e["types"]) for e in self.public_events()] + [1])
        for e in self.public_events():
            if e["id"] in hidden or e["starts_at"] < NOW:
                continue
            why, score = [], 0.0
            match = [i for i in e["interests"] if i in user["interests"]]
            if match:
                w = max(user["interests"][i] for i in match) / 5
                score += 40 * w
                why.append(("interest", "Совпали интересы: " + ", ".join(f"{self.interest(i)} (вес {user['interests'][i]})" for i in match)))
            for s in subs:
                hit = (s["kind"] == "category" and s["target_id"] == e["category_id"]) or \
                      (s["kind"] == "interest" and s["target_id"] in e["interests"]) or \
                      (s["kind"] == "venue" and s["target_id"] == e["venue_id"]) or \
                      (s["kind"] == "organizer" and s["target_id"] == e["organizer_id"])
                if hit:
                    score += 20
                    why.append(("sub", "Вы подписаны: " + self.sub_target_name(s)))
                    break
            if e["rating"] >= 4.5:
                score += 20 * (e["rating"] - 3) / 2
                why.append(("rating", f"Высокий рейтинг {e['rating']:.1f}"))
            pop = sum(t["sold"] for t in e["types"]) / max_sold
            if pop > 0.4:
                score += 20 * pop
                why.append(("pop", "Популярно: продано " + str(sum(t["sold"] for t in e["types"])) + " билетов"))
            if self.venue(e["venue_id"])["city_id"] == user["city_id"]:
                score += 5
            if why:
                res.append((e, min(99, round(score)), why))
        res.sort(key=lambda x: -x[1])
        return res[:12]

    # ================================================================ организатор
    def org_events(self, user, deleted=False):
        res = []
        for e in self.events:
            if bool(e["deleted_at"]) != deleted:
                continue
            if user["role"] == "admin" or e["organizer_id"] == user["organizer_id"]:
                res.append(e)
        return res

    def new_event_template(self, user):
        return dict(id=None, title="", description="", category_id=1, venue_id=1, organizer_id=user["organizer_id"] or 1,
                    starts_at=at(14, 19), ends_at=at(14, 21), age=0, status="draft", source="local", source_url="",
                    source_updated=None, interests=[], rating=0, reviews_n=0, deleted_at=None,
                    types=[dict(id=None, event_id=None, name="Стандарт", price=1000, total=100, sold=0)])

    def save_event(self, data, user):
        """Создаёт или обновляет мероприятие. data — полный словарь события."""
        if data.get("id"):
            e = self.event(data["id"])
            before = e["status"]
            e.update({k: v for k, v in data.items() if k not in ("types",)})
            old = {t["id"]: t for t in e["types"]}
            new_types = []
            for t in data["types"]:
                if t.get("id") in old:
                    old[t["id"]].update(name=t["name"], price=t["price"], total=max(t["total"], old[t["id"]]["sold"]))
                    new_types.append(old[t["id"]])
                else:
                    self._next_type_id += 1
                    new_types.append(dict(id=self._next_type_id, event_id=e["id"], name=t["name"], price=t["price"], total=t["total"], sold=0))
            e["types"] = new_types
            e["updated_at"] = datetime.now()
            self.audit_add(user["login"], "UPDATE", "event", e["id"], f"status={before}", f"status={e['status']}")
            return e
        e = dict(data)
        e["id"] = max(x["id"] for x in self.events) + 1
        e["created_at"] = e["updated_at"] = datetime.now()
        e["types"] = []
        for t in data["types"]:
            self._next_type_id += 1
            e["types"].append(dict(id=self._next_type_id, event_id=e["id"], name=t["name"], price=t["price"], total=t["total"], sold=0))
        self.events.append(e)
        self.audit_add(user["login"], "INSERT", "event", e["id"], "—", f"title='{e['title']}'")
        return e

    def publish_event(self, eid, user):
        e = self.event(eid)
        e["status"] = "published"
        self.audit_add(user["login"], "UPDATE", "event", eid, "status=draft", "status=published")
        n = 0
        for s in self.subscriptions:
            if s["active"] and ((s["kind"] == "category" and s["target_id"] == e["category_id"]) or
                                (s["kind"] == "organizer" and s["target_id"] == e["organizer_id"]) or
                                (s["kind"] == "interest" and s["target_id"] in e["interests"])):
                self.notify(s["user_id"], "new_event", f"Новое мероприятие: {e['title']}", "Подписка: " + self.sub_target_name(s),
                            ("event_details", {"event_id": eid}))
                n += 1
        return n

    def unpublish_event(self, eid, user):
        e = self.event(eid)
        e["status"] = "draft"
        self.audit_add(user["login"], "UPDATE", "event", eid, "status=published", "status=draft")

    def cancel_event(self, eid, user):
        """published → cancelled; оплаченные заказы возвращаются."""
        e = self.event(eid)
        e["status"] = "cancelled"
        n = 0
        for o in self.orders:
            if o["event_id"] == eid and o["status"] in ("paid", "new"):
                o["status"] = "refunded" if o["status"] == "paid" else "cancelled"
                n += 1
                self.notify(o["user_id"], "order", f"Мероприятие «{e['title']}» отменено", f"Заказ №{o['id']} возвращён", ("order_details", {"order_id": o["id"]}))
        self.audit_add(user["login"], "UPDATE", "event", eid, "status=published", "status=cancelled")
        return n

    def soft_delete(self, eid, user):
        e = self.event(eid)
        e["deleted_at"] = datetime.now().replace(microsecond=0)
        self.audit_add(user["login"], "DELETE", "event", eid, "deleted_at=NULL", "deleted_at=now()")

    def restore(self, eid, user):
        e = self.event(eid)
        e["deleted_at"] = None
        self.audit_add(user["login"], "UPDATE", "event", eid, "deleted_at=now()", "deleted_at=NULL")

    def purge(self, eid, user):
        self.events = [e for e in self.events if e["id"] != eid]
        self.audit_add(user["login"], "DELETE", "event", eid, "deleted", "purged")

    def sales_by_day(self, eid, days=14):
        """Псевдо-продажи по дням (детерминированно от id)."""
        r = random.Random(eid * 7)
        e = self.event(eid)
        total = sum(t["sold"] for t in e["types"])
        vals = [r.randint(1, 10) for _ in range(days)]
        k = total / max(1, sum(vals))
        vals = [int(v * k) for v in vals]
        return [((TODAY - timedelta(days=days - 1 - i)), v) for i, v in enumerate(vals)]

    # ================================================================ администрирование
    def dashboard(self):
        return dict(users=len([u for u in self.users if u["status"] != "deleted"]),
                    events=len(self.public_events()),
                    orders_day=sum(1 for o in self.orders if o["created_at"] >= NOW - timedelta(days=1)) + 14,
                    revenue=sum(o["total"] for o in self.orders if o["status"] in ("paid", "completed")),
                    reviews_pending=sum(1 for r in self.reviews if r["status"] == "pending"),
                    api_errors=sum(1 for l in self.api_log if l["status"] != 200 and l["ts"] >= NOW - timedelta(days=1)),
                    cache_entries=len(self.cache),
                    import_failed=2)

    def api_series(self):
        r = random.Random(5)
        return [(r.randint(60, 140), r.randint(0, 9)) for _ in range(12)]

    def user_log(self, uid):
        login = self.user(uid)["login"]
        return [a for a in self.audit if a["user"] == login][:8]

    def end_sessions(self, uid, keep_current=True):
        n = 0
        for s in self.sessions:
            if s["user_id"] == uid and s["revoked_at"] is None and not (keep_current and s["current"]):
                s["revoked_at"] = datetime.now().replace(microsecond=0)
                n += 1
        return n

    def user_sessions(self, uid, active_only=True):
        return [s for s in self.sessions if s["user_id"] == uid and (not active_only or s["revoked_at"] is None)]


    # ================================================================ администрирование: пользователи
    def user_stats(self, uid):
        orders = [o for o in self.orders if o["user_id"] == uid and o["status"] in ("paid", "completed")]
        return dict(orders=len([o for o in self.orders if o["user_id"] == uid]), spent=sum(o["total"] for o in orders),
                    reviews=len([r for r in self.reviews if r["user_id"] == uid]),
                    subs=len([x for x in self.subscriptions if x["user_id"] == uid]), favs=len(self.favorites.get(uid, ())),
                    events=len([e for e in self.events if e["organizer_id"] == (self.user(uid) or {}).get("organizer_id") and e["deleted_at"] is None])
                    if (self.user(uid) or {}).get("organizer_id") else 0)

    def reset_password(self, uid, admin):
        """Временный пароль показывается администратору один раз; пользователь обязан сменить его при входе."""
        u = self.user(uid)
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
        tmp = "Tmp-" + "".join(self.rnd.choice(alphabet) for _ in range(8)) + "#1"
        self.passwords[u["login"]] = tmp
        u["must_change_password"] = True
        self.end_sessions(uid, keep_current=False)
        self.audit_add(admin["login"], "UPDATE", "user", uid, "must_change_password=false", "must_change_password=true")
        self.notify(uid, "system", "Пароль сброшен администратором", "При следующем входе задайте новый пароль", None)
        return tmp

    def set_user_status(self, uid, status, admin):
        u = self.user(uid)
        before = u["status"]
        u["status"] = status
        if status in ("blocked", "deleted"):
            self.end_sessions(uid, keep_current=False)
        self.audit_add(admin["login"], "UPDATE" if status != "deleted" else "DELETE", "user", uid, f"status={before}", f"status={status}")
        return u

    def set_role(self, uid, role, admin):
        u = self.user(uid)
        before = u["role"]
        u["role"] = role
        if role == "organizer" and not u["organizer_id"]:
            u["organizer_id"] = 1
        if role == "admin":
            u["twofa"] = True
        self.audit_add(admin["login"], "UPDATE", "user", uid, f"role={before}", f"role={role}")
        return u

    # ================================================================ администрирование: внешние API, кеш, синхронизация
    def api_source(self, sid):
        return next((x for x in self.api_sources if x["id"] == sid), None)

    def _api_log_add(self, url, status, ms, cached=False):
        self.api_log.insert(0, dict(id=max([x["id"] for x in self.api_log] + [0]) + 1, ts=datetime.now().replace(microsecond=0),
                                    url=url.replace("https://", ""), status=status, ms=ms, cached=cached))

    def test_api(self, sid, offline=False):
        """Проверка подключения (в прототипе — имитация): код ответа, время, сообщение."""
        s = self.api_source(sid)
        if offline:
            return dict(ok=False, code=0, ms=s["timeout"] * 1000, msg="Нет подключения к сети")
        if not s["enabled"]:
            return dict(ok=False, code=0, ms=0, msg="Источник отключён. Включите его и сохраните настройки.")
        if s["auth"] == "API-ключ" and not s["key"]:
            return dict(ok=False, code=401, ms=0, msg="Не задан API-ключ")
        ms = {1: 238, 2: 291, 3: 412, 4: 96}.get(sid, 300)
        s["status"] = "ok"
        self._api_log_add(s["url"] + "?ping=1", 200, ms)
        self.log("INFO", f"api: проверка {s['name']} — 200 за {ms} мс")
        return dict(ok=True, code=200, ms=ms, msg="Соединение установлено")

    def save_api_source(self, sid, data, admin):
        s = self.api_source(sid)
        before = {k: s[k] for k in data if s.get(k) != data[k] and k != "key"}
        s.update(data)
        s["status"] = "ok" if s["enabled"] else "disabled"
        self.audit_add(admin["login"], "UPDATE", "api_source", sid, ", ".join(f"{k}={v}" for k, v in before.items())[:120] or "—",
                       ", ".join(f"{k}={data[k]}" for k in before)[:120] or "ключ обновлён")
        return s

    def sync_plan(self):
        return [x for x in self.api_sources if x["enabled"]]

    def sync_source(self, sid):
        """Один шаг синхронизации: запрос к источнику, обновление его записей в кеше. Возвращает число записей."""
        s = self.api_source(sid)
        n = {1: 114, 2: 6, 3: 7}.get(sid, 10)
        self._api_log_add(s["url"] + ("events/" if sid == 1 else "") + "?sync=1", 200, {1: 310, 2: 430, 3: 105}.get(sid, 300))
        for c in self.cache:
            if c["source"] == s["cache_src"]:
                c["fetched"] = datetime.now().replace(microsecond=0)
                c["status"] = "fresh"
        self.log("INFO", f"sync: {s['name']}: получено {n} записей")
        return n

    def finish_sync(self, admin):
        """Завершение синхронизации: офлайн-очередь применяется, конфликты остаются на ручное решение."""
        global LAST_SYNC
        applied = 0
        for q in self.queue:
            if q["status"] == "pending":
                q["status"] = "applied"
                applied += 1
        LAST_SYNC = datetime.now().replace(microsecond=0)
        self.audit_add(admin["login"], "INSERT", "sync_run", 0, "—", f"applied={applied}")
        return applied

    def resolve_conflict(self, qid, choice, admin):
        q = next(x for x in self.queue if x["id"] == qid)
        q["status"] = "applied"
        q["error"] = ""
        q["resolution"] = "server_wins" if choice == "server" else "client_wins"
        self.audit_add(admin["login"], "UPDATE", "sync_operation", qid, "status=conflict", f"status=applied, {q['resolution']}")
        return q

    def retry_operation(self, qid, admin):
        q = next(x for x in self.queue if x["id"] == qid)
        q["status"] = "pending"
        q["error"] = ""
        self.audit_add(admin["login"], "UPDATE", "sync_operation", qid, "status=failed", "status=pending")
        return q

    @staticmethod
    def cache_expires(c):
        return c["fetched"] + timedelta(minutes=c["ttl"])

    def cache_invalidate(self, ids, admin):
        n = 0
        for c in self.cache:
            if c["id"] in ids and c["status"] != "invalidated":
                c["status"] = "invalidated"
                n += 1
        if n:
            self.audit_add(admin["login"], "UPDATE", "api_cache", 0, "status=fresh|stale", f"status=invalidated ({n})")
        return n

    def cache_clear(self, admin):
        n, kb = len(self.cache), sum(c["size_kb"] for c in self.cache)
        self.cache = []
        self.audit_add(admin["login"], "DELETE", "api_cache", 0, f"записей: {n}", "записей: 0")
        return n, kb

    def cache_refresh(self, admin, ids=None):
        """Обновить устаревшие, инвалидированные и ошибочные записи (имитация повторной загрузки)."""
        n = 0
        for c in self.cache:
            if (ids is None or c["id"] in ids) and c["status"] in ("stale", "invalidated", "error"):
                c["fetched"] = datetime.now().replace(microsecond=0)
                c["status"] = "fresh"
                if c["records"] == 0:
                    c["records"], c["size_kb"] = 40, 118
                n += 1
        if n:
            self.audit_add(admin["login"], "UPDATE", "api_cache", 0, "status=stale|invalidated", f"status=fresh ({n})")
        return n

    def save_settings(self, new, admin):
        changed = {k: (self.settings.get(k), v) for k, v in new.items() if self.settings.get(k) != v}
        for k, (_, v) in changed.items():
            self.settings[k] = v
        if changed:
            self.audit_add(admin["login"], "UPDATE", "settings", 0, ", ".join(f"{k}={o}" for k, (o, _) in changed.items())[:160],
                           ", ".join(f"{k}={v}" for k, (_, v) in changed.items())[:160])
        return changed


db = MockDB()


def reset():
    """Вернуть моковые данные в исходное состояние (нужно тестам и кнопке «Сбросить демо-данные»)."""
    CITIES[:], CATEGORIES[:], INTERESTS[:] = _DEFAULT_CATALOGS
    db.__init__()
