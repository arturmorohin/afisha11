# -*- coding: utf-8 -*-
"""Приложения Г (REST API), Д (права доступа), Е (машины состояний)."""
import os

STATUS_RU = {
    "order": {"new": "Новый", "paid": "Оплачен", "completed": "Завершён", "cancelled": "Отменён", "refunded": "Возвращён"},
    "ticket": {"valid": "Действует", "used": "Использован", "cancelled": "Аннулирован"},
    "event": {"draft": "Черновик", "published": "Опубликовано", "finished": "Завершено", "cancelled": "Отменено"},
    "review": {"pending": "На проверке", "approved": "Одобрен", "rejected": "Отклонён"},
    "import_job": {"queued": "В очереди", "running": "Выполняется", "done": "Готово", "failed": "Ошибка", "rolled_back": "Откат"},
    "sync_operation": {"pending": "Ожидает", "applied": "Применена", "conflict": "Конфликт", "failed": "Ошибка", "discarded": "Отброшена"},
}
ENTITIES = [
    # (ключ, заголовок, тип ENUM, файл диаграммы)
    ("order", "Заказ", "order_status", "D19_zhiznennyy_cikl_order.png"),
    ("ticket", "Билет", "ticket_status", "D20_zhiznennyy_cikl_ticket.png"),
    ("event", "Мероприятие", "event_status", "D21_zhiznennyy_cikl_event.png"),
    ("review", "Отзыв", "review_status", "D22_zhiznennyy_cikl_review.png"),
    ("import_job", "Задача импорта и экспорта", "job_status", "D23_zhiznennyy_cikl_import_job.png"),
    ("sync_operation", "Операция синхронизации", "sync_status", "D24_zhiznennyy_cikl_sync_operation.png"),
]
METHOD_FILL = {"GET": "E0F2FE", "POST": "DCFCE7", "PUT": "FEF3C7", "PATCH": "FEF3C7", "DELETE": "FEE2E2"}


def build(d, X):
    T, A = X.T, X.A

    # ================================================================================================ Г
    d.section("landscape")
    d.h1("Приложение Г. Спецификация REST API", pagebreak=False)
    d.p(f"Спецификация перечисляет {A.N_EP} методов API версии 1 в {len(A.GROUPS)} группах. Общие соглашения (формат ошибок, страницы, идемпотентность, ограничение частоты, версии) — в разделе 4.8; "
        "точные схемы запросов и ответов формируются из моделей pydantic и публикуются сервером в формате OpenAPI 3.1 (/docs, /redoc, /openapi.json). Адреса даны относительно /api/v1.")
    d.table(["Код доступа", "Кто может вызвать метод"], [[dict(text=k, bold=True, align="center"), v] for k, v in A.ACCESS_TEXT.items()],
            [3.0, 23.2], size=9.5, caption="Коды доступа в таблицах методов", header_fill="E5E7EB", together=True)
    d.p("Для кодов O (организатор) права проверяются по владельцу объекта: организатор работает только со своими данными, администратор — со всеми. "
        "Столбец «Экраны» связывает метод с экранами документа UX (приложение Ж), столбец «Объекты БД» — с таблицами, представлениями и функциями.", size=11)
    k = 0
    for gk, (title, desc) in A.GROUPS.items():
        k += 1
        eps = [e for e in A.EP if e["group"] == gk]
        d.h2(f"Г.{k} {title} ({len(eps)})", pagebreak=False)
        d.p(desc, size=11, after=3, keep=True)
        rows = [[dict(text=str(e["no"]), align="center"), dict(text=e["method"], bold=True, align="center", fill=METHOD_FILL.get(e["method"].split(",")[0].strip())),
                 e["path"], e["summary"], dict(text=e["access"], align="center"), e["screens"], e["db"]] for e in eps]
        d.table(["№", "Метод", "Путь", "Назначение", "Дост.", "Экраны", "Объекты БД"], rows, [1.0, 1.7, 6.6, 8.0, 1.2, 2.5, 5.2], size=8.5,
                align=["c", "c", "l", "l", "c", "l", "l"], caption=f"Методы API: {title.lower()}")
    k += 1
    d.h2(f"Г.{k} Примеры запросов и ответов", pagebreak=True)
    d.p("Примеры показывают форму данных; значения вымышленные. Заголовок Authorization: Bearer … во всех защищённых запросах опущен.", size=11)
    for ep, title, req, resp in A.EXAMPLES:
        d.h3(f"{ep} — {title}", toc=False)
        d.p("Запрос:", size=10, after=1, keep=True)
        d.code(req.split("\n"), size=8.5, compact=True)
        d.p("Ответ:", size=10, after=1, keep=True)
        d.code(resp.split("\n"), size=8.5, compact=True)

    # ================================================================================================ Д
    d.section("portrait")
    d.h1("Приложение Д. Матрица прав доступа", pagebreak=False)
    d.p("Матрица показывает, какие роли выполняют какие операции. Условные обозначения: ● — разрешено; ○ — только со своими данными (свои заказы, свои мероприятия); — — запрещено. "
        "Права хранятся в таблице user_role как JSON-объект «ресурс → действия» и проверяются сервером на каждый запрос (РОЛ-02, РОЛ-03); клиент скрывает недоступные разделы (РОЛ-04). "
        "Роль «Администратор» содержит все права; изменить её права нельзя (РОЛ-06).")
    rows = []
    for grp, ops in A.RBAC:
        rows.append([dict(text=grp, bold=True, span=6, fill="E5E7EB")])
        for op, marks in ops:
            rows.append([op] + [dict(text=m, align="center") for m in marks])
    d.table(["Операция", "Гость", "Пользователь", "Организатор", "Модератор", "Администратор"], rows, [6.0, 1.5, 2.5, 2.5, 2.2, 2.8], size=9, caption="Права ролей", repeat=True)
    d.p("Рисунок D18 документа UX показывает ту же матрицу в виде схемы доступа к разделам меню. Проверка прав выполняется испытанием ПТ-07 (12 защищённых запросов под каждой ролью).", size=11)
    d.spacer(4)
    d.figure(os.path.join(X.UXD, "D18_prava_dostupa.png"), "Права доступа ролей к разделам меню (схема документа UX)", w_cm=14.5, max_h=12)

    # ================================================================================================ Е
    d.section("portrait")
    d.h1("Приложение Е. Машины состояний", pagebreak=False)
    d.p(f"Состояния сущностей хранятся в столбцах типа ENUM, допустимые переходы — в таблице status_transition ({len(T.transitions())} переходов). Триггер fn_check_status_transition отклоняет любое изменение статуса, "
        "пары «из → в» которого нет в таблице (ошибка UA010, ответ API 409). Столбец «Кто» указывает роль, которой разрешён переход; «система» — переход выполняют служебные функции и планировщик.")
    trs = T.transitions()
    for i, (key, title, enum, png) in enumerate(ENTITIES, 1):
        d.h2(f"Е.{i} {title} ({enum})", pagebreak=False)
        d.figure(os.path.join(X.UXD, png), f"Жизненный цикл: {title.lower()}", w_cm=14.0, max_h=6.5)
        rows = []
        for tid, ent, a, b, role, desc in trs:
            if ent != key:
                continue
            rows.append([dict(text=str(tid), align="center"), dict(text=f"{STATUS_RU[key][a]} ({a})"), dict(text=f"{STATUS_RU[key][b]} ({b})"),
                         T.ROLE_NAME.get(role, role) if role else "система", desc])
        d.table(["№", "Из", "В", "Кто", "Описание"], rows, [0.9, 3.5, 3.5, 2.6, 7.0], size=8.5, align=["c", "l", "l", "l", "l"], caption=f"Переходы: {title.lower()}", zebra=True)
