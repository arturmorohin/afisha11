"""Схемы управления пользователями и ролями (приложение Г.10, методы 99–110; экраны F34, F35).

Тело PATCH принимает только четыре поля, которые есть в форме правки (ФИО, e-mail, телефон, город): роль, статус и пароль
меняются отдельными методами, каждый со своими правилами и записью в аудит. Лишнее поле отклоняется как «Неизвестное поле»,
поэтому через PATCH нельзя незаметно сменить роль или снять блокировку.
"""
from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .auth import _email, _full_name
from .common import PHONE_PATTERN, Loose

STATUSES = ("active", "blocked", "deleted")


class UserPatch(BaseModel):
    """Изменение данных пользователя: передаются только меняемые поля; `phone` и `city_id` со значением null очищаются."""
    model_config = ConfigDict(extra="forbid")
    full_name: Optional[str] = Field(None, max_length=150, description="Имя и фамилия (не меньше двух слов)", examples=["Иван Петров"])
    email: Optional[str] = Field(None, max_length=100, examples=["ivan@example.com"])
    phone: Optional[str] = Field(None, pattern=PHONE_PATTERN, description="Телефон +79991234567; null — очистить", examples=["+79991234567"])
    city_id: Optional[int] = Field(None, ge=1, description="Город пользователя; null — очистить")

    @field_validator("full_name")
    @classmethod
    def _name(cls, value: Optional[str]) -> str:
        if value is None:
            raise ValueError("Имя не может быть пустым")
        return _full_name(value)

    @field_validator("email")
    @classmethod
    def _mail(cls, value: Optional[str]) -> str:
        if value is None:
            raise ValueError("Адрес электронной почты не может быть пустым")
        return _email(value)


class RoleChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(pattern=r"^[a-z_]{2,30}$", description="Код роли: user, organizer, moderator или admin", examples=["organizer"])


class PermissionsIn(BaseModel):
    """Права роли целиком (PUT заменяет их): объект «ресурс → список действий», например {"event": ["read", "create"]}."""
    model_config = ConfigDict(extra="forbid")
    permissions: Dict[str, Any] = Field(description="Ресурс → список действий", examples=[{"event": ["read", "create"], "sales": ["read"]}])


class RoleRef(BaseModel):
    code: str = Field(examples=["organizer"])
    name: str = Field(examples=["Организатор"])


class AdminUserRow(Loose):
    id: int
    login: str
    email: str
    full_name: str
    phone: Optional[str] = None
    role: RoleRef
    city_id: Optional[int] = None
    city_name: Optional[str] = None
    status: Literal["active", "blocked", "deleted"] = Field(description="Активен, заблокирован или удалён (мягко)")
    is_active: bool
    two_factor_enabled: bool
    must_change_password: bool
    last_login_at: Optional[datetime] = None
    created_at: datetime
    deleted_at: Optional[datetime] = None


class AdminSession(BaseModel):
    id: int
    device_info: Optional[str] = None
    ip_address: Optional[str] = None
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime


class AuditBrief(Loose):
    id: int
    action: str
    entity_type: str
    entity_id: Optional[int] = None
    severity: str
    created_at: datetime
    ip_address: Optional[str] = None
    user_id: Optional[int] = None
    user_login: Optional[str] = None
    old_values: Optional[Dict[str, Any]] = None
    new_values: Optional[Dict[str, Any]] = None


class AdminUserCard(AdminUserRow):
    birth_date: Optional[date] = None
    locale: str = "ru"
    locked_until: Optional[datetime] = Field(None, description="Вход временно заблокирован после неудачных попыток — до этого момента")
    failed_login_count: int = 0
    password_changed_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    sessions: List[AdminSession] = Field(description="Действующие сеансы пользователя")
    recent_actions: List[AuditBrief] = Field(description="Последние действия пользователя (20)")
    account_history: List[AuditBrief] = Field(description="Последние изменения учётной записи: кто и что менял (20)")
    etag: str = Field(description="Версия карточки; то же значение приходит в заголовке ETag")


class TempPasswordOut(BaseModel):
    temporary_password: str = Field(description="Показывается один раз; при первом входе пользователь обязан сменить пароль",
                                    examples=["Kd7mQx4tWp2b"])
    must_change_password: bool = True
    sessions_closed: int = Field(description="Сколько действующих сеансов пользователя завершено", examples=[2])


class SessionsClosed(BaseModel):
    revoked: int = Field(description="Сколько сеансов завершено", examples=[3])
    kept_current: bool = Field(False, description="True, если администратор завершал свои сеансы: текущий он сохраняет")


class AdminRoleOut(Loose):
    id: int
    code: str
    name: str
    description: Optional[str] = None
    is_assignable: bool
    permissions: Dict[str, Any] = Field(description="Права, записанные в БД (JSON)")
    effective_permissions: Dict[str, List[str]] = Field(description="Действующие права: значения по умолчанию плюс выданные в БД")
    users_count: int = Field(description="Сколько неудалённых учётных записей имеют эту роль")
    created_at: datetime
