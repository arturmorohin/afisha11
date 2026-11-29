"""Параметры системы: чтение, атомарное изменение и сброс (АДМ-09)."""
from typing import Any, Dict, List, Literal, Union

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core.deps import CurrentUser, check_admin_network, guard
from ..core.errors import unprocessable
from ..core.etag import apply_etag, check_if_match, etag_of_json
from ..db import sql as q
from ..db.session import run_tx
from ..schemas.common import errs
from ..services import settings

router = APIRouter(prefix="/admin", tags=["Администрирование: настройки"], dependencies=[Depends(check_admin_network)])


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: Dict[str, Any] = Field(min_length=1, description="Ключи изменяемых настроек и новые значения")


class ResetKeys(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keys: List[str] = Field(min_length=1, description="Непустой список ключей для выборочного сброса")


class ResetAll(BaseModel):
    model_config = ConfigDict(extra="forbid")
    all: Literal[True] = Field(description="Явное подтверждение сброса всех настроек", examples=[True])

    @field_validator("all", mode="before")
    @classmethod
    def _explicit_true(cls, value):
        if value is not True:
            raise ValueError("Для полного сброса требуется all: true")
        return value


SettingsReset = Union[ResetKeys, ResetAll]


def _version(items: list) -> str:
    return etag_of_json(items)


def _response(items: list, response: Response) -> dict:
    response.headers["ETag"] = _version(items)
    return {"items": items}


def _change(conn, values, request: Request, user: CurrentUser):
    # Сериализуем обращения этого API, затем блокируем текущие строки: проверка версии и
    # запись происходят в одной транзакции. Прямым писателям следует также блокировать строки.
    q.scalar(conn, "SELECT pg_advisory_xact_lock(1095121109, 132)")
    rows = q.rows(conn, "SELECT setting_key, setting_value FROM app_setting ORDER BY setting_key FOR UPDATE")
    before = {r["setting_key"]: r["setting_value"] for r in rows}
    check_if_match(request, _version(settings.describe_all(conn)))
    for key, value in values.items():
        if key not in before or before[key] != value:
            settings.save(conn, key, value, user.id)
    return settings.describe_all(conn)


@router.get("/settings", summary="Параметры системы с границами и значениями по умолчанию", responses=errs(401, 403))
def get_settings(request: Request, response: Response, user: CurrentUser = Depends(guard("A"))):
    items = run_tx(settings.describe_all, readonly=True)
    apply_etag(request, response, _version(items))
    return {"items": items}


@router.patch("/settings", summary="Атомарно изменить параметры системы", responses=errs(401, 403, 412, 422))
def patch_settings(body: SettingsPatch, request: Request, response: Response, user: CurrentUser = Depends(guard("A"))):
    values = {key: settings.normalize(key, value) for key, value in body.values.items()}
    items = run_tx(lambda c: _change(c, values, request, user), user_id=user.id, ip=user.ip)
    settings.cache.invalidate()
    return _response(items, response)


@router.post("/settings/reset", summary="Вернуть отдельные или все параметры к значениям по умолчанию", responses=errs(401, 403, 412, 422))
def reset_settings(body: SettingsReset, request: Request, response: Response, user: CurrentUser = Depends(guard("A"))):
    keys = body.keys if isinstance(body, ResetKeys) else list(settings.SPECS)
    if len(set(keys)) != len(keys):
        raise unprocessable("Ключ настройки указан несколько раз", "keys")
    for key in keys:
        if key not in settings.SPECS:
            raise unprocessable("Неизвестный параметр «%s»" % key, "keys")
    values = {key: settings.default_value(key) for key in keys}
    items = run_tx(lambda c: _change(c, values, request, user), user_id=user.id, ip=user.ip)
    settings.cache.invalidate()
    return _response(items, response)
