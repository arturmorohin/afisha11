"""Схемы отзывов и модерации (приложение Г.6)."""
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from .orders import EventBrief

REVIEW_STATUSES = ("pending", "approved", "rejected")
REASON_MIN = 5
REASON_MAX = 200


class ReviewIn(BaseModel):
    """Свой отзыв о мероприятии: оценка и текст. Правка уже опубликованного или отклонённого отзыва возвращает его на модерацию."""
    rating: int = Field(ge=1, le=5, description="Оценка от 1 до 5", examples=[5])
    content: str = Field(min_length=20, max_length=1000, description="Текст отзыва: от 20 до 1000 знаков",
                         examples=["Отличный вечер: звук, площадка и организация на высоте, обязательно придём снова."])

    @field_validator("content", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


class ReviewOut(BaseModel):
    id: int
    event_id: int
    rating: int = Field(examples=[5])
    content: str
    status: Literal["pending", "approved", "rejected"] = Field(description="Статус модерации")
    reject_reason: Optional[str] = Field(None, description="Причина отклонения; только у отклонённого отзыва")
    moderated_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    event: EventBrief


class DecisionIn(BaseModel):
    decision: Literal["approved", "rejected"] = Field(description="Решение модератора")
    reason: Optional[str] = Field(None, max_length=REASON_MAX, description="Причина отклонения (от %d знаков): без неё автор не поймёт, "
                                                                          "что исправить. При одобрении не используется" % REASON_MIN)

    @field_validator("reason", mode="before")
    @classmethod
    def _strip(cls, v):
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v


class ReviewAuthor(BaseModel):
    id: int
    login: str
    full_name: str


class QueueEvent(BaseModel):
    id: int
    title: str
    start_at: datetime
    status: str


class QueueItem(BaseModel):
    id: int
    rating: int
    content: str
    status: Literal["pending", "approved", "rejected"]
    reject_reason: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    moderated_at: Optional[datetime] = None
    moderator_name: Optional[str] = Field(None, description="Кто принял решение")
    author: ReviewAuthor
    event: QueueEvent


class AuthorStats(BaseModel):
    registered_at: datetime
    reviews_total: int
    reviews_approved: int
    reviews_rejected: int
    reviews_pending: int


class PurchaseInfo(BaseModel):
    verified: bool = Field(description="У автора есть оплаченный заказ на это мероприятие")
    orders: int
    tickets: int


class ModerationEvent(EventBrief):
    rating_avg: Optional[float] = Field(None, description="Рейтинг мероприятия по одобренным отзывам", examples=[4.6])
    rating_count: int = 0


class ModerationDetail(BaseModel):
    id: int
    rating: int
    content: str
    status: Literal["pending", "approved", "rejected"]
    reject_reason: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    moderated_at: Optional[datetime] = None
    moderator_name: Optional[str] = None
    author: ReviewAuthor
    author_stats: AuthorStats
    purchase: PurchaseInfo
    event: ModerationEvent
    allowed_decisions: list = Field(description="Какие решения допустимы сейчас (approved, rejected)")
