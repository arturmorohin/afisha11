"""Схемы блока «Организатор» (приложение Г.7, методы 64–79): мероприятия, типы билетов, корзина, продажи.

Разделение проверок. Модели ниже проверяют каждое поле по отдельности (длина, диапазон, допустимые значения) и
возвращают сразу все найденные ошибки полей. Связи между полями — порядок дат, длительность, вместимость площадки,
существование категории и площадки — проверяет служба: при частичном изменении (PATCH) ей нужны текущие значения из БД,
которых у модели нет.
"""
from datetime import datetime
from decimal import Decimal
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from .common import FieldError, Money

AGE_LIMITS = (0, 6, 12, 16, 18)
EVENT_STATUSES = ("draft", "published", "cancelled", "finished")
ORDER_LIST_STATUSES = ("paid", "completed", "refunded")

TITLE_MIN, TITLE_MAX = 5, 120
DESCRIPTION_MIN, DESCRIPTION_MAX = 20, 5000
IMAGE_URL_MAX = 500
MAX_DURATION_DAYS = 14
MAX_INTERESTS = 10
MAX_TICKET_TYPES = 20
TYPE_NAME_MIN, TYPE_NAME_MAX = 2, 100
TYPE_DESCRIPTION_MAX = 255
PRICE_MAX = Decimal("1000000")
QUANTITY_MAX = 100000

TITLE_MESSAGE = "Название — от 5 до 120 символов"
TITLE_RAW_MESSAGE = "Название — не длиннее 200 символов до удаления пробелов"
DESCRIPTION_MESSAGE = "Опишите мероприятие подробнее (от 20 символов)"
AGE_MESSAGE = "Возрастное ограничение: 0, 6, 12, 16 или 18"
IMAGE_MESSAGE = "Ссылка на изображение должна начинаться с http:// или https:// (до 500 символов)"
TYPE_NAME_MESSAGE = "Название типа билета — от 2 до 100 символов"

# Зафиксированный набор для измерения локального текста: совпадает с fn_event_strip V018.
EVENT_EDGE_WHITESPACE = ("\t\n\v\f\r\x1c\x1d\x1e\x1f "
                         "\u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
                         "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000")


def event_strip(value: str) -> str:
    return value.strip(EVENT_EDGE_WHITESPACE)


def _text_rule(message: str, low: int, high: int, *, event_text: bool = False, max_input: int = None):
    """Проверка длины строки с точным текстом сообщения из таблицы И.1; пробелы по краям отбрасываются."""
    def rule(value):
        if isinstance(value, str):
            if max_input is not None and len(value) > max_input:
                raise ValueError(TITLE_RAW_MESSAGE)
            value = event_strip(value) if event_text else value.strip()
            if not low <= len(value) <= high:
                raise ValueError(message)
        return value
    return rule


def _age_rule(value):
    if isinstance(value, bool) or value not in AGE_LIMITS:
        raise ValueError(AGE_MESSAGE)
    return value


def _image_rule(value):
    """Пустая строка означает «нет изображения»; иначе нужна ссылка http(s) не длиннее 500 знаков."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
        if len(value) > IMAGE_URL_MAX or not value.lower().startswith(("http://", "https://")) or " " in value:
            raise ValueError(IMAGE_MESSAGE)
    return value


def _optional_text(value):
    if isinstance(value, str):
        return value.strip() or None
    return value


def _interest_rule(value):
    if isinstance(value, list):
        ids = []
        for item in value:
            if item not in ids:
                ids.append(item)
        value = ids
    return value


# ---------------------------------------------------------------- типы билетов

class TicketTypeIn(BaseModel):
    """Тип билета: название, цена, количество, ограничение на заказ и период продаж."""
    name: str = Field(min_length=TYPE_NAME_MIN, max_length=TYPE_NAME_MAX, description="Название, уникальное в пределах мероприятия", examples=["Стандарт"])
    description: Optional[str] = Field(None, max_length=TYPE_DESCRIPTION_MAX, description="Пояснение для покупателя", examples=["Место в партере"])
    price: Decimal = Field(ge=0, le=PRICE_MAX, decimal_places=2, description="Цена одного билета, ₽: от 0 (бесплатный) до 1 000 000", examples=["1500.00"])
    quantity_total: int = Field(ge=1, le=QUANTITY_MAX, description="Сколько билетов этого типа в продаже", examples=[100])
    max_per_order: int = Field(6, ge=1, le=20, description="Сколько билетов этого типа можно взять в одном заказе (1–20)")
    sales_start_at: Optional[datetime] = Field(None, description="Начало продаж; без часового пояса — время города площадки. Пусто — продажа идёт сразу")
    sales_end_at: Optional[datetime] = Field(None, description="Окончание продаж; должно быть позже начала. Пусто — до конца мероприятия")
    is_active: bool = Field(True, description="Тип участвует в продаже; отключённый тип не продаётся, но уже купленные билеты остаются")

    _v_name = field_validator("name", mode="before")(_text_rule(TYPE_NAME_MESSAGE, TYPE_NAME_MIN, TYPE_NAME_MAX))
    _v_description = field_validator("description", mode="before")(_optional_text)


class TicketTypePatch(BaseModel):
    """Частичное изменение типа билета: передаются только изменяемые поля."""
    name: str = Field(None, min_length=TYPE_NAME_MIN, max_length=TYPE_NAME_MAX)
    description: Optional[str] = Field(None, max_length=TYPE_DESCRIPTION_MAX, description="Пустая строка или null очищают пояснение")
    price: Decimal = Field(None, ge=0, le=PRICE_MAX, decimal_places=2, description="Новая цена действует для новых заказов; цена в уже созданных заказах не меняется")
    quantity_total: int = Field(None, ge=1, le=QUANTITY_MAX, description="Новое общее количество; не меньше проданных и зарезервированных билетов (БП-13)")
    max_per_order: int = Field(None, ge=1, le=20)
    sales_start_at: Optional[datetime] = Field(None, description="null снимает ограничение начала продаж")
    sales_end_at: Optional[datetime] = Field(None, description="null снимает ограничение окончания продаж")
    is_active: bool = None

    _v_name = field_validator("name", mode="before")(_text_rule(TYPE_NAME_MESSAGE, TYPE_NAME_MIN, TYPE_NAME_MAX))
    _v_description = field_validator("description", mode="before")(_optional_text)

    @model_validator(mode="after")
    def _something(self) -> "TicketTypePatch":
        if not self.model_fields_set:
            raise ValueError("Передайте хотя бы одно изменяемое поле")
        return self


class TicketTypeOut(BaseModel):
    id: int
    event_id: int
    name: str
    description: Optional[str] = None
    price: Money
    quantity_total: int
    quantity_available: int = Field(description="Остаток: не зарезервированные и не проданные билеты")
    sold: int = Field(description="Продано: билеты в оплаченных и завершённых заказах")
    reserved: int = Field(description="В резерве: билеты в новых заказах, ожидающих оплаты")
    max_per_order: int
    sales_start_at: Optional[datetime] = None
    sales_end_at: Optional[datetime] = None
    is_active: bool
    orders_count: int = Field(description="Сколько заказов (любого статуса) ссылаются на этот тип")
    can_delete: bool = Field(description="Тип можно удалить: на него нет ни одного заказа (МЕР-02)")
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------- мероприятие

class EventIn(BaseModel):
    """Новое мероприятие. Создаётся как черновик; типы билетов и интересы можно передать сразу."""
    title: str = Field(min_length=TITLE_MIN, max_length=TITLE_MAX, description="Название: исходная длина до 200; без краевых пробелов — 5–120 символов", json_schema_extra={"maxLength": 200}, examples=["Вечер джаза в «Орбите»"])
    description: str = Field(min_length=DESCRIPTION_MIN, max_length=DESCRIPTION_MAX, description="Описание: не короче 20 символов",
                             examples=["Живой концерт джазового квартета: классика и авторские композиции, два отделения."])
    category_id: int = Field(ge=1, description="Категория из справочника (GET /dictionaries)", examples=[2])
    venue_id: int = Field(ge=1, description="Площадка из справочника; вместимость ограничивает число билетов", examples=[5])
    start_at: datetime = Field(description="Начало; без часового пояса — время города площадки. У черновика — в будущем", examples=["2026-12-20T19:00:00+03:00"])
    end_at: datetime = Field(description="Окончание: позже начала, не позднее чем через 14 суток", examples=["2026-12-20T22:00:00+03:00"])
    age_limit: int = Field(0, description="Возрастное ограничение: 0, 6, 12, 16 или 18", examples=[12])
    image_url: Optional[str] = Field(None, description="Ссылка на афишу (http/https, до 500 символов)")
    interest_ids: List[int] = Field(default_factory=list, max_length=MAX_INTERESTS, description="Интересы мероприятия (до 10) — по ним строятся рекомендации и рассылка подписчикам")
    ticket_types: List[TicketTypeIn] = Field(default_factory=list, max_length=MAX_TICKET_TYPES, description="Типы билетов; можно добавить позже методом POST /organizer/events/{id}/ticket-types")

    _v_title = field_validator("title", mode="before")(_text_rule(TITLE_MESSAGE, TITLE_MIN, TITLE_MAX, event_text=True, max_input=200))
    _v_description = field_validator("description", mode="before")(_text_rule(DESCRIPTION_MESSAGE, DESCRIPTION_MIN, DESCRIPTION_MAX, event_text=True))
    _v_age = field_validator("age_limit", mode="before")(_age_rule)
    _v_image = field_validator("image_url", mode="before")(_image_rule)
    _v_interests = field_validator("interest_ids", mode="before")(_interest_rule)


class EventPatch(BaseModel):
    """Частичное изменение мероприятия: передаются только изменяемые поля. Статус меняют методы публикации, снятия с
    публикации и отмены. Список `interest_ids`, если передан, заменяет прежний целиком."""
    title: str = Field(None, min_length=TITLE_MIN, max_length=TITLE_MAX, description="Исходная длина до 200, без краевых пробелов — 5–120", json_schema_extra={"maxLength": 200})
    description: str = Field(None, min_length=DESCRIPTION_MIN, max_length=DESCRIPTION_MAX)
    category_id: int = Field(None, ge=1)
    venue_id: int = Field(None, ge=1, description="При смене площадки проверяется вместимость; покупатели получают уведомление")
    start_at: datetime = Field(None, description="Новое начало должно быть в будущем; покупатели получают уведомление")
    end_at: datetime = Field(None, description="Покупатели получают уведомление об изменении")
    age_limit: int = Field(None)
    image_url: Optional[str] = Field(None, description="null или пустая строка убирают афишу")
    interest_ids: List[int] = Field(None, max_length=MAX_INTERESTS)

    _v_title = field_validator("title", mode="before")(_text_rule(TITLE_MESSAGE, TITLE_MIN, TITLE_MAX, event_text=True, max_input=200))
    _v_description = field_validator("description", mode="before")(_text_rule(DESCRIPTION_MESSAGE, DESCRIPTION_MIN, DESCRIPTION_MAX, event_text=True))
    _v_age = field_validator("age_limit", mode="before")(_age_rule)
    _v_image = field_validator("image_url", mode="before")(_image_rule)
    _v_interests = field_validator("interest_ids", mode="before")(_interest_rule)

    @model_validator(mode="after")
    def _something(self) -> "EventPatch":
        if not self.model_fields_set:
            raise ValueError("Передайте хотя бы одно изменяемое поле")
        return self


class VenueBrief(BaseModel):
    id: int
    name: str
    address: str
    city_id: int
    city_name: str
    capacity: Optional[int] = Field(None, description="Вместимость; null — не ограничена")
    is_ready: bool = Field(description="Площадка готова к проведению мероприятий; без этого публикация и продажа билетов невозможны")


class InterestBrief(BaseModel):
    id: int
    name: str


class EventActions(BaseModel):
    """Какие действия доступны сейчас — клиент показывает только их (сервер всё равно проверяет каждое)."""
    can_edit: bool
    can_publish: bool
    can_unpublish: bool = Field(description="Только пока нет новых и оплаченных заказов (БП-15)")
    can_cancel: bool
    can_delete: bool = Field(description="Переместить в корзину можно, пока нет новых и оплаченных заказов (БП-15)")
    can_restore: bool
    can_purge: bool = Field(description="Только администратор и только для мероприятия в корзине без заказов и отзывов")


class OrganizerEventItem(BaseModel):
    id: int
    title: str
    status: Literal["draft", "published", "cancelled", "finished"]
    start_at: datetime
    end_at: datetime
    age_limit: int
    image_url: Optional[str] = None
    category_id: int
    category_name: str
    venue_id: int
    venue_name: str
    city_name: str
    organizer_id: Optional[int] = None
    organizer_name: Optional[str] = None
    published_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    ticket_types_count: int = Field(description="Всего типов билетов")
    tickets_total: int = Field(description="Билетов в продаже: сумма количества по активным типам")
    tickets_available: int = Field(description="Осталось в продаже по активным типам")
    tickets_sold: int = Field(description="Продано: оплаченные и завершённые заказы")
    tickets_reserved: int = Field(description="В резерве: новые заказы, ожидающие оплаты")
    orders_paid: int = Field(description="Оплаченных и завершённых заказов")
    active_orders: int = Field(description="Новых и оплаченных заказов — пока они есть, мероприятие нельзя снять с публикации или удалить")
    revenue: Money = Field(description="Выручка по оплаченным и завершённым заказам; возвраты не входят")
    rating_avg: Optional[float] = None
    rating_count: int = 0
    views_count: int = 0
    is_external: bool = Field(description="Загружено из внешнего источника: организаторам недоступно для правки (БП-18)")
    actions: EventActions


class OrganizerEventOut(OrganizerEventItem):
    """Мероприятие для редактирования. Заголовок ETag и поле `etag` — версия: передайте её в If-Match при PATCH."""
    description: Optional[str] = None
    source_url: Optional[str] = None
    venue: VenueBrief
    interest_ids: List[int]
    interests: List[InterestBrief]
    ticket_types: List[TicketTypeOut]
    orders_total: int = Field(description="Заказов любого статуса")
    reviews_count: int = Field(description="Отзывов, включая удалённые автором и на модерации")
    deleted_at: Optional[datetime] = None
    deleted_by: Optional[int] = None
    publish_blockers: List[FieldError] = Field(description="Что мешает публикации сейчас (для черновика); пусто — можно публиковать")
    etag: str = Field(description="Версия содержимого: передаётся в If-Match при изменении")


class CancelResult(BaseModel):
    """Итог отмены: что сделали триггеры БД с заказами этого мероприятия."""
    event: OrganizerEventOut
    orders_cancelled: int = Field(description="Новые заказы, отменённые без списания денег")
    orders_refunded: int = Field(description="Оплаченные заказы, по которым оформлен возврат")
    refund_amount: Money = Field(description="Сумма возвратов")
    tickets_voided: int = Field(description="Билетов аннулировано")


class TrashResult(BaseModel):
    id: int
    deleted_at: datetime
    purge_at: Optional[datetime] = Field(None, description="Когда мероприятие будет удалено окончательно; null — не будет: есть заказы или отзывы")
    keep_days: int = Field(description="Срок хранения в корзине, суток (параметр trash_keep_days)")


class TrashItem(BaseModel):
    id: int
    title: str
    status: Literal["draft", "published", "cancelled", "finished"] = Field(description="Статус на момент удаления")
    start_at: datetime
    end_at: datetime
    venue_name: str
    city_name: str
    organizer_id: Optional[int] = None
    organizer_name: Optional[str] = None
    deleted_at: datetime
    deleted_by: Optional[int] = None
    deleted_by_name: Optional[str] = None
    purge_at: Optional[datetime] = Field(None, description="Срок окончательного удаления; null — есть заказы или отзывы, автоочистка не коснётся")
    days_left: Optional[int] = Field(None, description="Сколько суток осталось до автоочистки (округление вверх)")
    orders_count: int
    reviews_count: int
    can_restore: bool
    can_purge: bool = Field(description="Окончательное удаление доступно администратору, если нет заказов и отзывов")


# ---------------------------------------------------------------- продажи и заказы

class SalesEvent(BaseModel):
    id: int
    title: str
    status: Literal["draft", "published", "cancelled", "finished"]
    start_at: datetime
    end_at: datetime


class SalesByType(BaseModel):
    ticket_type_id: int
    name: str
    price: Money
    is_active: bool
    quantity_total: int
    sold: int
    reserved: int
    available: int
    revenue: Money
    sold_percent: float = Field(description="Доля проданных билетов от общего количества типа, %", examples=[42.5])


class SalesTotals(BaseModel):
    revenue: Money = Field(description="Выручка: оплаченные и завершённые заказы")
    tickets_sold: int
    tickets_reserved: int
    tickets_available: int = Field(description="Остаток по активным типам")
    tickets_total: int = Field(description="Всего по активным типам")
    orders_paid: int
    orders_reserved: int = Field(description="Новые заказы в резерве")
    orders_refunded: int
    refund_amount: Money = Field(description="Сумма возвратов")
    avg_check: Money = Field(description="Средний чек оплаченных заказов")


class SalesOut(BaseModel):
    event: SalesEvent
    totals: SalesTotals
    by_type: List[SalesByType]


class OrderLine(BaseModel):
    ticket_type_id: int
    ticket_type_name: str
    quantity: int
    unit_price: Money
    line_total: Money


class MaskedBuyer(BaseModel):
    """Данные покупателя маскируются: организатору хватает, чтобы узнать покупателя при обращении, но не для рассылок."""
    name: str = Field(examples=["Иван П."])
    email: str = Field(examples=["i***@example.com"])
    phone: Optional[str] = Field(None, examples=["+7*******45"])


class EventOrderItem(BaseModel):
    id: int
    order_number: str
    status: Literal["paid", "completed", "refunded"]
    total_amount: Money
    tickets_count: int
    created_at: datetime
    paid_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    items: List[OrderLine]
    buyer: MaskedBuyer
