"""Организатор: мероприятия, типы билетов, корзина, продажи (приложение Г.7, методы 64–79).

Права. Основной доступ определяет роль (организатор и администратор). Пары «ресурс → действие» нужны для ролей, права которых
администратор расширил в БД; для просмотра списка, карточки и корзины выбраны пары «изменять» и «восстанавливать», а не «event.read»:
право «читать мероприятия» есть у каждого пользователя (афиша), и оно не должно открывать кабинет организатора.

Порядок маршрутов важен: путь /organizer/events/trash объявлен раньше путей с {event_id}, иначе слово «trash»
принималось бы за номер мероприятия. Организатор видит и меняет только свои мероприятия, администратор — любые;
чужое мероприятие отдаётся как «не найдено» (404).
"""
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic_core import to_jsonable_python

from ..core import idempotency
from ..core.deps import CurrentUser, guard
from ..core.etag import apply_etag, check_if_match
from ..core.pagination import PageParams, page_params, respond
from ..db.session import run_tx
from ..schemas.common import Page, errs
from ..schemas.organizer import (CancelResult, EventIn, EventOrderItem, EventPatch, OrganizerEventItem, OrganizerEventOut, SalesOut,
                                 TicketTypeIn, TicketTypeOut, TicketTypePatch, TrashItem, TrashResult)
from ..services import organizer, sales, ticket_types

router = APIRouter(prefix="/organizer", tags=["Организатор: мероприятия и продажи"])

_KEY_DOC = ("Ключ идемпотентности (8–128 знаков). Повтор запроса с тем же ключом в течение 24 часов возвращает прежний ответ "
            "с заголовком `Idempotent-Replayed: true` и не создаёт второй черновик")
_IF_MATCH_DOC = ("Версия из заголовка ETag при чтении мероприятия. Если передать и она устарела (мероприятие успели изменить), "
                 "ответ 412 и изменение не применяется")


def _view(user: CurrentUser, event_id: int):
    return lambda c: organizer.event_view(c, user, event_id)


# ---------------------------------------------------------------- 64–65. Список и создание

@router.get("/events", response_model=Page[OrganizerEventItem], summary="Мои мероприятия (администратору — все): статус, поиск, период",
            responses=errs(401, 403, 422))
def list_events(
    status: Optional[str] = Query(None, description="draft, published, cancelled или finished; можно несколько через запятую"),
    q: Optional[str] = Query(None, max_length=100, description="Поиск по названию мероприятия, названию площадки или номеру мероприятия"),
    date_from: Optional[str] = Query(None, description="Начало мероприятия не раньше: ГГГГ-ММ-ДД или момент ISO 8601"),
    date_to: Optional[str] = Query(None, description="Начало мероприятия не позже: ГГГГ-ММ-ДД (включая весь день) или момент ISO 8601"),
    category_id: Optional[int] = Query(None, ge=1),
    venue_id: Optional[int] = Query(None, ge=1),
    organizer_id: Optional[int] = Query(None, ge=1, description="Только для администратора: мероприятия одного организатора"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("O", "event", "update")),
):
    """Новые мероприятия первыми. В каждой строке — продажи (проданные, в резерве, остаток, выручка) и флаги `actions`:
    что можно сделать с мероприятием сейчас. Удалённые мероприятия лежат в корзине (`GET /organizer/events/trash`).
    Сортировка: `created_at`, `updated_at`, `start_at`, `title`, `status`, `revenue`, `tickets_sold`."""
    return respond(run_tx(lambda c: organizer.events_page(c, user, params, status, q, date_from, date_to, category_id, venue_id, organizer_id),
                          readonly=True), params)


@router.post("/events", response_model=OrganizerEventOut, status_code=201, summary="Создать мероприятие (черновик) с типами билетов и интересами",
             responses=errs(401, 403, 409, 422))
def create_event(body: EventIn, idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key", description=_KEY_DOC),
                 user: CurrentUser = Depends(guard("O", "event", "create"))):
    """Мероприятие создаётся черновиком — публикуют его отдельным методом. Проверки: название 5–120 символов, описание от 20,
    возраст 0/6/12/16/18, начало в будущем, окончание позже начала и не дольше 14 суток, сумма билетов не больше
    вместимости площадки. Все найденные ошибки возвращаются списком `errors` (поле и сообщение). Заголовок ETag —
    версия для последующего изменения."""
    key = idempotency.valid_key(idempotency_key)
    fp = idempotency.fingerprint("event:create", body.model_dump_json())

    def action():
        def work(c):
            return organizer.event_view(c, user, organizer.create_event(c, user, body))
        view = run_tx(work, user_id=user.id, ip=user.ip)
        return 201, to_jsonable_python(OrganizerEventOut.model_validate(view)), {"Location": "/api/v1/organizer/events/%d" % view["id"], "ETag": view["etag"]}

    status, payload, headers = idempotency.execute(user.id, "organizer:event:create", key, fp, action)
    return JSONResponse(payload, status_code=status, headers=headers)


# ---------------------------------------------------------------- 72. Корзина (до путей с {event_id})

@router.get("/events/trash", response_model=Page[TrashItem], summary="Корзина: срок до очистки", responses=errs(401, 403, 422))
def list_trash(
    q: Optional[str] = Query(None, max_length=100, description="Поиск по названию"),
    organizer_id: Optional[int] = Query(None, ge=1, description="Только для администратора"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("O", "event", "restore")),
):
    """Удалённые мероприятия хранятся `trash_keep_days` суток (30 по умолчанию), затем очищаются автоматически — если по ним
    нет заказов и отзывов. У мероприятия с заказами или отзывами срока очистки нет (`purge_at` = null): оно остаётся в корзине
    до окончательного решения администратора. Сортировка: `deleted_at`, `title`, `start_at`."""
    return respond(run_tx(lambda c: organizer.trash_page(c, user, params, q, organizer_id), readonly=True), params)


# ---------------------------------------------------------------- 66–68. Карточка, правка, удаление

@router.get("/events/{event_id}", response_model=OrganizerEventOut, summary="Мероприятие для редактирования", responses=errs(401, 403, 404))
def get_event(event_id: int, request: Request, response: Response, user: CurrentUser = Depends(guard("O", "event", "update"))):
    """Поля, площадка, интересы, типы билетов с продажами, допустимые действия (`actions`) и причины, мешающие публикации
    (`publish_blockers`). Ответ содержит ETag — версию для `If-Match` при изменении."""
    view = run_tx(_view(user, event_id), readonly=True)
    apply_etag(request, response, view["etag"])
    return view


@router.patch("/events/{event_id}", response_model=OrganizerEventOut, summary="Изменить мероприятие (с проверкой версии If-Match)",
              responses=errs(401, 403, 404, 409, 412, 422))
def patch_event(event_id: int, body: EventPatch, request: Request, response: Response,
                if_match: Optional[str] = Header(None, alias="If-Match", description=_IF_MATCH_DOC),
                user: CurrentUser = Depends(guard("O", "event", "update"))):
    """Передаются только изменяемые поля. Менять можно черновик и опубликованное мероприятие; отменённое, завершённое и
    находящееся в корзине — нельзя (409), мероприятия внешних источников организаторам недоступны (403). Если у
    опубликованного мероприятия изменились начало, окончание или площадка, покупатели с новыми и оплаченными заказами
    получают уведомление. Новое начало должно быть в будущем; смена площадки проверяет вместимость."""
    def work(c):
        organizer.update_event(c, user, event_id, body, lambda etag: check_if_match(request, etag))
        return organizer.event_view(c, user, event_id)

    view = run_tx(work, user_id=user.id, ip=user.ip)
    response.headers["ETag"] = view["etag"]
    return view


@router.delete("/events/{event_id}", response_model=TrashResult, summary="Переместить в корзину (мягкое удаление)", responses=errs(401, 403, 404, 409))
def delete_event(event_id: int, user: CurrentUser = Depends(guard("O", "event", "delete"))):
    """Мероприятие уходит в корзину и пропадает из афиши; его можно восстановить. Пока есть новые или оплаченные заказы, удалить
    нельзя (409, код UA050): сначала отмените мероприятие. Повторное удаление уже удалённого ничего не меняет."""
    return run_tx(lambda c: organizer.delete_event(c, user, event_id), user_id=user.id, ip=user.ip)


# ---------------------------------------------------------------- 69–71. Публикация, снятие, отмена

@router.post("/events/{event_id}/publish", response_model=OrganizerEventOut, summary="Опубликовать: draft → published, уведомления подписчикам",
             responses=errs(401, 403, 404, 409, 422))
def publish_event(event_id: int, response: Response, user: CurrentUser = Depends(guard("O", "event", "publish"))):
    """Площадка должна быть готова (UA005), поля проходят проверку заново (начало могло оказаться в прошлом). Подписчики
    категории, интересов, площадки и организатора получают уведомления — это делает триггер БД. Повторный вызов для уже
    опубликованного мероприятия ничего не меняет и подписчикам второй раз не пишет."""
    def work(c):
        organizer.publish_event(c, user, event_id)
        return organizer.event_view(c, user, event_id)

    view = run_tx(work, user_id=user.id, ip=user.ip)
    response.headers["ETag"] = view["etag"]
    return view


@router.post("/events/{event_id}/unpublish", response_model=OrganizerEventOut, summary="Снять с публикации: published → draft (нет активных заказов)",
             responses=errs(401, 403, 404, 409))
def unpublish_event(event_id: int, response: Response, user: CurrentUser = Depends(guard("O", "event", "publish"))):
    """Допускается, только если нет новых и оплаченных заказов — иначе 409 с кодом UA050 и подсказкой отменить мероприятие."""
    def work(c):
        organizer.unpublish_event(c, user, event_id)
        return organizer.event_view(c, user, event_id)

    view = run_tx(work, user_id=user.id, ip=user.ip)
    response.headers["ETag"] = view["etag"]
    return view


@router.post("/events/{event_id}/cancel", response_model=CancelResult, summary="Отменить: возврат всех заказов и уведомления покупателей",
             responses=errs(401, 403, 404, 409))
def cancel_event(event_id: int, user: CurrentUser = Depends(guard("O", "event", "cancel"))):
    """Одной транзакцией: новые заказы отменяются, оплаченные возвращаются (без проверки срока возврата), билеты аннулируются,
    остатки возвращаются, покупатели получают уведомления. Всё это выполняет триггер БД; в ответе — итоги. Отменить можно
    черновик и опубликованное мероприятие; завершённое — нельзя (UA010). Повторный вызов ничего не меняет."""
    def work(c):
        result = organizer.cancel_event(c, user, event_id)
        result["event"] = organizer.event_view(c, user, event_id)
        return result

    return run_tx(work, user_id=user.id, ip=user.ip)


# ---------------------------------------------------------------- 73–74. Восстановление и окончательное удаление

@router.post("/events/{event_id}/restore", response_model=OrganizerEventOut, summary="Восстановить из корзины", responses=errs(401, 403, 404))
def restore_event(event_id: int, response: Response, user: CurrentUser = Depends(guard("O", "event", "restore"))):
    """Мероприятие возвращается с тем статусом, который был при удалении. Для мероприятия не из корзины ничего не меняет."""
    def work(c):
        organizer.restore_event(c, user, event_id)
        return organizer.event_view(c, user, event_id)

    view = run_tx(work, user_id=user.id, ip=user.ip)
    response.headers["ETag"] = view["etag"]
    return view


@router.delete("/events/{event_id}/purge", status_code=204, summary="Удалить навсегда (если нет заказов и отзывов)",
               responses=errs(401, 403, 404, 409))
def purge_event(event_id: int, user: CurrentUser = Depends(guard("A", "event", "purge"))):
    """Только администратор, только мероприятие из корзины и только без заказов и отзывов (БП-16). Иначе 409: код
    `event_not_in_trash` или `has_references` с числом заказов и отзывов в поле `references`. Операция необратима."""
    run_tx(lambda c: organizer.purge_event(c, user, event_id), user_id=user.id, ip=user.ip)
    return Response(status_code=204)


# ---------------------------------------------------------------- 75–77. Типы билетов

@router.post("/events/{event_id}/ticket-types", response_model=TicketTypeOut, status_code=201, summary="Добавить тип билета",
             responses=errs(401, 403, 404, 409, 422))
def add_ticket_type(event_id: int, body: TicketTypeIn, user: CurrentUser = Depends(guard("O", "ticket_type", "create"))):
    """Название типа уникально в пределах мероприятия; сумма билетов в продаже не больше вместимости площадки; конец
    продаж позже начала. Тип добавляется к черновику или опубликованному мероприятию."""
    def work(c):
        return ticket_types.get(c, ticket_types.add(c, user, event_id, body))

    return JSONResponse(to_jsonable_python(TicketTypeOut.model_validate(run_tx(work, user_id=user.id, ip=user.ip))), status_code=201)


@router.patch("/ticket-types/{type_id}", response_model=TicketTypeOut,
              summary="Изменить тип билета (количество нельзя сделать меньше проданного)", responses=errs(401, 403, 404, 409, 422))
def patch_ticket_type(type_id: int, body: TicketTypePatch, user: CurrentUser = Depends(guard("O", "ticket_type", "update"))):
    """Общее количество нельзя сделать меньше числа проданных и зарезервированных билетов (БП-13); остаток меняется на ту же
    величину. Новая цена действует для новых заказов: в уже созданных заказах цена зафиксирована. Тип можно отключить
    (`is_active` = false) — продажа прекратится, купленные билеты останутся."""
    def work(c):
        ticket_types.update(c, user, type_id, body)
        return ticket_types.get(c, type_id)

    return run_tx(work, user_id=user.id, ip=user.ip)


@router.delete("/ticket-types/{type_id}", status_code=204, summary="Удалить тип билета без продаж", responses=errs(401, 403, 404, 409))
def delete_ticket_type(type_id: int, user: CurrentUser = Depends(guard("O", "ticket_type", "delete"))):
    """Тип, на который есть хотя бы один заказ (в любом статусе), удалить нельзя: 409 с кодом `ticket_type_has_sales`. Вместо
    удаления его отключают."""
    run_tx(lambda c: ticket_types.delete(c, user, type_id), user_id=user.id, ip=user.ip)
    return Response(status_code=204)


# ---------------------------------------------------------------- 78–79. Продажи

@router.get("/events/{event_id}/sales", response_model=SalesOut, summary="Продажи: выручка, проданные билеты, остатки по типам",
            responses=errs(401, 403, 404))
def event_sales(event_id: int, user: CurrentUser = Depends(guard("O", "sales", "read"))):
    """Итоги и разбивка по типам билетов: продано, в резерве, остаток, выручка, доля проданного. Выручка — по оплаченным и
    завершённым заказам, возвраты в неё не входят. Данные считаются по единому снимку БД, поэтому итоги совпадают со строками."""
    return run_tx(lambda c: sales.sales(c, user, event_id), readonly=True, isolation="REPEATABLE READ")


@router.get("/events/{event_id}/orders", response_model=Page[EventOrderItem],
            summary="Оплаченные заказы мероприятия (данные покупателя маскируются)", responses=errs(401, 403, 404, 422))
def event_orders(
    event_id: int,
    status: Optional[str] = Query(None, description="paid, completed или refunded; можно несколько через запятую. По умолчанию — paid и completed"),
    ticket_type_id: Optional[int] = Query(None, ge=1, description="Заказы, в которых есть этот тип билета"),
    date_from: Optional[str] = Query(None, description="Оплачен не раньше: ГГГГ-ММ-ДД или момент ISO 8601"),
    date_to: Optional[str] = Query(None, description="Оплачен не позже: ГГГГ-ММ-ДД (включая весь день) или момент ISO 8601"),
    number: Optional[str] = Query(None, max_length=20, description="Часть номера заказа"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("O", "sales", "read")),
):
    """Покупатель показан в маске: имя («Иван П.»), адрес электронной почты («i***@example.com») и телефон («+7********67»).
    Сортировка: `paid_at` (по умолчанию — недавние первыми), `created_at`, `total_amount`, `order_number`."""
    return respond(run_tx(lambda c: sales.event_orders(c, user, event_id, params, status, ticket_type_id, date_from, date_to, number), readonly=True),
                   params)
