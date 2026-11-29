"""Заказы и билеты (приложение Г.5, методы 50–56) и проход по билету организатором (метод 57)."""
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse
from pydantic_core import to_jsonable_python

from ..core import idempotency
from ..core.deps import CurrentUser, guard
from ..core.pagination import PageParams, page_params, respond
from ..db.session import run_tx
from ..schemas.common import Page, Problem, errs
from ..schemas.orders import OrderIn, OrderOut, PayIn, ScanIn, ScanOut, TicketOut
from ..services import orders

router = APIRouter(tags=["Заказы и билеты"])
organizer_router = APIRouter(prefix="/organizer", tags=["Организатор: мероприятия и продажи"])

_KEY_DOC = ("Ключ идемпотентности (8–128 знаков). Повтор запроса с тем же ключом в течение 24 часов возвращает прежний "
            "ответ с заголовком `Idempotent-Replayed: true` и не создаёт новый заказ или платёж")
_PAY_ERRORS = {**errs(401, 404, 409, 422), 402: {"model": Problem, "description": "Шлюз отклонил платёж (payment_declined); заказ остаётся новым"},
               503: {"model": Problem, "description": "Шлюз недоступен или оплата отключена"}}


# ---------------------------------------------------------------- 50. Создание заказа

@router.post("/orders", response_model=OrderOut, status_code=201, summary="Создать заказ и зарезервировать билеты",
             responses=errs(401, 403, 404, 409, 422))
def create_order(body: OrderIn, idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key", description=_KEY_DOC),
                 user: CurrentUser = Depends(guard("U", "order", "create"))):
    """Билеты резервируются на `order_reservation_minutes` минут (15 по умолчанию), цена фиксируется в позициях.
    Проверки и коды ошибок: UA009 — пустой заказ или разные мероприятия; UA004 — количество (1…20, не более
    `max_per_order` типа и `max_tickets_per_order` в заказе); UA002 — тип или мероприятие недоступны; UA005 — площадка не
    готова; UA003 — вне периода продаж; UA011 — возрастное ограничение; UA001 — недостаточно билетов."""
    key = idempotency.valid_key(idempotency_key)
    fp = idempotency.fingerprint("create", sorted((i.ticket_type_id, i.quantity) for i in body.items))

    def action(conn):
        order = orders.create_order(conn, user.id, [i.model_dump() for i in body.items])
        return 201, to_jsonable_python(OrderOut.model_validate(order)), {"Location": "/api/v1/orders/%d" % order["id"]}

    status, payload, headers = run_tx(
        lambda c: idempotency.execute_order_creation(c, user.id, key, fp, action) if key else action(c),
        user_id=user.id, ip=user.ip)
    return JSONResponse(payload, status_code=status, headers=headers)


# ---------------------------------------------------------------- 51–52. Мои заказы

@router.get("/orders", response_model=Page[OrderOut], summary="Мои заказы: статус, период, страницы", responses=errs(401, 422))
def list_orders(
    status: Optional[str] = Query(None, description="Статус или несколько через запятую: new, paid, completed, cancelled, refunded"),
    date_from: Optional[str] = Query(None, description="Создан не раньше: ГГГГ-ММ-ДД или момент ISO 8601"),
    date_to: Optional[str] = Query(None, description="Создан не позже: ГГГГ-ММ-ДД (включая весь день) или момент ISO 8601"),
    event_id: Optional[int] = Query(None, ge=1, description="Заказы на мероприятие"),
    number: Optional[str] = Query(None, max_length=20, description="Часть номера заказа"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("U")),
):
    """Новые заказы первыми. Сортировка: `created_at`, `total_amount`, `event_start_at`, `status`. В списке у заказа
    есть состав, сумма, остаток резерва и допустимые действия (`actions`); выпущенные билеты — в карточке заказа."""
    return respond(run_tx(lambda c: orders.orders_page(c, user.id, params, status, date_from, date_to, event_id, number), readonly=True), params)


@router.get("/orders/{order_id}", response_model=OrderOut, summary="Заказ: позиции, статус, остаток резерва, билеты", responses=errs(401, 404))
def get_order(order_id: int, user: CurrentUser = Depends(guard("U"))):
    return run_tx(lambda c: orders.get_order(c, user.id, order_id), readonly=True)


# ---------------------------------------------------------------- 53. Оплата

@router.post("/orders/{order_id}/pay", response_model=OrderOut, summary="Оплатить заказ через шлюз-заглушку", responses=_PAY_ERRORS)
def pay_order(order_id: int, body: PayIn, idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key", description=_KEY_DOC),
              user: CurrentUser = Depends(guard("U", "order", "pay"))):
    """Оплатить можно только новый заказ до конца резерва (UA006, UA007). При успехе заказ становится «paid» и для
    каждой единицы выпускается билет с кодом из 16 шестнадцатеричных знаков. Отказ шлюза — 402 `payment_declined`,
    заказ остаётся новым до конца резерва."""
    key = idempotency.valid_key(idempotency_key)
    fp = idempotency.fingerprint("pay", order_id, body.method, body.gateway_token)

    def action(conn):
        order = orders.pay_order(conn, user.id, order_id, body.method, body.gateway_token)
        return 200, to_jsonable_python(OrderOut.model_validate(order)), {}

    # Ответ и платёж фиксируются одной транзакцией. Повтор транзакции отключён:
    # он мог бы повторить вызов шлюза, если тот когда-либо перестанет быть заглушкой.
    status, payload, headers = run_tx(
        lambda c: idempotency.execute_payment(c, user.id, key, fp, action) if key else action(c),
        user_id=user.id, ip=user.ip, retries=0)
    return JSONResponse(payload, status_code=status, headers=headers)


# ---------------------------------------------------------------- 54. Отмена и возврат

@router.post("/orders/{order_id}/cancel", response_model=OrderOut, summary="Отменить новый заказ или вернуть оплаченный",
             responses=errs(401, 404, 409))
def cancel_order(order_id: int, user: CurrentUser = Depends(guard("U", "order", "cancel"))):
    """Новый заказ отменяется в любой момент. Оплаченный возвращается не позднее чем за `refund_deadline_hours` часов
    до начала (иначе UA008), билеты аннулируются. Остатки возвращаются в продажу. Завершённый и закрытый заказ — UA006."""
    return run_tx(lambda c: orders.cancel_order(c, user.id, order_id), user_id=user.id, ip=user.ip)


# ---------------------------------------------------------------- 55–56. Билеты

@router.get("/tickets", response_model=Page[TicketOut], summary="Мои билеты: действующие, использованные, аннулированные",
            responses=errs(401, 422))
def list_tickets(
    status: Optional[str] = Query(None, description="valid, used или cancelled; можно несколько через запятую"),
    event_id: Optional[int] = Query(None, ge=1, description="Билеты на мероприятие"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("U")),
):
    """Действующие билеты — ближайшие по дате первыми, остальные — недавние первыми. Сортировка: `event_start_at`,
    `issued_at`, `status`."""
    return respond(run_tx(lambda c: orders.tickets_page(c, user.id, params, status, event_id), readonly=True), params)


@router.get("/tickets/{ticket_id}", response_model=TicketOut, summary="Электронный билет", responses=errs(401, 404))
def get_ticket(ticket_id: int, user: CurrentUser = Depends(guard("U"))):
    return run_tx(lambda c: orders.get_ticket(c, user.id, ticket_id), readonly=True)


# ---------------------------------------------------------------- 57. Проход по билету

@organizer_router.post("/tickets/scan", response_model=ScanOut, summary="Проход по билету: valid → used",
                       responses=errs(401, 403, 404, 409, 422))
def scan_ticket(body: ScanIn, user: CurrentUser = Depends(guard("O", "ticket", "scan"))):
    """Отмечает проход по коду билета. Организатору доступны билеты только его мероприятий (администратору — любые).
    Повторное сканирование и аннулированный билет — 409 с кодом UA010 и полями `ticket_status`, `used_at`."""
    return run_tx(lambda c: orders.scan_ticket(c, user, body.ticket_code), user_id=user.id, ip=user.ip)
