"""Общие типы схем: деньги, страницы, ошибки."""
import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Dict, Generic, List, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer

T = TypeVar("T")

# Денежные суммы передаются строками с двумя знаками («4500.00»)
Money = Annotated[Decimal, PlainSerializer(lambda v: "%.2f" % v, return_type=str, when_used="json")]

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LOGIN_PATTERN = r"^[A-Za-z0-9_]{3,20}$"
PHONE_PATTERN = r"^\+?[0-9]{10,15}$"


class Loose(BaseModel):
    """Базовая модель ответа: лишние поля пропускаются в ответ (описаны основные)."""
    model_config = ConfigDict(extra="allow", from_attributes=True)


class Page(BaseModel, Generic[T]):
    items: List[T]
    page: int = Field(description="Номер страницы, с 1", examples=[1])
    page_size: int = Field(description="Размер страницы", examples=[12])
    total: int = Field(description="Всего записей", examples=[134])
    pages: int = Field(description="Всего страниц", examples=[12])


class FieldError(BaseModel):
    field: Optional[str] = Field(None, examples=["title"])
    message: str = Field(examples=["Название — от 5 до 120 символов"])


class Problem(BaseModel):
    """Ошибка в формате application/problem+json (RFC 9457)."""
    type: str = Field(examples=["https://afisha11.local/errors/UA001"])
    title: str = Field(examples=["Недостаточно билетов"])
    status: int = Field(examples=[409])
    code: str = Field(examples=["UA001"])
    detail: Optional[str] = Field(None, examples=["Недостаточно билетов «Стандарт»: осталось 4"])
    errors: Optional[List[FieldError]] = None
    request_id: Optional[str] = Field(None, examples=["5d0c8b1f3f2a4e7c9a1d6b4f0e2c3a5b"])


class StatusOut(BaseModel):
    status: str = Field(examples=["ok"])


class Count(BaseModel):
    count: int


def strip_or_none(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    return value or None


# Общие описания ошибок для OpenAPI
ERRORS: Dict[int, Dict[str, Any]] = {
    401: {"model": Problem, "description": "Нет токена или он недействителен"},
    403: {"model": Problem, "description": "Недостаточно прав"},
    404: {"model": Problem, "description": "Объект не найден"},
    409: {"model": Problem, "description": "Конфликт состояния или данных"},
    412: {"model": Problem, "description": "Версия объекта изменилась: If-Match не совпал с ETag"},
    413: {"model": Problem, "description": "Файл или тело запроса слишком велики"},
    415: {"model": Problem, "description": "Неподдерживаемый тип или формат содержимого"},
    422: {"model": Problem, "description": "Ошибки полей"},
    428: {"model": Problem, "description": "Нужен заголовок If-Match (версия объекта)"},
    429: {"model": Problem, "description": "Слишком много запросов; смотрите Retry-After"},
}


def errs(*codes: int) -> Dict[int, Dict[str, Any]]:
    return {c: ERRORS[c] for c in codes}


__all__ = ["Money", "Page", "Problem", "StatusOut", "Count", "Loose", "errs", "datetime"]
