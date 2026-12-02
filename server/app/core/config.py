"""Настройки сервера из переменных окружения (приложение К ТЗ, раздел 4.1.3)."""
import ipaddress
import os
from dataclasses import dataclass, field
from typing import List, Mapping, Optional

APP_NAME = "Афиша 11"
APP_VERSION = "0.4.0"
API_VERSION = "1.0.0"
MIN_CLIENT_VERSION = "0.1.0"
EXPECTED_SCHEMA_VERSION = "V019"
DEMO_SECRET = "change_me_secret"


class ConfigError(RuntimeError):
    """Ошибка настройки: перечень проблем в одном сообщении."""


def _flag(value: Optional[str], default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on", "да")


def _int(value: Optional[str], default: int, name: str, problems: List[str], low: int = 0, high: int = 10 ** 9) -> int:
    if value is None or value == "":
        return default
    try:
        number = int(value)
    except ValueError:
        problems.append("%s: ожидается целое число, получено %r" % (name, value))
        return default
    if not low <= number <= high:
        problems.append("%s: значение %d вне диапазона %d–%d" % (name, number, low, high))
    return number


def normalize_dsn(dsn: str) -> str:
    """Приводит строку подключения к виду SQLAlchemy + psycopg 3."""
    if dsn.startswith("postgresql+psycopg://"):
        return dsn
    if dsn.startswith("postgresql://"):
        return "postgresql+psycopg://" + dsn[len("postgresql://"):]
    if dsn.startswith("postgres://"):
        return "postgresql+psycopg://" + dsn[len("postgres://"):]
    return dsn


@dataclass(frozen=True)
class Settings:
    db_dsn: str
    secret_key: str
    jwt_secret: str
    admin_allowed_ips: List[str] = field(default_factory=list)
    auto_migrate: bool = False
    log_dir: str = "logs"
    log_level: str = "INFO"
    tls_cert: Optional[str] = None
    tls_key: Optional[str] = None
    payment_mode: str = "stub"
    env: str = "dev"
    data_dir: str = "data"
    scheduler_enabled: bool = True
    rate_limit_per_min: int = 100
    auth_rate_limit_per_min: int = 10
    owner_dsn: Optional[str] = None
    update_manifest: Optional[str] = None
    trust_proxy: bool = False
    access_token_minutes: int = 15
    refresh_token_days: int = 30
    challenge_token_seconds: int = 300

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    @property
    def admin_networks(self):
        nets = []
        for item in self.admin_allowed_ips:
            nets.append(ipaddress.ip_network(item, strict=False))
        return nets


def load_settings(env: Optional[Mapping[str, str]] = None) -> Settings:
    """Читает и проверяет настройки; при ошибках бросает ConfigError со списком проблем."""
    e = os.environ if env is None else env
    problems: List[str] = []

    dsn = (e.get("AFISHA_DB_DSN") or "").strip()
    if not dsn:
        problems.append("AFISHA_DB_DSN: не задана строка подключения к БД (postgresql+psycopg://afisha_app:ПАРОЛЬ@localhost:5432/afisha11)")
    secret = e.get("AFISHA_SECRET_KEY") or ""
    jwt_secret = e.get("AFISHA_JWT_SECRET") or ""
    if not secret:
        problems.append("AFISHA_SECRET_KEY: не задан ключ шифрования секретов (pgcrypto)")
    if not jwt_secret:
        problems.append("AFISHA_JWT_SECRET: не задан ключ подписи токенов")

    mode = (e.get("AFISHA_ENV") or "dev").strip().lower()
    if mode not in ("dev", "prod"):
        problems.append("AFISHA_ENV: допустимы значения dev и prod")
        mode = "dev"
    if mode == "prod":
        if secret == DEMO_SECRET:
            problems.append("AFISHA_SECRET_KEY: демонстрационный ключ %s запрещён в боевом режиме" % DEMO_SECRET)
        if secret and len(secret) < 16:
            problems.append("AFISHA_SECRET_KEY: в боевом режиме нужно не меньше 16 символов")
        if jwt_secret and len(jwt_secret) < 32:
            problems.append("AFISHA_JWT_SECRET: в боевом режиме нужно не меньше 32 символов")
        if secret and secret == jwt_secret:
            problems.append("AFISHA_JWT_SECRET: должен отличаться от AFISHA_SECRET_KEY")
    elif jwt_secret and len(jwt_secret) < 16:
        problems.append("AFISHA_JWT_SECRET: нужно не меньше 16 символов")

    ips = [s.strip() for s in (e.get("AFISHA_ADMIN_ALLOWED_IPS") or "").split(",") if s.strip()]
    for item in ips:
        try:
            ipaddress.ip_network(item, strict=False)
        except ValueError:
            problems.append("AFISHA_ADMIN_ALLOWED_IPS: %r — не адрес и не подсеть" % item)

    level = (e.get("AFISHA_LOG_LEVEL") or "INFO").strip().upper()
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
        problems.append("AFISHA_LOG_LEVEL: допустимы DEBUG, INFO, WARNING, ERROR, CRITICAL")
        level = "INFO"

    payment = (e.get("AFISHA_PAYMENT_MODE") or "stub").strip().lower()
    if payment not in ("stub", "off"):
        problems.append("AFISHA_PAYMENT_MODE: допустимы stub (шлюз-заглушка) и off (оплата отключена)")
        payment = "stub"

    cert, key = (e.get("AFISHA_TLS_CERT") or None), (e.get("AFISHA_TLS_KEY") or None)
    if bool(cert) != bool(key):
        problems.append("AFISHA_TLS_CERT и AFISHA_TLS_KEY задаются вместе")

    settings = Settings(
        db_dsn=normalize_dsn(dsn),
        secret_key=secret,
        jwt_secret=jwt_secret,
        admin_allowed_ips=ips,
        auto_migrate=_flag(e.get("AFISHA_AUTO_MIGRATE"), False),
        log_dir=(e.get("AFISHA_LOG_DIR") or "logs").strip(),
        log_level=level,
        tls_cert=cert,
        tls_key=key,
        payment_mode=payment,
        env=mode,
        data_dir=(e.get("AFISHA_DATA_DIR") or "data").strip(),
        scheduler_enabled=_flag(e.get("AFISHA_SCHEDULER"), True),
        rate_limit_per_min=_int(e.get("AFISHA_RATE_LIMIT"), 100, "AFISHA_RATE_LIMIT", problems, 0, 100000),
        auth_rate_limit_per_min=_int(e.get("AFISHA_AUTH_RATE_LIMIT"), 10, "AFISHA_AUTH_RATE_LIMIT", problems, 0, 100000),
        owner_dsn=(e.get("AFISHA_OWNER_DSN") or None),
        update_manifest=(e.get("AFISHA_UPDATE_MANIFEST") or None),
        trust_proxy=_flag(e.get("AFISHA_TRUST_PROXY"), False),
    )
    if problems:
        raise ConfigError("Ошибки настройки:\n  - " + "\n  - ".join(problems))
    return settings
