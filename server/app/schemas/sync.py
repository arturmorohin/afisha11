"""Схемы синхронизации (приложение Г.12–Г.13, методы 122–127 администратора и 136–138 клиента; требования ОФЛ-01…ОФЛ-08, БП-32).

Клиент хранит изменения, сделанные без связи, в очереди и отправляет их пачкой. Одна операция — это «что изменили» (тип
сущности, действие, содержимое) и «когда» (`client_updated_at` — время на компьютере клиента). Содержимое — то же тело, что у
обычного REST-метода для этой сущности, поэтому правила проверки полей одни и те же, онлайн и офлайн:

| сущность        | insert                              | update                                   | delete                      |
|-----------------|-------------------------------------|------------------------------------------|-----------------------------|
| `favorite`      | `{"event_id": 8}`                   | —                                        | `{"event_id": 8}`           |
| `subscription`  | `{"category_id": 3}` (одна цель)    | `entity_id` + `{"is_active": false}`     | `entity_id`                 |
| `recommendation`| —                                   | —                                        | `{"event_id": 8}` (скрыть)  |
| `user_interest` | `{"interest_id": 3, "weight": 4}`   | то же                                    | `{"interest_id": 3}`        |
| `profile`       | —                                   | поля профиля (кроме e-mail)              | —                           |
| `review`        | `{"event_id": 8, "rating": 5, "content": "…"}` | `entity_id` + `{"rating", "content"}` | `entity_id`        |
| `event`         | тело `POST /organizer/events`       | `entity_id` + тело `PATCH …/events/{id}` | `entity_id` (в корзину)     |
| `venue`, `interest`, `category`, `city` | тело `POST /dictionaries/{имя}` | `entity_id` + тело `PATCH` | `entity_id` |

Две группы сущностей ведут себя по-разному (ОФЛ-06):

* личные данные (избранное, подписки, интересы, профиль, скрытые рекомендации) — побеждает последнее изменение по времени клиента,
  конфликтов не бывает: более старая операция, пришедшая позже новой, не меняет данные;
* общие данные (мероприятия, справочники, отзывы) — если объект на сервере изменён позже `client_updated_at`, операция не
  применяется и получает статус «конфликт»; решение принимает администратор (метод 125).
"""
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .catalog import EventCard
from .common import Loose, Page
from .personal import SubscriptionOut

ENTITY_TYPES = ("event", "venue", "interest", "category", "city", "favorite", "subscription", "recommendation", "review", "profile",
                "user_interest")
PERSONAL = ("favorite", "subscription", "recommendation", "profile", "user_interest")
SHARED = ("event", "venue", "interest", "category", "city", "review")
OPERATIONS = ("insert", "update", "delete")
STATUSES = ("pending", "applied", "conflict", "failed", "discarded")
OPEN_STATUSES = ("pending", "conflict", "failed")
RESOLUTIONS = ("server_wins", "client_wins")

MAX_OPERATIONS = 200                    # операций в одной пачке
MAX_PAYLOAD_BYTES = 64 * 1024           # размер содержимого одной операции в JSON
MAX_CLOCK_SKEW_SEC = 300                # допустимое «опережение» часов клиента

EntityType = Literal["event", "venue", "interest", "category", "city", "favorite", "subscription", "recommendation", "review",
                     "profile", "user_interest"]
Operation = Literal["insert", "update", "delete"]


def aware(moment: datetime) -> datetime:
    """Время без часового пояса понимается как UTC (сервер хранит время с поясом)."""
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


# ---------------------------------------------------------------- приём очереди (метод 136)

class PushOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_uuid: UUID = Field(description="Идентификатор операции, созданный клиентом. Повторная отправка той же операции безопасна: "
                                          "возвращается прежний результат, изменение не применяется второй раз")
    entity_type: EntityType = Field(description="Тип сущности: " + ", ".join(ENTITY_TYPES))
    operation: Operation = Field(description="Действие: insert, update или delete")
    entity_id: Optional[int] = Field(None, ge=1, description="Номер объекта на сервере — для update и delete; для insert не нужен")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Содержимое изменения (см. таблицу в описании метода)")
    client_updated_at: datetime = Field(description="Время изменения на компьютере клиента. Дата без часового пояса понимается как UTC")

    @field_validator("client_updated_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return aware(value)

    @field_validator("payload")
    @classmethod
    def _size(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        if len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ValueError("Содержимое операции больше %d КБ" % (MAX_PAYLOAD_BYTES // 1024))
        return value


class PushIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: Optional[str] = Field(None, max_length=64, description="Имя или идентификатор устройства (для администратора)",
                                     examples=["WS-ARTUR-01"])
    operations: List[PushOperation] = Field(min_length=1, max_length=MAX_OPERATIONS,
                                            description="Операции в порядке, в котором их сделал пользователь (до %d)" % MAX_OPERATIONS)

    @field_validator("operations")
    @classmethod
    def _unique(cls, items: List[PushOperation]) -> List[PushOperation]:
        """Ошибка привязана к полю operations (а не к модели в целом), чтобы клиент увидел, где искать. Размер всей пачки
        ограничивает общий предел размера запроса (2 МБ, промежуточный слой), поэтому отдельной проверки здесь нет."""
        seen = set()
        for position, item in enumerate(items):
            if item.client_uuid in seen:
                raise ValueError("Идентификатор операции повторяется в одной пачке (позиция %d)" % position)
            seen.add(item.client_uuid)
        return items


class PushResult(BaseModel):
    client_uuid: UUID
    operation_id: Optional[int] = Field(None, description="Номер записи в очереди на сервере; пусто, если операция не принята")
    status: Literal["applied", "conflict", "failed", "pending", "discarded"] = Field(
        description="applied — применена; conflict — объект на сервере изменён другим пользователем позже, решает администратор; "
                    "failed — отклонена (причина в message); pending — принята и ждёт обработки; discarded — администратор "
                    "оставил версию сервера (при повторной отправке той же операции)")
    entity_id: Optional[int] = Field(None, description="Номер объекта на сервере (для созданного — новый)")
    message: Optional[str] = Field(None, description="Причина отказа или конфликта; для применённой операции — пометка, если изменение "
                                                     "ничего не поменяло (например, объект уже был в нужном состоянии)")
    duplicate: bool = Field(False, description="Операция с таким client_uuid уже была принята раньше; возвращён прежний результат")


class PushSummary(BaseModel):
    applied: int = 0
    conflict: int = 0
    failed: int = 0
    pending: int = 0
    discarded: int = 0
    duplicates: int = Field(0, description="Сколько операций пришло повторно (они входят и в счётчики статусов)")


class PushOut(BaseModel):
    results: List[PushResult] = Field(description="Результат по каждой операции, в том же порядке, что в запросе")
    summary: PushSummary
    server_time: datetime = Field(description="Время сервера: клиент может использовать его как метку для следующего pull")


# ---------------------------------------------------------------- изменения сервера (метод 137)

class PullFavorite(BaseModel):
    event_id: int
    added_at: datetime


class PullInterest(BaseModel):
    interest_id: int
    weight: int = Field(description="Степень интереса, 1–5")


class PullCategory(BaseModel):
    id: int
    name: str
    slug: str
    external_slug: Optional[str] = None
    description: Optional[str] = None
    sort_order: int = 0


class PullCity(BaseModel):
    id: int
    name: str
    slug: str
    country_code: str
    timezone: str
    latitude: Optional[Decimal] = None
    longitude: Optional[Decimal] = None
    is_active: bool = True


class PullDirectoryInterest(BaseModel):
    id: int
    category_id: int
    name: str
    slug: str


class PullVenue(BaseModel):
    id: int
    city_id: int
    name: str
    address: str
    latitude: Optional[Decimal] = None
    longitude: Optional[Decimal] = None
    capacity: Optional[int] = None
    phone: Optional[str] = None
    website_url: Optional[str] = None
    is_ready: bool = False
    updated_at: datetime


class PullDirectories(BaseModel):
    """Справочники. Категории, города и интересы приходят списком целиком, если хоть одна запись изменилась после метки
    (их единицы и десятки, так надёжно учитываются и удаления); площадок много, поэтому приходят только изменившиеся."""
    categories: Optional[List[PullCategory]] = Field(None, description="Полный список; пусто — не менялись")
    cities: Optional[List[PullCity]] = Field(None, description="Полный список; пусто — не менялись")
    interests: Optional[List[PullDirectoryInterest]] = Field(None, description="Полный список; пусто — не менялись")
    venues: List[PullVenue] = Field(default_factory=list, description="Площадки, изменившиеся после метки (при полной загрузке — все)")
    venues_truncated: bool = Field(False, description="Площадок больше предела выдачи: остальные берите методом GET /dictionaries/venues")
    removed_venue_ids: List[int] = Field(default_factory=list, description="Площадки, удалённые после метки")


class PullEvent(EventCard):
    updated_at: datetime = Field(description="Когда мероприятие менялось в последний раз")


class PullOut(BaseModel):
    server_time: datetime = Field(description="Время сервера в момент запроса")
    next_since: datetime = Field(description="Метка для следующего запроса: время сервера минус запас в 30 секунд, чтобы не потерять "
                                             "изменения, зафиксированные в момент запроса; повторно пришедшие безвредны")
    full: bool = Field(description="Полная загрузка (метки нет или она старше 30 суток): локальные копии афиши заменяются целиком, "
                                   "а не дополняются")
    events: List[PullEvent] = Field(description="Мероприятия, изменившиеся после метки (при полной загрузке — предстоящие и избранные)")
    page: int
    pages: int
    total: int = Field(description="Всего мероприятий в выдаче (по всем страницам)")
    removed_event_ids: List[int] = Field(default_factory=list, description="Мероприятия, ушедшие из афиши после метки (в корзине или "
                                                                          "сняты с публикации); только на первой странице")
    favorites: Optional[List[PullFavorite]] = Field(None, description="Избранное — полный набор; только на первой странице")
    subscriptions: Optional[List[SubscriptionOut]] = Field(None, description="Подписки — полный набор; только на первой странице")
    interests: Optional[List[PullInterest]] = Field(None, description="Интересы с весами — полный набор; только на первой странице")
    hidden_event_ids: Optional[List[int]] = Field(None, description="Скрытые рекомендации; только на первой странице")
    directories: Optional[PullDirectories] = Field(None, description="Справочники; только на первой странице")


# ---------------------------------------------------------------- очередь (методы 123, 138)

class OperationOut(Loose):
    id: int
    client_uuid: UUID
    device_id: Optional[str] = None
    entity_type: str
    entity_id: Optional[int] = None
    operation: str
    payload: Dict[str, Any]
    client_updated_at: datetime
    status: str
    conflict_resolution: Optional[str] = Field(None, description="server_wins — оставлена версия сервера; client_wins — применена версия клиента")
    error_message: Optional[str] = Field(None, description="Описание ошибки или конфликта; у применённой операции — пометка, если "
                                                           "она ничего не изменила (объект уже в нужном состоянии, есть более новое изменение)")
    received_at: datetime
    processed_at: Optional[datetime] = None


class QueueTotals(BaseModel):
    pending: int = 0
    conflict: int = 0
    failed: int = 0


class OperationsPage(Page[OperationOut]):
    counts: QueueTotals = Field(description="Сколько операций пользователя ждёт обработки, в конфликте и с ошибкой (по всем страницам)")


class AuthorRef(BaseModel):
    id: int
    login: str
    full_name: str


class ServerState(BaseModel):
    """Текущее состояние объекта на сервере — чтобы администратор видел, с чем конфликтует операция."""
    exists: bool = Field(description="Объект есть на сервере и не удалён")
    changed_at: Optional[datetime] = Field(None, description="Когда объект менялся на сервере в последний раз")
    changed_by: Optional[str] = Field(None, description="Логин того, кто менял последним (пусто — система или неизвестно)")
    summary: Optional[str] = Field(None, description="Название объекта")
    values: Optional[Dict[str, Any]] = Field(None, description="Основные поля объекта на сервере — для сравнения с версией клиента")


class AdminOperationOut(OperationOut):
    author: AuthorRef
    server: Optional[ServerState] = Field(None, description="Для операций в конфликте или с ошибкой: текущее состояние объекта на сервере")
    actions: List[Literal["resolve", "retry", "discard"]] = Field(description="Что можно сделать с операцией сейчас")


class ResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution: Literal["server_wins", "client_wins"] = Field(
        description="server_wins — оставить версию сервера (операция отбрасывается); client_wins — применить версию клиента")
    comment: Optional[str] = Field(None, max_length=500, description="Пояснение для автора операции (попадёт в уведомление)")

    @field_validator("comment")
    @classmethod
    def _clean(cls, value: Optional[str]) -> Optional[str]:
        return value.strip() or None if value is not None else None


# ---------------------------------------------------------------- состояние и запуск (методы 122, 124)

class QueueState(BaseModel):
    pending: int
    conflict: int
    failed: int
    applied_24h: int
    discarded_24h: int
    oldest_open_at: Optional[datetime] = Field(None, description="Самая давняя операция, требующая внимания")


class SyncSourceState(BaseModel):
    id: int
    code: str
    name: str
    is_enabled: bool
    auto_sync_enabled: bool
    sync_interval_min: int
    last_sync_at: Optional[datetime] = None
    last_status: str
    next_sync_at: Optional[datetime] = None
    supports_sync: bool = Field(description="Для источника есть загрузчик мероприятий (сейчас — KudaGo); у остальных источников обновляется только кеш")
    running: bool = Field(description="Загрузка из этого источника выполняется прямо сейчас")


class SyncStatusOut(BaseModel):
    queue: QueueState
    last_queue_activity_at: Optional[datetime] = Field(None, description="Когда в последний раз обрабатывалась операция клиента")
    last_sync: Optional[Dict[str, Any]] = Field(None, description="Последняя синхронизация с внешним источником: источник, время, результат")
    sources: List[SyncSourceState]
    runs: List[Dict[str, Any]] = Field(description="Последние загрузки из внешних источников (текущая — первой)")


class SyncRunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field("kudago", pattern=r"^[a-z][a-z0-9_]{1,29}$", description="Код источника; загрузчик есть у KudaGo")
    mode: Literal["incremental", "full"] = Field("incremental", description="incremental — только изменения с прошлой загрузки; full — всё за период")
    cities: Optional[List[str]] = Field(None, max_length=20, description="Коды городов KudaGo (msk, spb, kzn…); по умолчанию — города из справочника")
    days: Optional[int] = Field(None, ge=1, le=365, description="Глубина загрузки в днях вперёд")
    max_pages: Optional[int] = Field(None, ge=1, le=50, description="Не больше страниц ответа на город (защита от «бесконечной» загрузки)")

    @field_validator("cities")
    @classmethod
    def _cities(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        if value is None:
            return None
        cleaned = [c.strip().lower() for c in value]
        for code in cleaned:
            if not code or len(code) > 30 or not all(ch.isalnum() or ch in "-_" for ch in code):
                raise ValueError("Код города: латинские буквы, цифры, «-» и «_», до 30 знаков")
        return sorted(set(cleaned)) or None
