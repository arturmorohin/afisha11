"""Администрирование: внешние источники и кеш API (приложение Г.10, методы 111–121; экраны F36 «Внешние API» и F37 «Кеш API»).

Доступ — как у всего раздела `/admin`: только роль «Администратор» с включённой двухфакторной проверкой, а при заданном списке
AFISHA_ADMIN_ALLOWED_IPS — только с разрешённых адресов (АДМ-01).

Ключ API записывается и шифруется, но не читается: во всех ответах есть только признак `has_key`. Настройки источника действуют
сразу после сохранения: кеш настроек клиента внешних API сбрасывается тут же (иначе изменения подхватывались бы до 30 секунд).
"""
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from ..core.deps import CurrentUser, check_admin_network, guard
from ..core.etag import check_if_match
from ..core.middleware import API_PREFIX
from ..core.pagination import PageParams, page_params, parse_choices, respond
from ..core.periods import parse_period
from ..db.session import run_tx
from ..integrations import http as external_api
from ..schemas.admin_sources import (CACHE_STATUSES, CacheChangeOut, CacheClear, CacheEntryOut, CacheRefreshOut, CacheSelect,
                                     CacheStatsOut, ProbeIn, SourceCreate, SourceOut, SourcePatch, SourceRequestOut, SourceTestOut)
from ..schemas.common import Page, errs
from ..services import api_cache, api_sources

router = APIRouter(prefix="/admin", tags=["Администрирование: внешние API и кеш"], dependencies=[Depends(check_admin_network)])

_IF_MATCH_DOC = ("Версия настроек из заголовка ETag. Если передать и она устарела (источник успели изменить), ответ 412 "
                 "и изменение не применяется")


def _etag(response: Response, item: dict) -> dict:
    """ETag настроек — версия данных для If-Match. Условный GET (If-None-Match) не поддерживается намеренно: рядом с настройками
    отдаются счётчики запросов и кеша, которые меняются независимо от версии, и ответ 304 показал бы устаревшие цифры."""
    response.headers["ETag"] = item["etag"]
    return item


# ---------------------------------------------------------------- 111. Список источников

@router.get("/api-sources", response_model=Page[SourceOut], summary="Внешние источники: статус, ответ, RPS, TTL, последний запрос",
            responses=errs(401, 403, 422))
def list_sources(
    q: Optional[str] = Query(None, max_length=100, description="Поиск по коду, названию или адресу"),
    enabled: Optional[bool] = Query(None, description="true — только включённые, false — только отключённые"),
    status: Optional[str] = Query(None, description="disabled, never, ok или error (можно несколько через запятую)"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("A")),
):
    """Для каждого источника — настройки, состояние кеша и счётчики обращений за последние 24 часа, время ответа и последний запрос.
    `status`: `disabled` — отключён администратором, иначе исход последнего обращения: `never` (обращений не было), `ok`, `error`.
    Сортировка: `id` (по умолчанию), `code`, `name`, `status`, `last_sync_at`, `created_at`, `updated_at`."""
    statuses = parse_choices(status, api_sources.STATUSES, "status")
    return respond(run_tx(lambda c: api_sources.list_sources(c, params, q, enabled, statuses), readonly=True), params)


# ---------------------------------------------------------------- 112. Добавление источника

@router.post("/api-sources", response_model=SourceOut, status_code=201, summary="Добавить источник (ключ шифруется)",
             responses=errs(401, 403, 409, 422))
def create_source(body: SourceCreate, response: Response, user: CurrentUser = Depends(guard("A"))):
    """Ключ записывается в БД зашифрованным (pgp_sym_encrypt) и больше не возвращается. Для способа `api_key` и `oauth2` ключ обязателен,
    при `none` ключ не принимается. Адрес источника — http или https, без логина и параметров и не во внутреннюю сеть (сервер
    обращается к нему сам). Код источника уникален и потом не меняется; занятый код — 409 `source_exists`."""
    item = run_tx(lambda c: api_sources.create(c, user, body.model_dump()), user_id=user.id, ip=user.ip)
    external_api.invalidate_sources()
    response.headers["Location"] = "%s/admin/api-sources/%d" % (API_PREFIX, item["id"])
    return _etag(response, item)


# ---------------------------------------------------------------- 113. Настройки источника

@router.get("/api-sources/{source_id}", response_model=SourceOut, summary="Настройки источника (ключ не возвращается)",
            responses=errs(401, 403, 404))
def get_source(source_id: int, response: Response, user: CurrentUser = Depends(guard("A"))):
    return _etag(response, run_tx(lambda c: api_sources.get(c, source_id), readonly=True))


# ---------------------------------------------------------------- 114. Изменение источника

@router.patch("/api-sources/{source_id}", response_model=SourceOut,
              summary="Изменить URL, ключ, таймаут, повторы, RPS, TTL, автосинхронизацию, включение", responses=errs(401, 403, 404, 412, 422))
def patch_source(source_id: int, body: SourcePatch, request: Request, response: Response,
                 if_match: Optional[str] = Header(None, alias="If-Match", description=_IF_MATCH_DOC),
                 user: CurrentUser = Depends(guard("A"))):
    """Меняются только переданные поля. Ключ: строка заменяет сохранённый, `null` удаляет (допустимо только при способе `none`);
    смена способа на `none` удаляет сохранённый ключ сама. Правила проверяются по итоговому состоянию: источник с ключом должен иметь
    ключ («Для включения источника укажите API-ключ»), у Nominatim User-Agent — не короче 5 символов. Замена и удаление ключа
    отдельно записываются в журнал аудита (без значения ключа)."""
    data = body.model_dump(exclude_unset=True)
    item = run_tx(lambda c: api_sources.patch(c, user, source_id, data, lambda etag: check_if_match(request, etag)),
                  user_id=user.id, ip=user.ip)
    external_api.invalidate_sources()
    return _etag(response, item)


# ---------------------------------------------------------------- 115. Проверка подключения

@router.post("/api-sources/{source_id}/test", response_model=SourceTestOut, summary="Проверить подключение: код и время ответа",
             responses=errs(401, 403, 404, 422))
def test_source(source_id: int, body: Optional[ProbeIn] = None, user: CurrentUser = Depends(guard("A"))):
    """Одна пробная попытка без повторов и без кеша, с настройками источника (адрес, таймаут, User-Agent, ключ, ограничение частоты).
    Работает и для отключённого источника: настройки проверяют до включения. Ответ 200 приходит всегда, когда проверка выполнена:
    удалась ли она, показывает `ok` (успех — любой код 2xx), а `message` содержит готовую для показа фразу. Результат попадает
    в журнал запросов источника и в его состояние (`last_status`). Без тела используется лёгкий запрос источника (KudaGo —
    справочник категорий, Nominatim — status.php, Open-Meteo — прогноз для одной точки), у остальных — базовый адрес."""
    return api_sources.test_connection(source_id, user.id, body.path if body else None)


# ---------------------------------------------------------------- 116. Журнал запросов источника

@router.get("/api-sources/{source_id}/requests", response_model=Page[SourceRequestOut], summary="Последние запросы источника",
            responses=errs(401, 403, 404, 422))
def source_requests(
    source_id: int,
    result: Optional[str] = Query(None, description="ok — удачные обращения, error — неудачные, cache — ответы из кеша (можно несколько через запятую)"),
    date_from: Optional[str] = Query(None, description="С какого момента: ГГГГ-ММ-ДД (с начала суток UTC) или момент ISO 8601", examples=["2026-11-20"]),
    date_to: Optional[str] = Query(None, description="По какой момент: ГГГГ-ММ-ДД (весь день включительно) или момент ISO 8601", examples=["2026-11-21"]),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("A")),
):
    """Новые записи первыми. Адрес запроса записан без ключа API. Сортировка: `created_at` (по умолчанию, по убыванию), `id`,
    `duration_ms`, `http_status`."""
    results = parse_choices(result, api_sources.REQUEST_RESULTS, "result")
    start, end = parse_period(date_from, date_to)
    return respond(run_tx(lambda c: api_sources.requests_page(c, source_id, params, results, start, end), readonly=True), params)


# ---------------------------------------------------------------- 117. Записи кеша

@router.get("/cache", response_model=Page[CacheEntryOut], summary="Записи кеша: источник, статус, размер, срок", responses=errs(401, 403, 422))
def list_cache(
    source_id: Optional[int] = Query(None, ge=1, description="Только записи одного источника"),
    status: Optional[str] = Query(None, description="fresh, stale, invalidated или error (можно несколько через запятую)"),
    q: Optional[str] = Query(None, max_length=100, description="Часть адреса запроса"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("A")),
):
    """Тело ответа не возвращается (оно может занимать мегабайты) — только сведения о записи. Статус `fresh`/`stale` вычисляется по
    сроку: запись с вышедшим сроком отдаётся клиентом, только если источник недоступен. Сортировка: `fetched_at` (по умолчанию, новые
    первыми), `expires_at`, `size_bytes`, `hit_count`, `last_hit_at`, `status`, `source`, `id`."""
    statuses = parse_choices(status, CACHE_STATUSES, "status")
    return respond(run_tx(lambda c: api_cache.list_entries(c, params, source_id, statuses, q), readonly=True), params)


# ---------------------------------------------------------------- 118. Сводка по кешу

@router.get("/cache/stats", response_model=CacheStatsOut, summary="Сводка: записей, объём, устарело, ошибки", responses=errs(401, 403))
def cache_stats(user: CurrentUser = Depends(guard("A"))):
    """Итоги и разбивка по источникам (с расписанием автообновления), срок хранения устаревших записей `api_cache_keep_days` и число
    записей, которые ближайший служебный проход удалит."""
    return run_tx(lambda c: api_cache.stats(c), readonly=True)


# ---------------------------------------------------------------- 119. Инвалидация

@router.post("/cache/invalidate", response_model=CacheChangeOut, summary="Инвалидировать выбранные записи или источник",
             responses=errs(401, 403, 404, 422))
def cache_invalidate(body: CacheSelect, user: CurrentUser = Depends(guard("A"))):
    """Тело: `{"ids": [1, 2]}` (до 1000 записей) или `{"source_id": 3}` — ровно одно из двух. Запись остаётся в таблице, но не
    используется, даже как запасная при недоступном источнике; при следующем обращении она загружается заново. Затрагиваются
    записи со статусом `ok` (у ошибок нет ответа). Повтор безвреден: `changed` будет 0. Номера, которых нет, не считаются."""
    return run_tx(lambda c: api_cache.invalidate(c, user, body.ids, body.source_id), user_id=user.id, ip=user.ip)


# ---------------------------------------------------------------- 120. Очистка

@router.post("/cache/clear", response_model=CacheChangeOut, summary="Очистить кеш (источник или весь)", responses=errs(401, 403, 404, 422))
def cache_clear(body: CacheClear, user: CurrentUser = Depends(guard("A"))):
    """Тело: `{"source_id": 3}` — кеш одного источника, `{"all": true}` — весь кеш; пустое тело ничего не очищает. Записи удаляются
    окончательно (в отличие от инвалидации), вместе с устаревшими копиями, которые отдавались бы при недоступном источнике.
    Действие пишется в журнал аудита."""
    return run_tx(lambda c: api_cache.clear(c, user, body.source_id, body.all), user_id=user.id, ip=user.ip)


# ---------------------------------------------------------------- 121. Обновление

@router.post("/cache/refresh", response_model=CacheRefreshOut, summary="Обновить кеш сейчас (запрос к внешнему API)",
             responses=errs(401, 403, 404, 422))
def cache_refresh(body: CacheSelect, user: CurrentUser = Depends(guard("A"))):
    """Тело: `{"ids": [...]}` — обновить именно эти записи (любой статус) или `{"source_id": 3}` — неактуальные записи источника
    (срок вышел, инвалидированные, ошибки; свежие не трогаются). Запросы идут через общий клиент внешних API: с таймаутом,
    повторами, ограничением частоты и записью в журнал запросов. За один вызов обрабатывается не больше 50 записей и не дольше
    20 секунд; остаток возвращается в `remaining_ids` — передайте его следующим вызовом как `ids`. Запись, у которой адрес запроса
    нельзя восстановить точно (адрес источника меняли), не трогается и попадает в `errors`."""
    return api_cache.refresh(user, body.ids, body.source_id)
