"""Служебные методы (приложение Г.1): проверка работоспособности, версии, обновление клиента, справочники."""
import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Query, Request, Response

from ..core.config import API_VERSION, APP_NAME, APP_VERSION, EXPECTED_SCHEMA_VERSION, MIN_CLIENT_VERSION
from ..core.context import get_context
from ..core.errors import ApiError, HTTP_TITLES, unprocessable
from ..core.etag import apply_etag, etag_of_json
from ..db import sql as q
from ..db.session import ping, run_tx
from ..db.schema_check import CYRILLIC_LOCALE_ERROR, check_cyrillic_locale

router = APIRouter(tags=["Служебные"])


def schema_version() -> Optional[str]:
    try:
        return run_tx(lambda c: q.scalar(c, "SELECT max(version) FROM schema_migration"), readonly=True)
    except Exception:  # noqa: BLE001
        return None


@router.get("/health", summary="Проверка работоспособности процесса (liveness)")
def health() -> Dict[str, Any]:
    return {"status": "ok", "app": APP_NAME, "time": datetime.now(timezone.utc).isoformat()}


@router.get("/health/ready", summary="Готовность: БД, версия схемы, планировщик",
            responses={503: {"description": "Сервер не готов принимать запросы"}})
def ready(response: Response) -> Dict[str, Any]:
    ctx = get_context()
    db_ok = ping()
    version = schema_version() if db_ok else None
    schema_ok = version is not None and version >= EXPECTED_SCHEMA_VERSION
    locale_ok = None
    if db_ok:
        try:
            locale_ok = run_tx(check_cyrillic_locale, readonly=True)
        except Exception:  # noqa: BLE001 - готовность не подтверждена
            locale_ok = None
    scheduler = getattr(ctx.scheduler, "running", None) if ctx.scheduler is not None else None
    ok = db_ok and schema_ok and locale_ok is True
    if not ok:
        response.status_code = 503
    return {
        "status": "ready" if ok else "not_ready",
        "database": "ok" if db_ok else "unavailable",
        "schema_version": version,
        "expected_schema_version": EXPECTED_SCHEMA_VERSION,
        "locale": "ok" if locale_ok is True else ("unsupported" if locale_ok is False else "unavailable"),
        "locale_error": (CYRILLIC_LOCALE_ERROR if locale_ok is False else
                         "Не удалось проверить локаль БД." if db_ok and locale_ok is None else None),
        "scheduler": "disabled" if not ctx.settings.scheduler_enabled else ("running" if scheduler else "stopped"),
        "uptime_seconds": int(time.time() - ctx.started_at) if ctx.started_at else None,
    }


@router.get("/version", summary="Версии API, схемы БД и минимально допустимого клиента")
def version() -> Dict[str, Any]:
    return {
        "app": APP_NAME,
        "app_version": APP_VERSION,
        "api_version": API_VERSION,
        "schema_version": schema_version(),
        "expected_schema_version": EXPECTED_SCHEMA_VERSION,
        "min_client_version": MIN_CLIENT_VERSION,
        "server_time": datetime.now(timezone.utc).isoformat(),
    }


_VERSION_RE = re.compile(r"^\d+(\.\d+){1,3}$")


def version_tuple(value: str):
    if not _VERSION_RE.match(value or ""):
        raise unprocessable("Версия должна быть в виде 1.2.3", "version")
    return tuple(int(p) for p in value.split("."))


def load_manifest(path: Optional[str]) -> Optional[Dict[str, Any]]:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


@router.get("/app/update", summary="Проверка обновления клиента")
def app_update(version: str = Query(..., description="Текущая версия клиента", examples=["0.4.0"]),
               platform: str = Query("windows", description="Платформа клиента: windows, linux, macos")) -> Dict[str, Any]:
    """Сверяет версию клиента с манифестом обновлений (файл из AFISHA_UPDATE_MANIFEST): последняя версия,
    ссылка, SHA-256, размер и признак обязательности (версия ниже минимально допустимой)."""
    current = version_tuple(version)
    manifest = load_manifest(get_context().settings.update_manifest)
    result: Dict[str, Any] = {"update_available": False, "mandatory": False, "current_version": version,
                              "latest_version": version, "min_supported_version": MIN_CLIENT_VERSION}
    if manifest is None:
        return result
    latest = str(manifest.get("latest_version", version))
    minimum = str(manifest.get("min_supported_version", MIN_CLIENT_VERSION))
    result["latest_version"], result["min_supported_version"] = latest, minimum
    info = (manifest.get("platforms") or {}).get(platform.lower())
    available = version_tuple(latest) > current and isinstance(info, dict)
    result.update({
        "update_available": bool(available),
        "mandatory": bool(available) and (current < version_tuple(minimum) or bool(manifest.get("mandatory"))),
        "released": manifest.get("released"),
        "notes": manifest.get("notes"),
    })
    if available:
        result.update({"url": info.get("url"), "sha256": info.get("sha256"), "size": info.get("size")})
    return result


@router.get("/dictionaries", summary="Справочники одним ответом: города, категории, интересы, роли")
def dictionaries(request: Request, response: Response) -> Dict[str, Any]:
    def tx(c):
        return {
            "cities": q.rows(c, "SELECT id, name, slug, timezone, latitude, longitude FROM city WHERE is_active ORDER BY name"),
            "categories": q.rows(c, "SELECT id, name, slug, description, sort_order FROM category ORDER BY sort_order, name"),
            "interests": q.rows(c, "SELECT id, category_id, name, slug FROM interest ORDER BY category_id, name"),
            "roles": q.rows(c, "SELECT id, code, name FROM user_role WHERE is_assignable ORDER BY id"),
        }

    data = run_tx(tx, readonly=True)
    apply_etag(request, response, etag_of_json(data))
    return data


__all__ = ["router", "ApiError", "HTTP_TITLES"]
