"""Схемы ответов каталога: главная страница, мероприятия, типы билетов, отзывы, погода, площадки, геокодирование."""
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from .common import Loose, Money


class CategoryTile(Loose):
    id: int
    name: str = Field(examples=["Концерты"])
    slug: str = Field(examples=["concert"])
    events_count: int = Field(0, description="Опубликованных мероприятий в категории", examples=[18])


class InterestBrief(Loose):
    id: int
    name: str = Field(examples=["Джаз"])
    slug: Optional[str] = Field(None, examples=["jazz"])


class EventCard(Loose):
    """Карточка мероприятия в списках каталога."""
    model_config = ConfigDict(extra="allow", from_attributes=True, json_schema_extra={"example": {
        "id": 8, "title": "Вечер джаза в «Эрмитаже»", "start_at": "2026-11-21T19:00:00+03:00", "end_at": "2026-11-21T22:00:00+03:00",
        "age_limit": 12, "image_url": None, "status": "published", "rating_avg": 4.6, "rating_count": 23, "views_count": 412,
        "category_id": 1, "category_name": "Концерты", "category_slug": "concert", "venue_id": 3,
        "venue_name": "Клуб «Эрмитаж»", "venue_address": "ул. Каретный Ряд, 3", "city_id": 1, "city_name": "Москва",
        "price_min": "800.00", "price_max": "2500.00", "tickets_available": 120, "source_url": None, "source_code": None,
        "source_name": None, "is_favorite": False}})
    id: int
    title: str
    start_at: datetime
    end_at: datetime
    age_limit: int = Field(description="Возрастное ограничение, лет", examples=[12])
    image_url: Optional[str] = None
    status: str = Field(description="draft, published, finished или cancelled", examples=["published"])
    rating_avg: Optional[float] = Field(None, description="Средняя оценка одобренных отзывов", examples=[4.6])
    rating_count: int = 0
    views_count: int = 0
    category_id: int
    category_name: str
    category_slug: Optional[str] = None
    venue_id: int
    venue_name: str
    venue_address: str
    city_id: int
    city_name: str
    price_min: Optional[Money] = Field(None, description="Минимальная цена активных типов билетов")
    price_max: Optional[Money] = None
    tickets_available: int = Field(0, description="Сумма остатков активных типов билетов")
    source_url: Optional[str] = Field(None, description="Страница мероприятия у внешнего источника")
    source_code: Optional[str] = Field(None, description="Код внешнего источника (kudago), пусто — свои мероприятия")
    source_name: Optional[str] = None
    is_favorite: bool = Field(False, description="Для гостя всегда false")


class RecommendationCard(EventCard):
    recommendation_id: int
    score: float = Field(description="Балл рекомендации", examples=[48.5])
    reason: Dict[str, Any] = Field(default_factory=dict, description="Сигналы, по которым мероприятие рекомендовано")
    reason_text: str = Field("", examples=["Вас интересует: Джаз; высокий рейтинг"])
    generated_at: Optional[datetime] = None


class VenueBrief(Loose):
    id: int
    name: str
    address: str
    city_id: int
    city_name: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    capacity: Optional[int] = None
    phone: Optional[str] = None
    website_url: Optional[str] = None
    is_ready: Optional[bool] = None


class VenueOut(VenueBrief):
    """Площадка в списке: вычисляемый рейтинг (по одобренным отзывам её мероприятий) и число ближайших мероприятий."""
    description: Optional[str] = None
    rating_avg: Optional[float] = None
    rating_count: int = 0
    events_count: int = Field(0, description="Опубликованных мероприятий, которые ещё не закончились")


class OrganizerBrief(BaseModel):
    id: int
    name: str = Field(examples=["Анна Соколова"])


class ReviewsSummary(BaseModel):
    rating_avg: Optional[float] = Field(None, examples=[4.6])
    rating_count: int = Field(0, examples=[23])
    distribution: Dict[str, int] = Field(default_factory=dict, description="Число отзывов по оценкам 1–5",
                                         examples=[{"1": 0, "2": 1, "3": 2, "4": 7, "5": 13}])


class SourceInfo(BaseModel):
    code: str = Field(examples=["kudago"])
    name: str = Field(examples=["KudaGo"])
    url: Optional[str] = Field(None, description="Страница мероприятия у источника")
    synced_at: Optional[datetime] = Field(None, description="Время последней попытки синхронизации источника (не время получения события)")
    fetched_at: Optional[datetime] = Field(None, description="Время получения ответа поставщика для данных события; null если неизвестно")
    stale: Optional[bool] = Field(None, description="true: попытка обновления области события не удалась; false: событие заново получено; null: неизвестно")


class EventDetail(EventCard):
    """Карточка мероприятия: описание, площадка с координатами для карты, организатор, интересы, сводка по отзывам."""
    description: Optional[str] = None
    published_at: Optional[datetime] = None
    organizer: Optional[OrganizerBrief] = None
    venue: VenueBrief
    interests: List[InterestBrief] = Field(default_factory=list)
    reviews: ReviewsSummary
    source: Optional[SourceInfo] = Field(None, description="Для мероприятий внешних источников")
    can_buy: bool = Field(False, description="Есть ли типы билетов, доступные к покупке прямо сейчас")


class HomeOut(BaseModel):
    city_id: Optional[int] = Field(None, description="Город, по которому собрана страница (если задан)")
    upcoming: List[EventCard] = Field(description="Ближайшие мероприятия")
    popular: List[EventCard] = Field(description="Популярные по числу просмотров")
    recommendations: List[RecommendationCard] = Field(description="Рекомендации; для гостя пусто")
    recommendations_available: bool = Field(description="false для гостя: клиент показывает приглашение войти")
    recommendations_hint: Optional[str] = Field(None, examples=["Войдите, чтобы видеть рекомендации"])
    categories: List[CategoryTile] = Field(description="Плитки категорий с числом мероприятий")
    collections: List["Collection"] = Field(description="Подборки по самым насыщенным категориям")
    popular_venues: List[VenueOut] = Field(description="Площадки с наибольшим числом ближайших мероприятий")


class Collection(BaseModel):
    category: CategoryTile
    items: List[EventCard]


HomeOut.model_rebuild()


class TicketTypeOut(Loose):
    id: int
    event_id: int
    name: str = Field(examples=["Стандарт"])
    description: Optional[str] = None
    price: Money
    quantity_total: int
    quantity_available: int = Field(description="Свободный остаток с учётом резервов", examples=[120])
    max_per_order: int = Field(examples=[6])
    sales_start_at: Optional[datetime] = None
    sales_end_at: Optional[datetime] = None
    sale_status: str = Field(description="on_sale, not_started, ended или sold_out", examples=["on_sale"])


class TicketTypesOut(BaseModel):
    event_id: int
    max_tickets_per_order: int = Field(description="Предел билетов в одном заказе (настройка max_tickets_per_order)", examples=[10])
    order_reservation_minutes: int = Field(description="На сколько минут резервируются билеты нового заказа", examples=[15])
    items: List[TicketTypeOut]


class ReviewPublic(Loose):
    id: int
    rating: int = Field(ge=1, le=5, examples=[5])
    content: str
    author: str = Field(description="Имя автора в сокращённом виде", examples=["Иван П."])
    is_mine: bool = Field(False, description="Отзыв принадлежит текущему пользователю")
    created_at: datetime
    updated_at: Optional[datetime] = None


class WeatherOut(BaseModel):
    """Прогноз на дату мероприятия. При available = false поля прогноза отсутствуют, причина — в reason и message."""
    available: bool
    event_id: Optional[int] = None
    date: Optional[str] = Field(None, description="Дата мероприятия по времени города", examples=["2026-11-21"])
    temperature_max: Optional[float] = Field(None, examples=[3.5])
    temperature_min: Optional[float] = Field(None, examples=[-1.0])
    precipitation_probability: Optional[int] = Field(None, description="Вероятность осадков, %", examples=[40])
    weather_code: Optional[int] = Field(None, description="Код погоды WMO", examples=[61])
    description: Optional[str] = Field(None, examples=["Слабый дождь"])
    reason: Optional[str] = Field(None, description="past, beyond_horizon, no_data, no_coordinates или source_unavailable")
    message: Optional[str] = None
    source: str = Field("Open-Meteo", examples=["Open-Meteo"])
    source_url: Optional[str] = Field(None, examples=["https://open-meteo.com/"])
    fetched_at: Optional[datetime] = None
    from_cache: Optional[bool] = None
    stale: Optional[bool] = Field(None, description="Ответ из кеша, обновить источник не удалось")


class GeoItem(BaseModel):
    latitude: float = Field(examples=[55.7558])
    longitude: float = Field(examples=[37.6173])
    display_name: Optional[str] = Field(None, examples=["Москва, Россия"])
    type: Optional[str] = None
    importance: Optional[float] = None
    osm_type: Optional[str] = None
    osm_id: Optional[int] = None


class GeoOut(BaseModel):
    query: str
    items: List[GeoItem]
    attribution: str = Field("© OpenStreetMap contributors", description="Подпись источника: показывать рядом с результатом")
    from_cache: bool = False
    stale: bool = False
