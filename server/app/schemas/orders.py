"""Схемы заказов и билетов (приложение Г.5): создание, оплата, возврат, электронные билеты, проход по билету."""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from .common import Money

ORDER_STATUSES = ("new", "paid", "completed", "cancelled", "refunded")
TICKET_STATUSES = ("valid", "used", "cancelled")
PAYMENT_METHODS = ("card", "sbp", "wallet")
TOKEN_PATTERN = r"^tok_[A-Za-z0-9_]{2,60}$"


class OrderItemIn(BaseModel):
    ticket_type_id: int = Field(description="Тип билета из GET /events/{id}/ticket-types", examples=[14])
    quantity: int = Field(description="Сколько билетов этого типа: от 1 до max_per_order типа (не более 20). Проверяется "
                                      "сервером: нарушение — 422 с кодом UA004", examples=[2])


class OrderIn(BaseModel):
    """Состав заказа. Все типы должны относиться к одному мероприятию; одинаковые типы суммируются."""
    items: List[OrderItemIn] = Field(description="Позиции заказа; пустой список — 422 с кодом UA009")


class PayIn(BaseModel):
    """Оплата через шлюз-заглушку. Данные карты на сервер не передаются — только токен шлюза."""
    method: Literal["card", "sbp", "wallet"] = Field("card", description="Способ оплаты")
    gateway_token: str = Field(pattern=TOKEN_PATTERN, description=(
        "Токен шлюза. Заглушка: `tok_test_ok` — платёж проходит; токен, оканчивающийся на `_declined` или `_fail` "
        "(например `tok_test_declined`, он соответствует тестовой карте 4000 0000 0000 0002), — отказ (402); "
        "оканчивающийся на `_unavailable` — шлюз недоступен (503)"), examples=["tok_test_ok"])


class ScanIn(BaseModel):
    ticket_code: str = Field(description="Код билета (16 шестнадцатеричных знаков) из QR-кода", examples=["3F9A0C1B7D22E4A8"])

    @field_validator("ticket_code")
    @classmethod
    def _code(cls, v: str) -> str:
        v = v.strip().upper()
        if not (8 <= len(v) <= 32) or not v.isalnum():
            raise ValueError("Код билета: от 8 до 32 латинских букв и цифр")
        return v


class EventBrief(BaseModel):
    """Краткие сведения о мероприятии для заказов и билетов."""
    id: int
    title: str = Field(examples=["Вечер джаза"])
    start_at: datetime
    end_at: datetime
    status: str = Field(description="Статус мероприятия", examples=["published"])
    image_url: Optional[str] = None
    age_limit: int = Field(examples=[12])
    venue_id: int
    venue_name: str = Field(examples=["Дом культуры «Орбита»"])
    venue_address: str
    city_name: str = Field(examples=["Москва"])


class OrderItemOut(BaseModel):
    id: int
    ticket_type_id: int
    ticket_type_name: str = Field(examples=["Стандарт"])
    quantity: int
    unit_price: Money = Field(description="Цена одного билета на момент создания заказа")
    line_total: Money


class OrderTicket(BaseModel):
    id: int
    ticket_code: str = Field(examples=["3F9A0C1B7D22E4A8"])
    status: Literal["valid", "used", "cancelled"]
    ticket_type_name: str
    holder_name: Optional[str] = None
    seat_label: Optional[str] = None


class OrderOut(BaseModel):
    id: int
    order_number: str = Field(examples=["A11-100031"])
    status: Literal["new", "paid", "completed", "cancelled", "refunded"]
    total_amount: Money
    payment_method: Optional[str] = None
    created_at: datetime
    expires_at: Optional[datetime] = Field(None, description="До какого времени действует резерв билетов")
    seconds_left: Optional[int] = Field(None, description="Остаток резерва в секундах; только у заказа «new»")
    paid_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    cancel_reason: Optional[str] = Field(None, description="user, reservation_expired или event_cancelled")
    tickets_count: int
    refund_amount: Optional[Money] = Field(None, description="Сумма возврата; у заказа «refunded»")
    refund_until: Optional[datetime] = Field(None, description="До какого времени возможен возврат; у оплаченного заказа")
    actions: List[Literal["pay", "cancel", "refund"]] = Field(description="Допустимые сейчас действия")
    event: EventBrief
    items: List[OrderItemOut]
    tickets: Optional[List[OrderTicket]] = Field(None, description="Выпущенные билеты; в списке заказов не возвращаются")


class TicketOut(BaseModel):
    id: int
    ticket_code: str = Field(examples=["3F9A0C1B7D22E4A8"])
    status: Literal["valid", "used", "cancelled"]
    holder_name: Optional[str] = None
    seat_label: Optional[str] = None
    issued_at: datetime
    used_at: Optional[datetime] = None
    order_id: int
    order_number: str
    ticket_type_id: int
    ticket_type_name: str
    unit_price: Money
    event: EventBrief


class ScanOut(TicketOut):
    scanned_at: datetime = Field(description="Время отметки прохода")
