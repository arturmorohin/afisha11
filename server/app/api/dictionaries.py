"""Справочники (приложение Г, методы 80–83; экран F30): категории, интересы, площадки и города.

Один набор методов обслуживает четыре справочника: имя справочника — часть адреса (`/catalogs/categories`,
`/catalogs/venues` …). Права зависят от справочника (приложение Д): читать все четыре могут организатор и администратор,
менять интересы и площадки — организатор и администратор, категории и города — только администратор.

Права проверяются парой «ресурс → действие» из JSON роли, но НЕ парой `read`: её по умолчанию имеют все пользователи
(каталог для чтения открыт всем), поэтому для методов этого раздела берётся пара `update` — она есть только у тех, кому
справочники действительно доступны.
"""
from dataclasses import dataclass
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Path, Query, Request, Response

from ..core.deps import CurrentUser, check_access, current_user
from ..core.etag import check_if_match
from ..core.pagination import PageParams, page_params, respond
from ..db.session import run_tx
from ..schemas.common import Page, errs
from ..schemas.dictionaries import CATALOG_NAMES, DictionaryItem, DictionaryWrite
from ..services import dictionaries
from ..services.dictionaries import Spec

router = APIRouter(prefix="/catalogs", tags=["Справочники: категории, интересы, площадки, города"])

_NAME = Path(description="Справочник: categories — категории, interests — интересы, venues — площадки, cities — города",
             json_schema_extra={"enum": list(CATALOG_NAMES)})

_FIELDS = """
**Поля записей по справочникам** (в ответе к ним добавляются `references`, `references_total`, `can_edit`, `can_delete`, `etag`):

| Справочник | Поля |
|---|---|
| `categories` | `id`, `name`, `slug`, `external_slug`, `description`, `sort_order` |
| `interests` | `id`, `category_id`, `category_name`, `name`, `slug` |
| `venues` | `id`, `city_id`, `city_name`, `name`, `address`, `latitude`, `longitude`, `capacity`, `phone`, `website_url`, `description`, `is_ready`, `geocoded_at`, `is_external`, `created_at`, `updated_at` |
| `cities` | `id`, `name`, `slug`, `country_code`, `timezone`, `latitude`, `longitude`, `is_active` |

**Ссылки** (`references`): categories — `events`, `interests`, `subscriptions`; interests — `events`, `users`, `subscriptions`;
venues — `events` (не в корзине); cities — `venues`, `deleted_venues`, `users`.
"""


@dataclass
class Context:
    spec: Spec
    user: CurrentUser


def access(action: str):
    """Зависимость доступа: справочник выбирается по имени из адреса, уровень — по справочнику.
    action: read (список), create, update, delete."""
    def dependency(request: Request, name: str = _NAME, user: CurrentUser = Depends(current_user)) -> Context:
        spec = dictionaries.spec_of(name)                       # неизвестный справочник — 404
        level = "A" if (spec.admin_only and action != "read") else "O"
        check_access(request, user, level, spec.resource, "update" if action == "read" else action)
        return Context(spec, user)

    return dependency


# Тело запроса принимается как словарь и проверяется моделью выбранного справочника (служба): у разных справочников разные
# поля и разные тексты ошибок, а общая типизированная модель подменяла бы их общими «Ожидается число». Для документации
# перечень полей берётся из DictionaryWrite, плюс примеры тел по справочникам. Передано только то, что прислал клиент:
# «поле не передано» и «передано null» различаются (null очищает необязательное поле).
_BODY = Body(description="Поля выбранного справочника", json_schema_extra={"properties": DictionaryWrite.model_json_schema()["properties"]},
             openapi_examples={
                 "category": {"summary": "Категория (администратор)", "value": {"name": "Квесты", "external_slug": "quest", "sort_order": 70}},
                 "interest": {"summary": "Интерес", "value": {"category_id": 1, "name": "Джаз"}},
                 "venue": {"summary": "Площадка", "value": {"city_id": 1, "name": "Клуб «Эрмитаж»", "address": "ул. Каретный Ряд, 3",
                                                           "latitude": 55.771899, "longitude": 37.608461, "capacity": 300}},
                 "city": {"summary": "Город (администратор)", "value": {"name": "Казань", "slug": "kzn", "timezone": "Europe/Moscow"}}})


# ---------------------------------------------------------------- 80. Список

@router.get("/{name}", response_model=Page[DictionaryItem], summary="Записи справочника с числом ссылок",
            description="Для экрана F30. Записи, на которые что-то ссылается, удалить нельзя — `references` показывает, что именно. "
                        "Фильтры, не относящиеся к справочнику, игнорируются." + _FIELDS,
            responses=errs(401, 403, 404, 422))
def list_records(
    params: PageParams = Depends(page_params),
    q_text: Optional[str] = Query(None, alias="q", max_length=100, description="Поиск по названию (и по коду; у площадок — по адресу)"),
    category_id: Optional[int] = Query(None, ge=1, description="interests: только интересы этой категории"),
    city_id: Optional[int] = Query(None, ge=1, description="venues: только площадки этого города"),
    ready: Optional[bool] = Query(None, description="venues: готовые (true) или не готовые (false) к проведению мероприятий"),
    active: Optional[bool] = Query(None, description="cities: действующие (true) или отключённые (false) города"),
    ctx: Context = Depends(access("read")),
):
    """Сортировка (`sort`): categories — sort_order, name, slug, id; interests — name, category, slug, id; venues — name, city,
    capacity, created_at, updated_at, id; cities — name, slug, id."""
    result = run_tx(lambda c: dictionaries.list_items(c, ctx.spec, ctx.user, params, q_text, category_id, city_id, ready, active),
                    readonly=True)
    return respond(result, params)


# ---------------------------------------------------------------- 81. Добавление

@router.post("/{name}", status_code=201, response_model=DictionaryItem, summary="Добавить запись справочника",
             description="Интересы и площадки добавляют организатор и администратор, категории и города — только администратор. "
                         "Код (`slug`), если не указан, строится из названия. В ответе — созданная запись и заголовок ETag." + _FIELDS,
             responses=errs(401, 403, 404, 422))
def create_record(response: Response, body: Dict[str, Any] = _BODY, ctx: Context = Depends(access("create"))):
    item = run_tx(lambda c: dictionaries.create_item(c, ctx.spec, ctx.user, body), user_id=ctx.user.id, ip=ctx.user.ip)
    response.headers["ETag"] = item["etag"]
    return item


# ---------------------------------------------------------------- 82. Изменение

@router.patch("/{name}/{item_id}", response_model=DictionaryItem, summary="Изменить запись справочника",
              description="Передаются только изменяемые поля; `null` очищает необязательные поля (описание, телефон, координаты…). "
                          "Если передан заголовок If-Match и запись уже изменена другим пользователем — 412 (текущая версия в заголовке ETag). "
                          "Широта и долгота передаются вместе. Вместимость площадки нельзя сделать меньше числа билетов, уже "
                          "выставленных на её предстоящие мероприятия." + _FIELDS,
              responses=errs(401, 403, 404, 412, 422))
def update_record(request: Request, response: Response, body: Dict[str, Any] = _BODY,
                  item_id: int = Path(ge=1, description="Номер записи"), ctx: Context = Depends(access("update"))):
    item = run_tx(lambda c: dictionaries.update_item(c, ctx.spec, ctx.user, item_id, body,
                                                      lambda etag: check_if_match(request, etag)),
                  user_id=ctx.user.id, ip=ctx.user.ip)
    response.headers["ETag"] = item["etag"]
    return item


# ---------------------------------------------------------------- 83. Удаление

@router.delete("/{name}/{item_id}", status_code=204, summary="Удалить запись справочника",
               description="Запись, на которую что-то ссылается, не удаляется: 409 с кодом `has_references` и словарём `references` "
                           "(что и сколько раз ссылается). Площадки удаляются «мягко» (метка deleted_at): на них ссылаются "
                           "мероприятия, и история должна сохраниться.",
               responses=errs(401, 403, 404, 409, 412))
def delete_record(request: Request, item_id: int = Path(ge=1, description="Номер записи"), ctx: Context = Depends(access("delete"))):
    run_tx(lambda c: dictionaries.delete_item(c, ctx.spec, ctx.user, item_id, lambda etag: check_if_match(request, etag)),
           user_id=ctx.user.id, ip=ctx.user.ip)
    return Response(status_code=204)
