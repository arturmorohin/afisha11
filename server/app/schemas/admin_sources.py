"""Схемы внешних источников и кеша API (приложение Г.10, методы 111–121; экраны F36, F37; требования АДМ-04, АДМ-05, ВНЕ-04…ВНЕ-10).

Диапазоны значений совпадают с CHECK-ограничениями таблицы api_source (таймаут 1–120 с, повторов 0–10, частота больше нуля…): так
ошибка приходит как понятное сообщение по конкретному полю, а не как общая ошибка БД. Кроме них действуют два правила, которых
в БД нет, потому что они защищают сервер от самого администратора:

* адрес источника (`base_url`) не должен вести во внутреннюю сеть. Сервер сам ходит по этому адресу (проверка подключения,
  обновление кеша), и без правила форма «Добавить источник» стала бы способом опросить внутренние службы (SSRF, OWASP A10);
* ключ и User-Agent не могут содержать управляющих символов (перевод строки в заголовке — внедрение заголовков).
"""
import ipaddress
import re
import socket
from datetime import datetime
from typing import List, Literal, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .common import Loose, strip_or_none

AUTH_TYPES = ("none", "api_key", "oauth2")
CACHE_STATUSES = ("fresh", "stale", "invalidated", "error")
CODE_PATTERN = r"^[a-z][a-z0-9_]{1,29}$"

MAX_TTL_SEC = 365 * 24 * 3600
MAX_SYNC_INTERVAL_MIN = 365 * 24 * 60
MAX_RETRY_DELAY_MS = 60_000

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_PATH_OK = re.compile(r"^[A-Za-z0-9._~!$&'()*+,;=:@/%-]{0,200}$")
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".intranet", ".corp", ".home")


def _as_ip(host: str) -> Optional[ipaddress._BaseAddress]:
    """Адрес из имени сервера или None, если это обычное имя. Кроме записи «127.0.0.1» понимаются и старые формы IPv4 («127.1»,
    «2130706433», «0x7f.0.0.1», «0177.0.0.1»): модуль ipaddress их не принимает, а разрешатель адресов системы принимает, и
    без этого шага проверку можно было бы обойти такой записью."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def _is_internal(host: str) -> bool:
    host = host.strip("[]").lower().rstrip(".")
    if host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return True
    address = _as_ip(host)
    if address is None:
        return False                  # обычное имя: оно может вести куда угодно, но проверять DNS при вводе нельзя (ответ меняется)
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped                # ::ffff:127.0.0.1 — это тот же 127.0.0.1
    # не «глобальный» — значит частный, служебный, петля, link-local, общий адресный диапазон провайдеров (100.64.0.0/10), документация
    return not address.is_global or address.is_multicast


def check_base_url(value: str) -> str:
    """Базовый адрес API: http или https, без логина, параметров и фрагмента, не во внутреннюю сеть. Хвостовые «/» отбрасываются."""
    value = value.strip()
    if not value or _CONTROL.search(value) or " " in value:
        raise ValueError("Адрес должен быть без пробелов и управляющих символов")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https"):
        raise ValueError("Адрес должен начинаться с http:// или https://")
    try:
        parts.port                       # обращение к свойству разбирает порт и выбрасывает ValueError, если он некорректен
    except ValueError:
        raise ValueError("Некорректный порт в адресе") from None
    host = parts.hostname
    if not host:
        raise ValueError("В адресе не указан сервер")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Логин и пароль в адресе не допускаются: ключ задаётся отдельным полем")
    if parts.query or parts.fragment:
        raise ValueError("В базовом адресе не должно быть параметров запроса и фрагмента")
    if _is_internal(host):
        raise ValueError("Адрес внутренней сети не допускается: сервер обращается к источнику сам")
    return value.rstrip("/")


def check_docs_url(value: str) -> str:
    value = value.strip()
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or " " in value or _CONTROL.search(value):
        raise ValueError("Ссылка на документацию должна начинаться с http:// или https://")
    return value


def check_no_control(value: str, what: str) -> str:
    if _CONTROL.search(value):
        raise ValueError("%s не должен содержать управляющих символов и переводов строки" % what)
    return value


class _SourceFields(BaseModel):
    """Поля с общими проверками для создания и изменения."""

    @field_validator("name", check_fields=False)
    @classmethod
    def _name(cls, value: Optional[str]) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError("Название не может быть пустым")
        return check_no_control(value, "Название")

    @field_validator("base_url", check_fields=False)
    @classmethod
    def _base_url(cls, value: str) -> str:
        return check_base_url(value)

    @field_validator("docs_url", check_fields=False)
    @classmethod
    def _docs_url(cls, value: Optional[str]) -> Optional[str]:
        value = strip_or_none(value)
        return check_docs_url(value) if value else None

    @field_validator("user_agent", check_fields=False)
    @classmethod
    def _user_agent(cls, value: Optional[str]) -> Optional[str]:
        value = strip_or_none(value)
        return check_no_control(value, "User-Agent") if value else None

    @field_validator("api_key", check_fields=False)
    @classmethod
    def _api_key(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not value.strip():
            raise ValueError("Ключ не может состоять из одних пробелов")
        return check_no_control(value.strip(), "Ключ")

    @field_validator("rate_limit_per_sec", check_fields=False)
    @classmethod
    def _rate(cls, value: float) -> float:
        value = round(float(value), 2)
        if value < 0.01:
            raise ValueError("Частота запросов — не меньше 0,01 в секунду")
        return value


class SourceCreate(_SourceFields):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=CODE_PATTERN, description="Уникальный код: латиница, цифры и «_», от 2 до 30 символов; потом не меняется",
                      examples=["ticketmaster"])
    name: str = Field(max_length=100, examples=["Ticketmaster"])
    base_url: str = Field(max_length=255, examples=["https://app.ticketmaster.com/discovery/v2"])
    auth_type: Literal["none", "api_key", "oauth2"] = Field("none", description="Способ аутентификации; для api_key и oauth2 нужен ключ")
    api_key: Optional[str] = Field(None, max_length=500, description="Ключ: только записывается (шифруется), в ответах не возвращается")
    user_agent: Optional[str] = Field(None, max_length=200, examples=["Afisha11/0.4 (учебный проект)"])
    timeout_sec: int = Field(10, ge=1, le=120, description="Таймаут запроса, секунд")
    retry_count: int = Field(3, ge=0, le=10, description="Повторов при ответах 429, 5xx и сетевых ошибках")
    retry_delay_ms: int = Field(500, ge=0, le=MAX_RETRY_DELAY_MS, description="Пауза перед первым повтором, мс (дальше растёт вдвое)")
    rate_limit_per_sec: float = Field(1, le=999.99, description="Запросов в секунду к источнику")
    cache_ttl_sec: int = Field(3600, ge=0, le=MAX_TTL_SEC, description="Срок жизни записи кеша, секунд; 0 — не кешировать")
    auto_sync_enabled: bool = Field(False, description="Планировщик обновляет данные источника сам")
    sync_interval_min: int = Field(360, ge=1, le=MAX_SYNC_INTERVAL_MIN, description="Интервал автообновления, минут")
    docs_url: Optional[str] = Field(None, max_length=255)
    is_enabled: bool = True


class SourcePatch(_SourceFields):
    """Изменяются только переданные поля. Код источника не меняется (на него ссылаются адаптеры); ключ передаётся только для замены,
    `api_key: null` удаляет его (допустимо при `auth_type: none`)."""
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, max_length=100)
    base_url: Optional[str] = Field(None, max_length=255)
    auth_type: Optional[Literal["none", "api_key", "oauth2"]] = None
    api_key: Optional[str] = Field(None, max_length=500)
    user_agent: Optional[str] = Field(None, max_length=200)
    timeout_sec: Optional[int] = Field(None, ge=1, le=120)
    retry_count: Optional[int] = Field(None, ge=0, le=10)
    retry_delay_ms: Optional[int] = Field(None, ge=0, le=MAX_RETRY_DELAY_MS)
    rate_limit_per_sec: Optional[float] = Field(None, le=999.99)
    cache_ttl_sec: Optional[int] = Field(None, ge=0, le=MAX_TTL_SEC)
    auto_sync_enabled: Optional[bool] = None
    sync_interval_min: Optional[int] = Field(None, ge=1, le=MAX_SYNC_INTERVAL_MIN)
    docs_url: Optional[str] = Field(None, max_length=255)
    is_enabled: Optional[bool] = None

    @field_validator("name", "base_url", "auth_type", "timeout_sec", "retry_count", "retry_delay_ms", "rate_limit_per_sec",
                     "cache_ttl_sec", "auto_sync_enabled", "sync_interval_min", "is_enabled", mode="before")
    @classmethod
    def _not_null(cls, value):
        """Поля, которые в БД обязательны, нельзя «очистить» значением null: молчаливый пропуск скрыл бы ошибку клиента. Проверка стоит
        до остальных, потому что те ожидают значение, а не null."""
        if value is None:
            raise ValueError("Поле не может быть пустым")
        return value


class ProbeIn(BaseModel):
    """Необязательное тело проверки подключения: путь для пробного запроса. Без него у известных источников используется свой
    лёгкий запрос, у остальных — базовый адрес."""
    model_config = ConfigDict(extra="forbid")
    path: Optional[str] = Field(None, max_length=200, description="Путь относительно базового адреса", examples=["status.php"])

    @field_validator("path")
    @classmethod
    def _path(cls, value: Optional[str]) -> Optional[str]:
        value = strip_or_none(value)
        if value is None:
            return None
        if "://" in value or value.startswith("//") or ".." in value.split("/") or not _PATH_OK.match(value):
            raise ValueError("Путь — относительный, без адреса сервера и «..»")
        return value


# ---------------------------------------------------------------- ответы

class SourceCacheStats(BaseModel):
    entries: int = 0
    size_bytes: int = 0
    fresh: int = 0
    stale: int = 0
    invalidated: int = 0
    error: int = 0


class SourceTraffic(BaseModel):
    requests: int = Field(0, description="Записей журнала за последние 24 часа: обращения к источнику (повтор — отдельное обращение) "
                                         "и ответы, отданные из кеша")
    errors: int = Field(0, description="Из них неудачных обращений к источнику (нет ответа, код 4xx/5xx)")
    from_cache: int = Field(0, description="Из них ответов из кеша")
    avg_ms: Optional[int] = Field(None, description="Среднее время ответа источника по удачным обращениям, мс")


class LastRequest(BaseModel):
    at: datetime
    http_status: Optional[int] = None
    duration_ms: Optional[int] = None
    from_cache: bool = False
    error: Optional[str] = None


class SourceOut(Loose):
    id: int
    code: str
    name: str
    base_url: str
    auth_type: str
    has_key: bool = Field(description="Ключ задан. Сам ключ не возвращается никогда")
    user_agent: Optional[str] = None
    timeout_sec: int
    retry_count: int
    retry_delay_ms: int
    rate_limit_per_sec: float
    cache_ttl_sec: int
    auto_sync_enabled: bool
    sync_interval_min: int
    last_sync_at: Optional[datetime] = None
    next_sync_at: Optional[datetime] = Field(None, description="Когда планировщик запустит автообновление (если оно включено)")
    last_status: str = Field(description="never, ok или error — исход последнего обращения")
    status: str = Field(description="disabled, never, ok или error: что показывать в плитке источника")
    docs_url: Optional[str] = None
    is_enabled: bool
    supports_sync: bool = Field(description="Источник умеет загружать мероприятия и площадки (сейчас — KudaGo)")
    created_at: datetime
    updated_at: datetime
    cache: SourceCacheStats
    traffic: SourceTraffic
    last_request: Optional[LastRequest] = None
    etag: str = Field(description="Версия настроек; то же значение приходит в заголовке ETag")


class SourceTestOut(BaseModel):
    ok: bool
    http_status: Optional[int] = Field(None, description="Код ответа; пусто, если ответа не было")
    duration_ms: Optional[int] = Field(None, description="Время ответа, мс")
    error: Optional[str] = None
    url: str = Field(description="Адрес пробного запроса (без ключа)")
    message: str = Field(examples=["Источник отвечает: HTTP 200, 143 мс"])
    checked_at: datetime


class SourceRequestOut(Loose):
    id: int
    created_at: datetime
    request_url: str
    http_method: str
    http_status: Optional[int] = None
    duration_ms: Optional[int] = None
    from_cache: bool
    attempt: int
    error_message: Optional[str] = None
    user_id: Optional[int] = None


class SourceRef(BaseModel):
    id: int
    code: str
    name: str


class CacheEntryOut(Loose):
    id: int
    source: SourceRef
    request_url: str
    status: Literal["fresh", "stale", "invalidated", "error"] = Field(
        description="fresh — действует; stale — срок вышел (отдаётся, только если источник недоступен); invalidated — отмечена "
                    "администратором, не используется; error — ошибка получения")
    http_status: Optional[int] = None
    size_bytes: int
    hit_count: int
    fetched_at: datetime
    expires_at: datetime
    expires_in_sec: int = Field(description="Секунд до конца срока; отрицательное число — срок уже вышел")
    last_hit_at: Optional[datetime] = None
    error_message: Optional[str] = None


class CacheTotals(BaseModel):
    entries: int = 0
    size_bytes: int = 0
    fresh: int = 0
    stale: int = 0
    invalidated: int = 0
    error: int = 0
    hits: int = 0


class CacheSourceStats(CacheTotals):
    source_id: int
    code: str
    name: str
    is_enabled: bool
    last_fetched_at: Optional[datetime] = None
    auto_sync_enabled: bool
    sync_interval_min: int
    last_sync_at: Optional[datetime] = None
    next_sync_at: Optional[datetime] = None


class CacheStatsOut(BaseModel):
    totals: CacheTotals
    by_source: List[CacheSourceStats]
    keep_days: int = Field(description="Сколько суток служебный проход хранит записи после конца срока")
    purgeable: int = Field(description="Записей, которые ближайший служебный проход удалит (срок вышел раньше, чем keep_days суток назад)")


class CacheSelect(BaseModel):
    """Что обработать: выбранные записи (`ids`) или все записи источника (`source_id`) — ровно одно из двух."""
    model_config = ConfigDict(extra="forbid")
    ids: Optional[List[int]] = Field(None, min_length=1, max_length=1000, description="Номера записей кеша")
    source_id: Optional[int] = Field(None, ge=1, description="Источник целиком")

    @field_validator("ids")
    @classmethod
    def _ids(cls, value: Optional[List[int]]) -> Optional[List[int]]:
        if value is None:
            return None
        if any(i < 1 for i in value):
            raise ValueError("Номера записей — положительные числа")
        return sorted(set(value))

    @model_validator(mode="after")
    def _exactly_one(self):
        if (self.ids is None) == (self.source_id is None):
            raise ValueError("Укажите ровно одно: ids (записи) или source_id (источник)")
        return self


class CacheClear(BaseModel):
    """Очистка: один источник (`source_id`) или весь кеш (`all: true`). Пустое тело ничего не очищает — случайно стереть всё нельзя."""
    model_config = ConfigDict(extra="forbid")
    source_id: Optional[int] = Field(None, ge=1)
    all: bool = False

    @model_validator(mode="after")
    def _exactly_one(self):
        if (self.source_id is None) == (not self.all):
            raise ValueError("Укажите ровно одно: source_id (источник) или all = true (весь кеш)")
        return self


class CacheChangeOut(BaseModel):
    matched: int = Field(description="Записей подошло под выбор")
    changed: int = Field(description="Записей изменено (инвалидировано или удалено)")
    freed_bytes: int = Field(0, description="Освобождено байт (при очистке)")


class RefreshFailure(BaseModel):
    id: int
    request_url: str
    error: str


class CacheRefreshOut(BaseModel):
    selected: int = Field(description="Записей подошло под выбор")
    processed: int = Field(description="Обработано в этом вызове (за вызов — не больше лимита и не дольше бюджета времени)")
    refreshed: int = Field(description="Обновлено: получен свежий ответ источника")
    failed: int = Field(description="Не обновлено (источник не ответил, отключён, запись нельзя восстановить по адресу)")
    remaining: int = Field(description="Не обработано в этом вызове")
    remaining_ids: List[int] = Field(description="Номера необработанных записей (не больше 1000): передайте их в следующем вызове как `ids`")
    errors: List[RefreshFailure] = Field(description="Первые неудачи с причинами")
    duration_ms: int

