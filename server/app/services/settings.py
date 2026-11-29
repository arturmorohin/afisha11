"""Параметры системы (таблица app_setting, приложение К.2 ТЗ): значения по умолчанию, границы, кеш."""
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

from sqlalchemy.engine import Connection

from ..core.errors import ApiError, HTTP_TITLES, unprocessable
from ..db import sql as q
from ..db.session import run_tx


@dataclass(frozen=True)
class Spec:
    kind: str                      # int | choice | flags
    default: Any
    description: str
    low: Optional[int] = None
    high: Optional[int] = None
    choices: Optional[tuple] = None


FLAG_KEYS = ("new_event", "order", "review", "system")

SPECS: Dict[str, Spec] = {
    "order_reservation_minutes": Spec("int", 15, "Время резерва билетов в заказе со статусом new, минут", 5, 60),
    "refund_deadline_hours": Spec("int", 24, "За сколько часов до начала возможен возврат оплаченных билетов", 0, 168),
    "recommendation_ttl_min": Spec("int", 60, "Срок актуальности кеша рекомендаций, минут", 5, 1440),
    "max_login_attempts": Spec("int", 5, "Число неудачных попыток входа до блокировки", 3, 10),
    "login_lock_minutes": Spec("int", 15, "Длительность блокировки входа, минут", 5, 120),
    "audit_retention_days": Spec("int", 365, "Срок хранения журнала аудита, суток", 30, 3650),
    "api_cache_keep_days": Spec("int", 7, "Сколько суток хранить устаревшие записи кеша API", 1, 90),
    "default_page_size": Spec("int", 12, "Размер страницы списков по умолчанию", 6, 50),
    "ui.default_locale": Spec("choice", "ru", "Язык интерфейса по умолчанию (ru / en)", choices=("ru", "en")),
    "ui.toast_autohide_sec": Spec("int", 5, "Через сколько секунд скрывать toast-уведомления", 2, 30),
    "max_tickets_per_order": Spec("int", 10, "Наибольшее число билетов в одном заказе (все типы вместе)", 1, 20),
    "trash_keep_days": Spec("int", 30, "Сколько суток мероприятие хранится в корзине до окончательного удаления", 1, 365),
    "api_cache_default_ttl_min": Spec("int", 60, "Срок жизни кеша внешнего API по умолчанию для новых источников, минут", 5, 43200),
    "notification_defaults": Spec("flags", {"new_event": True, "order": True, "review": True, "system": False},
                                  "Типы уведомлений, включённые по умолчанию у новых пользователей"),
}

CACHE_SECONDS = 15.0


def default_value(key: str) -> Any:
    value = SPECS[key].default
    return dict(value) if isinstance(value, dict) else value


def normalize(key: str, value: Any) -> Any:
    """Проверяет значение по границам приложения К; при ошибке — 422 с указанием параметра."""
    spec = SPECS.get(key)
    if spec is None:
        raise unprocessable("Неизвестный параметр «%s»" % key, key)
    if spec.kind == "int":
        hint = "Ожидается целое число от %d до %d" % (spec.low, spec.high)
        number: Optional[int] = None
        if isinstance(value, bool):
            number = None
        elif isinstance(value, int):
            number = value
        elif isinstance(value, float) and value == int(value):
            number = int(value)
        elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
            number = int(value.strip())
        if number is None:
            raise unprocessable(hint, key)
        if not spec.low <= number <= spec.high:
            raise unprocessable("Значение должно быть от %d до %d" % (spec.low, spec.high), key)
        return number
    if spec.kind == "choice":
        if value not in spec.choices:
            raise unprocessable("Допустимые значения: %s" % ", ".join(spec.choices), key)
        return value
    # flags
    if not isinstance(value, dict):
        raise unprocessable("Ожидается объект с ключами %s" % ", ".join(FLAG_KEYS), key)
    unknown = [k for k in value if k not in FLAG_KEYS]
    if unknown:
        raise unprocessable("Неизвестные типы уведомлений: %s" % ", ".join(unknown), key)
    if not all(isinstance(v, bool) for v in value.values()):
        raise unprocessable("Значения должны быть true или false", key)
    merged = dict(default_value(key))
    merged.update(value)
    return merged


class SettingsCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: Dict[str, Any] = {}
        self._loaded = 0.0

    def invalidate(self) -> None:
        with self._lock:
            self._loaded = 0.0

    def _load(self, conn: Connection) -> Dict[str, Any]:
        values = {key: default_value(key) for key in SPECS}
        for row in q.rows(conn, "SELECT setting_key, setting_value FROM app_setting"):
            key = row["setting_key"]
            if key in SPECS:
                try:
                    values[key] = normalize(key, row["setting_value"])
                except ApiError:
                    pass  # испорченное значение в БД заменяется значением по умолчанию
        return values

    def all(self, conn: Optional[Connection] = None) -> Dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if self._values and now - self._loaded < CACHE_SECONDS:
                return dict(self._values)
        values = self._load(conn) if conn is not None else run_tx(self._load, readonly=True)
        with self._lock:
            self._values, self._loaded = values, now
        return dict(values)

    def get(self, key: str, conn: Optional[Connection] = None) -> Any:
        return self.all(conn)[key]


cache = SettingsCache()


def get(key: str, conn: Optional[Connection] = None) -> Any:
    return cache.get(key, conn)


def default_page_size() -> int:
    try:
        return int(cache.get("default_page_size"))
    except Exception:  # noqa: BLE001 - недоступность БД не должна ломать разбор параметров запроса
        return int(SPECS["default_page_size"].default)


def describe_all(conn: Connection) -> List[Dict[str, Any]]:
    """Список параметров для экрана F42: значение, значение по умолчанию, границы, описание."""
    stored = {r["setting_key"]: r for r in q.rows(conn, "SELECT setting_key, setting_value, updated_at, updated_by FROM app_setting")}
    result = []
    for key, spec in SPECS.items():
        row = stored.get(key)
        value = default_value(key)
        if row is not None:
            try:
                value = normalize(key, row["setting_value"])
            except ApiError:
                pass
        result.append({
            "key": key,
            "value": value,
            "default": default_value(key),
            "description": spec.description,
            "min": spec.low,
            "max": spec.high,
            "choices": list(spec.choices) if spec.choices else None,
            "updated_at": row["updated_at"] if row else None,
            "updated_by": row["updated_by"] if row else None,
        })
    return result


def save(conn: Connection, key: str, value: Any, user_id: Optional[int]) -> None:
    """Записывает значение (INSERT … ON CONFLICT); изменение попадает в аудит триггером."""
    q.execute(conn, """
        INSERT INTO app_setting (setting_key, setting_value, description, updated_by)
        VALUES (:k, CAST(:v AS jsonb), :d, :u)
        ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value,
            updated_by = EXCLUDED.updated_by, updated_at = CURRENT_TIMESTAMP
    """, {"k": key, "v": q.jb(value), "d": SPECS[key].description, "u": user_id})


def conflict_error(message: str) -> ApiError:
    return ApiError(409, "conflict", HTTP_TITLES[409], message)
