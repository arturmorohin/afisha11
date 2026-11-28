"""Схемы аутентификации и профиля (приложение Г.2, правила проверки — приложение И)."""
import re
from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core.security import password_problems
from .common import EMAIL_RE, LOGIN_PATTERN, PHONE_PATTERN, Loose


def _full_name(value: str) -> str:
    value = " ".join(value.split())
    if len(value.split(" ")) < 2:
        raise ValueError("Укажите имя и фамилию")
    return value


def _email(value: str) -> str:
    value = value.strip()
    if not EMAIL_RE.match(value):
        raise ValueError("Введите e-mail в формате name@example.com")
    return value


def _password(value: str) -> str:
    problems = password_problems(value)
    if problems:
        raise ValueError(problems[0])
    return value


class RegisterIn(BaseModel):
    login: str = Field(pattern=LOGIN_PATTERN, description="Логин: 3–20 символов, латиница, цифры, подчёркивание", examples=["artur_m"])
    email: str = Field(max_length=100, examples=["artur@example.com"])
    full_name: str = Field(min_length=3, max_length=150, description="Имя и фамилия (не меньше двух слов)", examples=["Артур Морохин"])
    password: str = Field(max_length=128, description="От 8 символов; строчные и заглавные буквы, цифра", examples=["Qwerty123"])
    phone: Optional[str] = Field(None, pattern=PHONE_PATTERN, examples=["+79991234567"])
    city_id: Optional[int] = Field(None, ge=1)
    birth_date: Optional[date] = None
    device_info: Optional[str] = Field(None, max_length=200, description="Название устройства для списка сеансов")

    _v_email = field_validator("email")(_email)
    _v_name = field_validator("full_name")(_full_name)
    _v_pass = field_validator("password")(_password)

    @field_validator("birth_date")
    @classmethod
    def _birth(cls, v: Optional[date]) -> Optional[date]:
        if v is not None and (v < date(1900, 1, 1) or v > date.today()):
            raise ValueError("Дата рождения вне допустимого диапазона")
        return v


class LoginIn(BaseModel):
    login: str = Field(min_length=1, max_length=100, description="Логин или e-mail", examples=["admin"])
    password: str = Field(min_length=1, max_length=128, examples=["Admin#2026"])
    device_info: Optional[str] = Field(None, max_length=200)


class TwoFactorVerifyIn(BaseModel):
    challenge_token: str = Field(min_length=10, max_length=2000)
    code: str = Field(pattern=r"^[0-9]{6}$", description="Код TOTP из приложения-аутентификатора", examples=["492817"])
    device_info: Optional[str] = Field(None, max_length=200)


class RefreshIn(BaseModel):
    refresh_token: str = Field(min_length=10, max_length=200)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(max_length=128)

    _v_pass = field_validator("new_password")(_password)


class UserBrief(BaseModel):
    id: int = Field(examples=[5])
    login: str = Field(examples=["admin"])
    role: str = Field(examples=["admin"])
    full_name: Optional[str] = None


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Срок действия access-токена, секунд", examples=[900])
    user: UserBrief
    must_change_password: bool = False
    two_factor_setup_required: bool = False


class ChallengeOut(BaseModel):
    two_factor_required: bool = True
    challenge_token: str
    expires_in: int = Field(examples=[300])


# ---------------------------------------------------------------- профиль

THEMES = ("light", "dark", "system")
HOTKEY_ACTIONS = ("search", "save", "create", "import", "export", "refresh", "cache_refresh", "sync")
FIXED_HOTKEYS = ("alt+left", "alt+right", "ctrl+,", "f1", "esc")
DEFAULT_HOTKEYS = {
    "search": "Ctrl+F", "save": "Ctrl+S", "create": "Ctrl+N", "import": "Ctrl+I", "export": "Ctrl+E",
    "refresh": "F5", "cache_refresh": "Ctrl+Shift+R", "sync": "Ctrl+Shift+S",
}
_KEY_RE = re.compile(r"^(?:(?:ctrl|shift|alt|meta)\+)*(?:[a-z0-9]|f(?:[1-9]|1[0-2])|[,.\-=/;'\[\]\\`]|left|right|up|down|home|end|enter|esc|tab|space|delete|insert|pageup|pagedown)$")


def normalize_hotkey(value: str) -> str:
    """Приводит сочетание к виду «ctrl+shift+s» для сравнения (порядок модификаторов не важен)."""
    parts = [p.strip().lower() for p in value.replace(" ", "").split("+") if p.strip()]
    if value.strip().endswith("+") or value.strip() == "+":
        parts.append("+")
    mods = sorted(p for p in parts[:-1] if p in ("ctrl", "shift", "alt", "meta"))
    return "+".join(mods + parts[-1:]) if parts else ""


def duplicate_hotkey(effective: Dict[str, str]) -> Optional[str]:
    """Если два действия получили одно сочетание — текст ошибки, иначе None (проверяется набор целиком)."""
    seen: Dict[str, str] = {}
    for action, combo in effective.items():
        norm = normalize_hotkey(combo)
        if norm in seen:
            return "Сочетание «%s» назначено и действию «%s», и действию «%s»" % (combo, seen[norm], action)
        seen[norm] = action
    return None


class UiSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    theme: Optional[Literal["light", "dark", "system"]] = Field(None, description="Тема интерфейса")
    hotkeys: Optional[Dict[str, str]] = Field(None, description="Сочетания клавиш: действие → сочетание (8 настраиваемых действий)")

    @field_validator("hotkeys")
    @classmethod
    def _hotkeys(cls, v: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
        if v is None:
            return v
        seen: Dict[str, str] = {}
        result: Dict[str, str] = {}
        for action, combo in v.items():
            if action not in HOTKEY_ACTIONS:
                raise ValueError("Неизвестное действие «%s»; допустимо: %s" % (action, ", ".join(HOTKEY_ACTIONS)))
            norm = normalize_hotkey(combo)
            if not norm or not _KEY_RE.match(norm):
                raise ValueError("Некорректное сочетание клавиш «%s»" % combo)
            if norm in FIXED_HOTKEYS:
                raise ValueError("Сочетание «%s» зарезервировано" % combo)
            if norm in seen:
                raise ValueError("Сочетание «%s» уже назначено действию «%s»" % (combo, seen[norm]))
            seen[norm] = action
            result[action] = combo
        return result


class NotificationPrefs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_event: Optional[bool] = None
    order: Optional[bool] = None
    review: Optional[bool] = None
    system: Optional[bool] = None


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: Optional[str] = Field(None, max_length=150)
    email: Optional[str] = Field(None, max_length=100)
    phone: Optional[str] = Field(None, pattern=PHONE_PATTERN)
    city_id: Optional[int] = Field(None, ge=1)
    birth_date: Optional[date] = None
    locale: Optional[Literal["ru", "en"]] = None
    notification_prefs: Optional[NotificationPrefs] = None
    ui: Optional[UiSettings] = None

    @field_validator("full_name")
    @classmethod
    def _name(cls, v: Optional[str]) -> Optional[str]:
        return _full_name(v) if v is not None else v

    @field_validator("email")
    @classmethod
    def _mail(cls, v: Optional[str]) -> Optional[str]:
        return _email(v) if v is not None else v

    @field_validator("birth_date")
    @classmethod
    def _birth(cls, v: Optional[date]) -> Optional[date]:
        if v is not None and (v < date(1900, 1, 1) or v > date.today()):
            raise ValueError("Дата рождения вне допустимого диапазона")
        return v


class RoleOut(BaseModel):
    code: str
    name: str


class ProfileOut(Loose):
    id: int
    login: str
    email: str
    full_name: str
    phone: Optional[str] = None
    birth_date: Optional[date] = None
    city_id: Optional[int] = None
    city_name: Optional[str] = None
    locale: str = "ru"
    role: RoleOut
    permissions: Dict[str, Any] = {}
    two_factor_enabled: bool = False
    must_change_password: bool = False
    notification_prefs: Dict[str, Any] = {}
    ui: Dict[str, Any] = {}
    created_at: Optional[datetime] = None
    last_login_at: Optional[datetime] = None


class SessionOut(BaseModel):
    id: int
    device_info: Optional[str] = None
    ip_address: Optional[str] = None
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    current: bool = False


class InterestItem(BaseModel):
    interest_id: int = Field(ge=1)
    weight: int = Field(3, ge=1, le=5, description="Степень интереса 1–5")


class InterestsIn(BaseModel):
    items: List[InterestItem] = Field(max_length=100)

    @field_validator("items")
    @classmethod
    def _unique(cls, v: List[InterestItem]) -> List[InterestItem]:
        ids = [i.interest_id for i in v]
        if len(ids) != len(set(ids)):
            raise ValueError("Интересы не должны повторяться")
        return v


class InterestOut(BaseModel):
    interest_id: int
    name: str
    slug: str
    category_id: int
    category_name: str
    weight: int


class TwoFactorSetupOut(BaseModel):
    secret: str = Field(description="Секрет в Base32 для ручного ввода", examples=["JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"])
    otpauth_uri: str = Field(description="Адрес otpauth:// для QR-кода")
    issuer: str = "Афиша 11"


class CodeIn(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6}$", examples=["492817"])


class TwoFactorDisableIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    code: str = Field(pattern=r"^[0-9]{6}$")
