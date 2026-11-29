"""Схемы личных данных: избранное, подписки, уведомления, сохранённые фильтры."""
from datetime import datetime
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from .catalog import EventCard
from .common import Loose

FILTER_SCREENS = ("events", "orders", "users", "audit", "reviews", "org_events")
NOTIFICATION_TYPES = ("new_event", "event_changed", "event_cancelled", "order_paid", "order_expired", "review_moderated", "system")
FILTER_PARAMS_MAX_CHARS = 4000


class FavoriteEventCard(EventCard):
    added_at: datetime = Field(description="Когда мероприятие добавлено в избранное")


class FavoriteOut(BaseModel):
    event_id: int
    is_favorite: bool = True
    added_at: datetime


class SubscriptionIn(BaseModel):
    """Подписка на ровно одну цель: категорию, интерес, площадку или организатора."""
    category_id: Optional[int] = Field(None, ge=1)
    interest_id: Optional[int] = Field(None, ge=1)
    venue_id: Optional[int] = Field(None, ge=1)
    organizer_id: Optional[int] = Field(None, ge=1)
    notify_in_app: bool = Field(True, description="Показывать уведомления в приложении")

    @model_validator(mode="after")
    def _one_target(self) -> "SubscriptionIn":
        targets = [v for v in (self.category_id, self.interest_id, self.venue_id, self.organizer_id) if v is not None]
        if len(targets) != 1:
            raise ValueError("Укажите ровно одну цель подписки: category_id, interest_id, venue_id или organizer_id")
        return self


class SubscriptionPatch(BaseModel):
    is_active: Optional[bool] = Field(None, description="Включить или выключить подписку")
    notify_in_app: Optional[bool] = None

    @model_validator(mode="after")
    def _something(self) -> "SubscriptionPatch":
        if self.is_active is None and self.notify_in_app is None:
            raise ValueError("Передайте is_active или notify_in_app")
        return self


class SubscriptionOut(BaseModel):
    id: int
    target_type: Literal["category", "interest", "venue", "organizer"]
    target_id: int
    target_name: Optional[str] = Field(None, examples=["Концерты"])
    is_active: bool
    notify_in_app: bool
    created_at: datetime


class NotificationOut(Loose):
    id: int
    notification_type: str = Field(examples=["order_paid"])
    title: str = Field(examples=["Заказ A11-000031 оплачен"])
    body: Optional[str] = None
    event_id: Optional[int] = None
    order_id: Optional[int] = None
    is_read: bool
    created_at: datetime
    read_at: Optional[datetime] = None


class UnreadCountOut(BaseModel):
    count: int = Field(examples=[3])


class UpdatedOut(BaseModel):
    updated: int = Field(examples=[3])


class RefreshOut(BaseModel):
    count: int = Field(description="Сколько рекомендаций рассчитано", examples=[34])


class FilterIn(BaseModel):
    name: str = Field(min_length=1, max_length=80, examples=["Концерты на выходные"])
    screen: Literal["events", "orders", "users", "audit", "reviews", "org_events"] = Field(examples=["events"])
    filter_params: Dict[str, Any] = Field(description="Параметры фильтра так, как их принимает список экрана",
                                          examples=[{"category_id": "1", "price_max": 1500}])
    is_default: bool = Field(False, description="Применять при открытии экрана; по умолчанию у экрана один такой фильтр")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Название фильтра не может быть пустым")
        return v

    @field_validator("filter_params")
    @classmethod
    def _params(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        import json

        if len(json.dumps(v, ensure_ascii=False)) > FILTER_PARAMS_MAX_CHARS:
            raise ValueError("Параметры фильтра слишком велики (не более %d знаков)" % FILTER_PARAMS_MAX_CHARS)
        return v


class FilterOut(BaseModel):
    id: int
    name: str
    screen: str
    filter_params: Dict[str, Any]
    is_default: bool
    created_at: datetime
