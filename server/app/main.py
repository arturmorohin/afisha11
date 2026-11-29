"""Фабрика приложения FastAPI «Афиша 11».

Запуск:  uvicorn app.main:app --host 127.0.0.1 --port 8000   (из папки server; нужны переменные окружения, см. README)
         python -m app                                       (то же, с TLS при заданных AFISHA_TLS_CERT и AFISHA_TLS_KEY)
"""
import logging
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import RedirectResponse

from .core import applog
from .core.config import API_VERSION, APP_NAME, APP_VERSION, ConfigError, Settings, load_settings
from .core.context import AppContext, set_context
from .core.errors import register_error_handlers
from .core.etag import NotModified, not_modified_response
from .core.middleware import API_PREFIX, RequestContextMiddleware
from .core.ratelimit import SlidingWindowLimiter
from .db import session
from .db.schema_check import CYRILLIC_LOCALE_ERROR, check_cyrillic_locale, check_schema

log = logging.getLogger("afisha.app")

TAGS = [
    {"name": "Служебные", "description": "Проверка работоспособности, версии, обновление клиента, справочники"},
    {"name": "Аутентификация", "description": "Регистрация, вход, 2FA, обновление токенов, смена пароля"},
    {"name": "Профиль", "description": "Профиль, сеансы, интересы, двухфакторная проверка"},
    {"name": "Каталог", "description": "Мероприятия, площадки, погода и геокодирование (публичные методы)"},
    {"name": "Личное", "description": "Избранное, подписки, рекомендации, уведомления, сохранённые фильтры"},
    {"name": "Заказы и билеты", "description": "Оформление, оплата и возврат заказов, билеты"},
    {"name": "Отзывы и модерация", "description": "Отзывы покупателей и очередь модерации"},
    {"name": "Организатор", "description": "Мероприятия организатора, типы билетов, продажи, корзина"},
    {"name": "Справочники", "description": "Города, категории, интересы, площадки (управление)"},
    {"name": "Шаблоны, импорт и экспорт", "description": "Шаблоны сопоставления столбцов, импорт и экспорт файлов, задачи"},
    {"name": "Администрирование", "description": "Панель, пользователи, роли, источники API, кеш, аудит, журнал, параметры, обслуживание"},
    {"name": "Синхронизация", "description": "Пакетная отправка и получение изменений клиента (офлайн-режим)"},
]

DESCRIPTION = """
REST API приложения «Афиша 11». Базовый адрес: `/api/v1`. Формат обмена — JSON (UTF-8).

* **Аутентификация:** `Authorization: Bearer <access_token>` (JWT, 15 минут); обновление — `POST /auth/refresh`.
* **Ошибки:** `application/problem+json` (RFC 9457) с полями `type`, `title`, `status`, `code`, `detail`, `errors`, `request_id`.
  Коды базы данных `UA001…UA050` передаются в поле `code`.
* **Списки:** `page`, `page_size`, `sort`, `fields`; ответ `{items, page, page_size, total, pages}`.
* **Версии данных:** чтение мероприятий, шаблонов и параметров возвращает `ETag`; изменение с `If-Match` при несовпадении — `412`.
* **Идемпотентность:** `POST /orders` и `POST /orders/{id}/pay` принимают заголовок `Idempotency-Key`.
* **Деньги** передаются строками с двумя знаками («4500.00»), время — ISO 8601 с часовым поясом.
* **Ограничение частоты:** 100 запросов в минуту на пользователя, вход и регистрация — 10 в минуту с адреса (`429`, `Retry-After`).
"""


def _startup_checks(settings: Settings, ctx: AppContext) -> None:
    """Проверка соединения и схемы БД; при необходимости — автоматическое применение миграций."""
    try:
        locale_ok = session.run_tx(check_cyrillic_locale, readonly=True)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("Не удалось проверить локаль и подключение к БД (AFISHA_DB_DSN); проверьте PostgreSQL и collation.") from exc
    if not locale_ok:
        raise RuntimeError(CYRILLIC_LOCALE_ERROR)
    try:
        report = session.run_tx(check_schema, readonly=True)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("Не удалось проверить схему БД (AFISHA_DB_DSN).") from exc
    if report["errors"] and settings.auto_migrate:
        from .db.migrate import run_migrations

        log.warning("Схема БД не соответствует ожиданиям, запускаю миграции (AFISHA_AUTO_MIGRATE=1)")
        run_migrations(settings)
        report = session.run_tx(check_schema, readonly=True)
    for warning in report["warnings"]:
        log.warning("Схема БД: %s", warning)
    if report["errors"]:
        raise RuntimeError("Схема БД не готова к работе:\n  - " + "\n  - ".join(report["errors"]))
    ctx.schema_version = report["version"]
    ctx.extra["schema_warnings"] = report["warnings"]
    log.info("Подключение к БД установлено, версия схемы %s", report["version"])


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or load_settings()
    applog.setup_logging(settings.log_dir, settings.log_level)
    ctx = AppContext(
        settings=settings,
        limiter=SlidingWindowLimiter(settings.rate_limit_per_min),
        auth_limiter=SlidingWindowLimiter(settings.auth_rate_limit_per_min),
    )
    set_context(ctx)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ctx.started_at = time.time()
        session.init_engine(settings.db_dsn)
        try:
            _startup_checks(settings, ctx)
        except Exception:
            session.dispose_engine()
            raise
        from .services import settings as sysset

        sysset.cache.invalidate()
        from .integrations import http as external_api

        external_api.configure(secret_key=settings.secret_key)          # ключи внешних API в БД зашифрованы этим ключом
        if settings.scheduler_enabled:
            from .jobs.recovery import recover_jobs
            from .jobs.scheduler import JobScheduler

            try:
                recover_jobs()
            except Exception:  # noqa: BLE001 - сервер должен стартовать, даже если восстановление не удалось
                log.exception("Не удалось восстановить фоновые задачи после перезапуска")

            ctx.scheduler = JobScheduler(settings)
            ctx.scheduler.start()
        log.info("%s %s запущен (режим %s, планировщик %s)", APP_NAME, APP_VERSION, settings.env,
                 "включён" if settings.scheduler_enabled else "отключён")
        try:
            yield
        finally:
            if ctx.scheduler is not None:
                ctx.scheduler.stop()
                ctx.scheduler = None
            from .jobs.runner import shutdown_pool

            shutdown_pool()
            session.dispose_engine()
            log.info("Сервер остановлен")

    app = FastAPI(
        title="Афиша 11 — API",
        version=API_VERSION,
        description=DESCRIPTION,
        openapi_tags=TAGS,
        docs_url=API_PREFIX + "/docs",
        redoc_url=API_PREFIX + "/redoc",
        openapi_url=API_PREFIX + "/openapi.json",
        lifespan=lifespan,
        contact={"name": "Афиша 11"},
        license_info={"name": "MIT"},
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)

    @app.exception_handler(NotModified)
    async def _not_modified(request, exc: NotModified):
        return not_modified_response(exc)

    from .api import all_routers

    for router in all_routers():
        app.include_router(router, prefix=API_PREFIX)

    @app.get("/", include_in_schema=False)
    def _root():
        return RedirectResponse(API_PREFIX + "/docs")

    for alias in ("/docs", "/redoc", "/openapi.json"):
        app.add_api_route(alias, (lambda target: (lambda: RedirectResponse(API_PREFIX + target)))(alias), include_in_schema=False)

    return app


def get_app() -> FastAPI:
    """Для uvicorn: `uvicorn app.main:get_app --factory`."""
    return create_app()


try:  # `uvicorn app.main:app` — приложение создаётся при импорте, если настройки заданы
    import os as _os

    if _os.environ.get("AFISHA_DB_DSN") and not _os.environ.get("AFISHA_NO_AUTOAPP"):
        app = create_app()
except ConfigError as _exc:  # понятное сообщение вместо трассировки
    raise SystemExit(str(_exc))
