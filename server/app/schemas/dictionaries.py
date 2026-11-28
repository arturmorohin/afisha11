"""Схемы справочников (приложение Г, методы 80–83): категории, интересы, площадки и города.

Метод один на все справочники — `/catalogs/{name}`, а поля у них разные, поэтому для каждого справочника есть своя
модель создания (`…In`) и изменения (`…Patch`). Тексты ошибок взяты из таблицы проверок ТЗ (экран F30): «Введите название
(от 2 символов)», «Укажите адрес». Модели проверяют каждое поле отдельно и возвращают все ошибки сразу; то, что требует
БД (повтор названия, существование категории или города, вместимость), проверяет служба.

Общая модель тела запроса `DictionaryWrite` нужна только для документации OpenAPI: в ней перечислены поля всех справочников.
Настоящую проверку выполняет модель выбранного справочника (поля других справочников отклоняются как «Неизвестное поле»).
"""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Dict, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .common import Loose

CATALOG_NAMES = ("categories", "interests", "venues", "cities")

NAME_MIN = 2
NAME_MESSAGE = "Введите название (от 2 символов)"
ADDRESS_MIN, ADDRESS_MAX = 5, 255
ADDRESS_MESSAGE = "Укажите адрес"
LATITUDE_MESSAGE = "Широта — число от -90 до 90"
LONGITUDE_MESSAGE = "Долгота — число от -180 до 180"
TIMEZONE_MESSAGE = "Часовой пояс не найден: укажите название вида Europe/Moscow"
COUNTRY_MESSAGE = "Код страны — две латинские буквы (RU)"
URL_MESSAGE = "Ссылка должна начинаться с http:// или https:// (до 255 символов)"
PHONE_MESSAGE = "Телефон — до 30 символов: цифры, +, скобки, пробелы и дефисы"
CAPACITY_MESSAGE = "Вместимость должна быть больше нуля"
CAPACITY_MAX = 1_000_000
SORT_ORDER_MAX = 32767

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
PHONE_RE = re.compile(r"^[0-9+()\-\s]{5,30}$")
COORD_STEP = Decimal("0.000001")


# ---------------------------------------------------------------- правила полей

def _name_rule(high: int):
    """Название: от 2 символов (текст из таблицы проверок), пробелы по краям отбрасываются."""
    def rule(value):
        if not isinstance(value, str):
            raise ValueError(NAME_MESSAGE)
        value = value.strip()
        if len(value) < NAME_MIN:
            raise ValueError(NAME_MESSAGE)
        if len(value) > high:
            raise ValueError("Название — не длиннее %d символов" % high)
        return value
    return rule


def _slug_rule(high: int, what: str):
    """Служебный код: латиница, цифры и дефисы; пустое значение — «не задан» (код будет построен из названия)."""
    def rule(value):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Ожидается строка")
        value = value.strip()
        if not value:
            return None
        if len(value) > high or not SLUG_RE.match(value):
            raise ValueError("%s — латинские буквы нижнего регистра, цифры и дефисы (до %d символов)" % (what, high))
        return value
    return rule


def _text_rule(high: int, what: str):
    """Необязательный текст: пустая строка означает «не задано»."""
    def rule(value):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Ожидается строка")
        value = value.strip()
        if not value:
            return None
        if len(value) > high:
            raise ValueError("%s — не длиннее %d символов" % (what, high))
        return value
    return rule


def _address_rule(value):
    if not isinstance(value, str) or len(value.strip()) < ADDRESS_MIN:
        raise ValueError(ADDRESS_MESSAGE)
    value = value.strip()
    if len(value) > ADDRESS_MAX:
        raise ValueError("Адрес — не длиннее %d символов" % ADDRESS_MAX)
    return value


def _phone_rule(value):
    value = _text_rule(30, "Телефон")(value)
    if value is not None and not PHONE_RE.match(value):
        raise ValueError(PHONE_MESSAGE)
    return value


def _url_rule(value):
    value = _text_rule(255, "Ссылка")(value)
    if value is not None and (not value.lower().startswith(("http://", "https://")) or " " in value):
        raise ValueError(URL_MESSAGE)
    return value


def _coordinate_rule(message: str, limit: int):
    """Координата: число в пределах диапазона; хранится с шестью знаками после запятой (как отдаёт геокодер, лишние отбрасываются)."""
    def rule(value):
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if isinstance(value, bool):
            raise ValueError(message)
        try:
            number = Decimal(str(value).strip().replace(",", "."))
        except (InvalidOperation, ValueError):
            raise ValueError(message)
        if not number.is_finite() or abs(number) > limit:
            raise ValueError(message)
        return number.quantize(COORD_STEP, rounding=ROUND_HALF_UP)
    return rule


def _capacity_rule(value):
    """Вместимость: целое число от 1; пусто (null) — не ограничена. Целое число в строке и 100.0 принимаются."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Ожидается целое число")
    if value < 1:
        raise ValueError(CAPACITY_MESSAGE)
    if value > CAPACITY_MAX:
        raise ValueError("Вместимость — не больше 1 000 000")
    return value


def _timezone_rule(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 40:
        raise ValueError(TIMEZONE_MESSAGE)
    value = value.strip()
    try:
        ZoneInfo(value)
    except (KeyError, ValueError, OSError):
        raise ValueError(TIMEZONE_MESSAGE)
    return value


def _country_rule(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z]{2}", value.strip()):
        raise ValueError(COUNTRY_MESSAGE)
    return value.strip().upper()


class _Strict(BaseModel):
    """Лишние поля — ошибка: опечатка в имени поля не должна молча пропадать, а поле чужого справочника — тоже."""
    model_config = ConfigDict(extra="forbid")


class _NotEmpty(BaseModel):
    @model_validator(mode="after")
    def _something(self):
        if not self.model_fields_set:
            raise ValueError("Передайте хотя бы одно изменяемое поле")
        return self


# ---------------------------------------------------------------- категории

class CategoryIn(_Strict):
    """Категория мероприятий (только администратор)."""
    name: str = Field(description="Название: от 2 до 80 символов, без повторов", examples=["Концерты"])
    slug: Optional[str] = Field(None, description="Служебный код (латиница); если не указан — строится из названия")
    external_slug: Optional[str] = Field(None, description="Код категории во внешнем источнике (KudaGo): по нему категории сопоставляются при импорте")
    description: Optional[str] = Field(None, description="Описание, до 1000 символов")
    sort_order: Optional[int] = Field(None, ge=0, le=SORT_ORDER_MAX, description="Порядок показа; если не указан — после последней категории")

    _v_name = field_validator("name", mode="before")(_name_rule(80))
    _v_slug = field_validator("slug", mode="before")(_slug_rule(50, "Код"))
    _v_external = field_validator("external_slug", mode="before")(_slug_rule(50, "Внешний код"))
    _v_description = field_validator("description", mode="before")(_text_rule(1000, "Описание"))


class CategoryPatch(CategoryIn, _NotEmpty):
    """Частичное изменение: передаются только изменяемые поля; null очищает внешний код и описание."""
    name: str = Field(None)
    slug: str = Field(None)
    sort_order: int = Field(None, ge=0, le=SORT_ORDER_MAX)


# ---------------------------------------------------------------- интересы

class InterestIn(_Strict):
    """Интерес — тематический тег внутри категории (организатор и администратор)."""
    category_id: int = Field(ge=1, description="Категория, к которой относится интерес")
    name: str = Field(description="Название: от 2 до 80 символов; не повторяется в пределах категории", examples=["Джаз"])
    slug: Optional[str] = Field(None, description="Служебный код (латиница, уникальный во всём справочнике); если не указан — строится из названия")

    _v_name = field_validator("name", mode="before")(_name_rule(80))
    _v_slug = field_validator("slug", mode="before")(_slug_rule(60, "Код"))


class InterestPatch(InterestIn, _NotEmpty):
    category_id: int = Field(None, ge=1)
    name: str = Field(None)
    slug: str = Field(None)


# ---------------------------------------------------------------- площадки

class VenueIn(_Strict):
    """Площадка (организатор и администратор). Координаты задаются парой; их можно получить методом GET /geo/search."""
    city_id: int = Field(ge=1, description="Город площадки")
    name: str = Field(description="Название: от 2 до 150 символов", examples=["Клуб «Эрмитаж»"])
    address: str = Field(description="Адрес: не короче 5 символов", examples=["ул. Каретный Ряд, 3"])
    latitude: Optional[Decimal] = Field(None, description="Широта, -90…90 (хранится с шестью знаками после запятой)", examples=["55.771899"])
    longitude: Optional[Decimal] = Field(None, description="Долгота, -180…180", examples=["37.608461"])
    capacity: Optional[int] = Field(None, description="Вместимость, чел.; пусто — не ограничена. Число билетов мероприятия не может её превышать")
    phone: Optional[str] = Field(None, description="Телефон")
    website_url: Optional[str] = Field(None, description="Сайт (http/https)")
    description: Optional[str] = Field(None, description="Описание, до 2000 символов")
    is_ready: bool = Field(True, description="Площадка готова к проведению мероприятий; при false публикация и продажа билетов запрещены (БП-04)")

    _v_name = field_validator("name", mode="before")(_name_rule(150))
    _v_address = field_validator("address", mode="before")(_address_rule)
    _v_latitude = field_validator("latitude", mode="before")(_coordinate_rule(LATITUDE_MESSAGE, 90))
    _v_longitude = field_validator("longitude", mode="before")(_coordinate_rule(LONGITUDE_MESSAGE, 180))
    _v_capacity = field_validator("capacity", mode="before")(_capacity_rule)
    _v_phone = field_validator("phone", mode="before")(_phone_rule)
    _v_url = field_validator("website_url", mode="before")(_url_rule)
    _v_description = field_validator("description", mode="before")(_text_rule(2000, "Описание"))


class VenuePatch(VenueIn, _NotEmpty):
    """Частичное изменение. Широта и долгота передаются вместе (обе значениями или обе null — тогда координаты сбрасываются)."""
    city_id: int = Field(None, ge=1)
    name: str = Field(None)
    address: str = Field(None)
    is_ready: bool = Field(None)


# ---------------------------------------------------------------- города

class CityIn(_Strict):
    """Город (только администратор). Код города (`slug`) совпадает с кодом KudaGo (msk, spb…): по нему идёт синхронизация."""
    name: str = Field(description="Название: от 2 до 100 символов, без повторов", examples=["Казань"])
    slug: Optional[str] = Field(None, description="Код города в KudaGo (до 30 символов); если не указан — строится из названия")
    country_code: str = Field("RU", description="Код страны, две латинские буквы")
    timezone: str = Field("Europe/Moscow", description="Часовой пояс IANA: по нему показывается местное время мероприятий города", examples=["Europe/Moscow"])
    latitude: Optional[Decimal] = Field(None, description="Широта центра города, -90…90")
    longitude: Optional[Decimal] = Field(None, description="Долгота центра города, -180…180")
    is_active: bool = Field(True, description="Город показывается в выборе города и участвует в синхронизации")

    _v_name = field_validator("name", mode="before")(_name_rule(100))
    _v_slug = field_validator("slug", mode="before")(_slug_rule(30, "Код города"))
    _v_country = field_validator("country_code", mode="before")(_country_rule)
    _v_timezone = field_validator("timezone", mode="before")(_timezone_rule)
    _v_latitude = field_validator("latitude", mode="before")(_coordinate_rule(LATITUDE_MESSAGE, 90))
    _v_longitude = field_validator("longitude", mode="before")(_coordinate_rule(LONGITUDE_MESSAGE, 180))


class CityPatch(CityIn, _NotEmpty):
    name: str = Field(None)
    slug: str = Field(None)
    country_code: str = Field(None)
    timezone: str = Field(None)
    is_active: bool = Field(None)


# ---------------------------------------------------------------- для документации и ответов

class DictionaryWrite(BaseModel):
    """Тело POST и PATCH: поля выбранного справочника.

    * `categories` — name, slug, external_slug, description, sort_order;
    * `interests` — category_id, name, slug;
    * `venues` — city_id, name, address, latitude, longitude, capacity, phone, website_url, description, is_ready;
    * `cities` — name, slug, country_code, timezone, latitude, longitude, is_active.
    """
    model_config = ConfigDict(extra="allow")
    name: Optional[str] = Field(None, description="Название (во всех справочниках)")
    slug: Optional[str] = None
    external_slug: Optional[str] = None
    description: Optional[str] = None
    sort_order: Optional[int] = None
    category_id: Optional[int] = None
    city_id: Optional[int] = None
    address: Optional[str] = None
    latitude: Optional[Decimal] = None
    longitude: Optional[Decimal] = None
    capacity: Optional[int] = None
    phone: Optional[str] = None
    website_url: Optional[str] = None
    is_ready: Optional[bool] = None
    country_code: Optional[str] = None
    timezone: Optional[str] = None
    is_active: Optional[bool] = None


class DictionaryItem(Loose):
    """Запись справочника. Кроме перечисленных, в записи есть поля самого справочника (см. описание метода)."""
    id: int
    name: str
    references: Dict[str, int] = Field(description="Что ссылается на запись: вид ссылок → число (только ненулевые). "
                                                   "Пока ссылки есть, удалить запись нельзя (ON DELETE RESTRICT)",
                                       examples=[{"events": 3, "interests": 2}])
    references_total: int = Field(description="Всего ссылок")
    can_edit: bool = Field(description="Роль пользователя позволяет изменить запись")
    can_delete: bool = Field(description="Роль позволяет удалить запись и ссылок на неё нет")
    etag: str = Field(description="Версия записи: передайте в If-Match при PATCH, чтобы не затереть чужую правку")
