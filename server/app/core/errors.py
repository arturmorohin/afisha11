"""Ошибки API в формате problem+json (RFC 9457) и перевод ошибок PostgreSQL (приложение К.1 ТЗ)."""
import logging
import re
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, OperationalError, TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("afisha.errors")

ERROR_BASE_URL = "https://afisha11.local/errors/"
PROBLEM_JSON = "application/problem+json"

# Прикладные коды базы данных: код -> (HTTP-статус, заголовок)
UA_ERRORS: Dict[str, tuple] = {
    "UA001": (409, "Недостаточно билетов"),
    "UA002": (404, "Билеты недоступны для покупки"),
    "UA003": (409, "Продажа билетов не ведётся"),
    "UA004": (422, "Недопустимое количество билетов"),
    "UA005": (409, "Площадка не готова"),
    "UA006": (409, "Операция с заказом недоступна"),
    "UA007": (409, "Время резерва заказа истекло"),
    "UA008": (409, "Возврат невозможен"),
    "UA009": (422, "Недопустимый состав заказа"),
    "UA010": (409, "Недопустимый переход статуса"),
    "UA011": (403, "Возрастное ограничение"),
    "UA020": (403, "Отзыв доступен только покупателям"),
    "UA021": (409, "Отзыв пока недоступен"),
    "UA030": (403, "Журнал аудита защищён от изменений"),
    "UA040": (403, "Пользователь заблокирован"),
    "UA050": (409, "Есть активные заказы"),
}

HTTP_TITLES = {
    400: "Некорректный запрос", 401: "Требуется вход", 402: "Платёж отклонён", 403: "Доступ запрещён",
    404: "Не найдено", 405: "Метод не поддерживается", 409: "Конфликт данных", 412: "Версия данных устарела",
    413: "Слишком большой запрос", 415: "Неподдерживаемый формат", 422: "Ошибка в данных",
    423: "Вход временно заблокирован", 428: "Требуется заголовок If-Match", 429: "Слишком много запросов",
    500: "Внутренняя ошибка сервера", 503: "Сервис временно недоступен",
}

# Сообщения по именам ограничений БД: имя -> (поле, текст)
CONSTRAINT_MESSAGES: Dict[str, tuple] = {
    "uniq_user_account_login": ("login", "Логин уже занят"),
    "uniq_user_account_email": ("email", "Адрес электронной почты уже используется"),
    "uniq_review_user_event": ("event_id", "Отзыв на это мероприятие уже оставлен"),
    "uniq_favorite_user_event": ("event_id", "Мероприятие уже в избранном"),
    "uniq_ticket_type_event_name": ("name", "Тип билета с таким названием уже есть у мероприятия"),
    "uniq_data_template_owner_name_type": ("name", "Шаблон с таким названием уже есть"),
    "uniq_saved_filter_user_screen_name": ("name", "Фильтр с таким названием уже сохранён"),
    "uniq_saved_filter_user_screen_default": ("is_default", "Для этого экрана уже есть фильтр по умолчанию"),
    "uniq_city_name": ("name", "Такое название уже есть"),
    "uniq_city_slug": ("slug", "Код города уже занят"),
    "uniq_category_name": ("name", "Такое название уже есть"),
    "uniq_category_slug": ("slug", "Код категории уже занят"),
    "uniq_interest_slug": ("slug", "Код интереса уже занят"),
    "uniq_api_source_code": ("code", "Источник с таким кодом уже есть"),
    "uniq_app_setting_setting_key": ("key", "Параметр уже существует"),
    "uniq_user_role_code": ("code", "Роль с таким кодом уже есть"),
    "uniq_venue_city_name_address": ("name", "Площадка с таким названием и адресом в этом городе уже есть"),
    "uniq_venue_source_external": ("external_id", "Площадка из этого источника уже загружена"),
    "uniq_event_source_external": ("external_id", "Мероприятие из этого источника уже загружено"),
    "uniq_interest_category_name": ("name", "Такое название уже есть"),
    "uniq_order_item_order_ticket_type": ("ticket_type_id", "Тип билета в заказе указан дважды"),
    "uniq_subscription_user_category": ("category_id", "Вы уже подписаны на эту категорию"),
    "uniq_subscription_user_interest": ("interest_id", "Вы уже подписаны на этот интерес"),
    "uniq_subscription_user_venue": ("venue_id", "Вы уже подписаны на эту площадку"),
    "uniq_subscription_user_organizer": ("organizer_id", "Вы уже подписаны на этого организатора"),
    "uniq_user_interest_user_interest": ("interest_id", "Интерес уже выбран"),
    "uniq_event_interest_event_interest": ("interest_id", "Интерес уже привязан к мероприятию"),
    "uniq_recommendation_user_event": ("event_id", "Рекомендация уже существует"),
    "uniq_api_cache_source_key": ("cache_key", "Запись кеша уже существует"),
    "uniq_sync_operation_client_uuid": ("client_uuid", "Операция с таким идентификатором уже принята"),
    "uniq_ticket_ticket_code": ("ticket_code", "Код билета уже занят"),
    "chk_event_dates_correct": ("end_at", "Окончание должно быть позже начала"),
    "chk_event_age_limit": ("age_limit", "Возрастное ограничение: 0, 6, 12, 16 или 18"),
    "chk_event_title_raw_length": ("title", "Название — не длиннее 200 символов до удаления пробелов"),
    "chk_event_local_title_length": ("title", "Название — от 5 до 120 символов"),
    "chk_event_local_description_length": ("description", "Опишите мероприятие подробнее (от 20 символов)"),
    "chk_event_external_title_length": ("title", "Название внешнего мероприятия не задано"),
    "chk_ticket_type_price_nonnegative": ("price", "Цена не может быть отрицательной"),
    "chk_ticket_type_quantity_total_positive": ("quantity_total", "Количество билетов должно быть больше нуля"),
    "chk_ticket_type_quantity_available_range": ("quantity_total", "Остаток билетов выходит за допустимые пределы"),
    "chk_ticket_type_sales_period": ("sales_end_at", "Окончание продаж должно быть позже начала"),
    "chk_ticket_type_max_per_order": ("max_per_order", "Максимум билетов в заказе: от 1 до 20"),
    "chk_user_account_login_format": ("login", "Логин: 3–20 символов (латиница, цифры, _)"),
    "chk_user_account_email_format": ("email", "Некорректный адрес электронной почты"),
    "chk_user_account_phone_format": ("phone", "Телефон в формате +79991234567"),
    "chk_review_content_length": ("content", "Текст отзыва: от 20 до 1000 символов"),
    "chk_review_rating_range": ("rating", "Оценка: от 1 до 5"),
    "chk_venue_capacity_positive": ("capacity", "Вместимость должна быть больше нуля"),
    "chk_subscription_single_target": ("target", "Нужно указать ровно один объект подписки"),
    "chk_user_interest_weight_range": ("weight", "Степень интереса: от 1 до 5"),
}


class ApiError(Exception):
    """Ошибка прикладного уровня; превращается в ответ problem+json."""

    def __init__(self, status: int, code: str, title: Optional[str] = None, detail: Optional[str] = None,
                 errors: Optional[List[Dict[str, Any]]] = None, headers: Optional[Dict[str, str]] = None,
                 extra: Optional[Dict[str, Any]] = None):
        super().__init__(detail or title or code)
        self.extra = extra or {}
        self.status = status
        self.code = code
        self.title = title or HTTP_TITLES.get(status, "Ошибка")
        self.detail = detail
        self.errors = errors
        self.headers = headers or {}


def ua_error(code: str, detail: Optional[str] = None, status: Optional[int] = None) -> ApiError:
    """Ошибка с прикладным кодом UAxxx (как у функций БД)."""
    st, title = UA_ERRORS[code]
    return ApiError(status or st, code, title, detail)


def unauthorized(detail: str = "Требуется вход в систему", code: str = "unauthorized") -> ApiError:
    return ApiError(401, code, HTTP_TITLES[401], detail, headers={"WWW-Authenticate": "Bearer"})


def forbidden(detail: str = "Недостаточно прав для этого действия", code: str = "forbidden") -> ApiError:
    return ApiError(403, code, HTTP_TITLES[403], detail)


_FEMININE_SOFT = {"запись", "роль"}


def _not_found_phrase(what: str) -> str:
    """«Мероприятие не найдено», «Заказ не найден», «Площадка не найдена»: окончание по роду первого слова."""
    first = what.strip().split()[0].lower() if what.strip() else ""
    if first.endswith(("а", "я")) or first in _FEMININE_SOFT:
        return "%s не найдена" % what
    if first.endswith(("о", "е", "ё")):
        return "%s не найдено" % what
    return "%s не найден" % what


def not_found(what: str = "Запись", code: str = "not_found") -> ApiError:
    return ApiError(404, code, HTTP_TITLES[404], _not_found_phrase(what))


def conflict(detail: str, code: str = "conflict") -> ApiError:
    return ApiError(409, code, HTTP_TITLES[409], detail)


def unprocessable(detail: str, field: Optional[str] = None, code: str = "validation_error") -> ApiError:
    errors = [{"field": field, "message": detail}] if field else None
    return ApiError(422, code, HTTP_TITLES[422], detail, errors=errors)


def bad_request(detail: str, code: str = "bad_request") -> ApiError:
    return ApiError(400, code, HTTP_TITLES[400], detail)


def problem_body(status: int, code: str, title: str, detail: Optional[str], request_id: Optional[str],
                 errors: Optional[List[Dict[str, Any]]] = None, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "type": ERROR_BASE_URL + code,
        "title": title,
        "status": status,
        "code": code,
    }
    if detail:
        body["detail"] = detail
    if errors:
        body["errors"] = errors
    if extra:
        body.update(extra)
    body["request_id"] = request_id
    return body


def problem_response(request: Optional[Request], err: ApiError) -> JSONResponse:
    rid = getattr(request.state, "request_id", None) if request is not None else None
    headers = dict(err.headers or {})
    if rid:
        headers.setdefault("X-Request-ID", rid)
    return JSONResponse(problem_body(err.status, err.code, err.title, err.detail, rid, err.errors, err.extra),
                        status_code=err.status, media_type=PROBLEM_JSON, headers=headers or None)


def sqlstate_of(exc: BaseException) -> Optional[str]:
    orig = getattr(exc, "orig", exc)
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def translate_db_error(exc: DBAPIError) -> ApiError:
    """Преобразует ошибку PostgreSQL в ApiError (таблица К.1)."""
    orig = getattr(exc, "orig", None)
    state = sqlstate_of(exc) or ""
    diag = getattr(orig, "diag", None)
    primary = getattr(diag, "message_primary", None) if diag is not None else None
    constraint = getattr(diag, "constraint_name", None) if diag is not None else None
    detail_text = getattr(diag, "message_detail", None) if diag is not None else None

    if state in UA_ERRORS:
        status, title = UA_ERRORS[state]
        return ApiError(status, state, title, primary)
    if state == "23505":
        field, text = CONSTRAINT_MESSAGES.get(constraint or "", (None, "Такая запись уже существует"))
        return ApiError(409, "unique_violation", HTTP_TITLES[409], text, errors=[{"field": field, "message": text}] if field else None)
    if state == "23503":
        if detail_text and "is still referenced" in detail_text:
            text = "Запись используется в других данных и не может быть удалена"
        else:
            text = "Указана несуществующая связанная запись"
        return ApiError(409, "foreign_key_violation", HTTP_TITLES[409], text)
    if state == "23514":
        field, text = CONSTRAINT_MESSAGES.get(constraint or "", (None, "Значение нарушает ограничение %s" % (constraint or "базы данных")))
        return ApiError(422, "check_violation", HTTP_TITLES[422], text, errors=[{"field": field, "message": text}] if field else None)
    if state == "23502":
        column = getattr(diag, "column_name", None) if diag is not None else None
        return ApiError(422, "not_null_violation", HTTP_TITLES[422], "Не заполнено обязательное поле%s" % (" «%s»" % column if column else ""),
                        errors=[{"field": column, "message": "Поле обязательно"}] if column else None)
    if state.startswith("22"):
        return ApiError(422, "data_exception", HTTP_TITLES[422], "Значение имеет недопустимый формат или размер")
    if state in ("40001", "40P01"):
        return ApiError(503, state, HTTP_TITLES[503], "Конфликт параллельных операций, повторите запрос", headers={"Retry-After": "1"})
    if state == "57014":
        return ApiError(503, "query_timeout", HTTP_TITLES[503], "Запрос выполнялся слишком долго", headers={"Retry-After": "5"})
    if state == "" and isinstance(exc, OperationalError):
        return ApiError(503, "db_unavailable", HTTP_TITLES[503], "База данных временно недоступна", headers={"Retry-After": "5"})
    if state.startswith("08") or state.startswith("57P") or state.startswith("53"):
        return ApiError(503, "db_unavailable", HTTP_TITLES[503], "База данных временно недоступна", headers={"Retry-After": "5"})
    return ApiError(500, "db_error", HTTP_TITLES[500], None)


_PYDANTIC_MESSAGES = {
    "missing": "Поле обязательно",
    "string_too_short": "Слишком короткое значение (минимум {min_length} симв.)",
    "string_too_long": "Слишком длинное значение (максимум {max_length} симв.)",
    "greater_than": "Значение должно быть больше {gt}",
    "greater_than_equal": "Значение должно быть не меньше {ge}",
    "less_than": "Значение должно быть меньше {lt}",
    "less_than_equal": "Значение должно быть не больше {le}",
    "int_parsing": "Ожидается целое число",
    "int_type": "Ожидается целое число",
    "float_parsing": "Ожидается число",
    "decimal_parsing": "Ожидается число",
    "decimal_max_places": "Не более {decimal_places} знаков после запятой",
    "decimal_max_digits": "Слишком много цифр в числе",
    "decimal_whole_digits": "Слишком много цифр в целой части числа",
    "finite_number": "Ожидается конечное число",
    "bool_parsing": "Ожидается значение true или false",
    "bool_type": "Ожидается значение true или false",
    "float_type": "Ожидается число",
    "decimal_type": "Ожидается число",
    "int_from_float": "Ожидается целое число",
    "datetime_parsing": "Ожидается дата и время в формате ISO 8601",
    "datetime_from_date_parsing": "Ожидается дата и время в формате ISO 8601",
    "date_parsing": "Ожидается дата в формате ГГГГ-ММ-ДД",
    "date_from_datetime_parsing": "Ожидается дата в формате ГГГГ-ММ-ДД",
    "json_invalid": "Некорректный JSON",
    "model_attributes_type": "Ожидается объект",
    "dict_type": "Ожидается объект",
    "list_type": "Ожидается список",
    "string_type": "Ожидается строка",
    "too_short": "Список слишком короткий (минимум {min_length})",
    "too_long": "Список слишком длинный (максимум {max_length})",
    "string_pattern_mismatch": "Значение не соответствует формату",
    "literal_error": "Недопустимое значение; допустимо: {expected}",
    "enum": "Недопустимое значение; допустимо: {expected}",
    "uuid_parsing": "Некорректный идентификатор UUID",
    "extra_forbidden": "Неизвестное поле",
}


def _pydantic_message(err: Dict[str, Any]) -> str:
    template = _PYDANTIC_MESSAGES.get(err.get("type", ""))
    ctx = err.get("ctx") or {}
    if template:
        try:
            return template.format(**{k: v for k, v in ctx.items()})
        except (KeyError, IndexError):
            return template.split("{")[0].strip() or template
    if err.get("type", "").startswith("value_error"):
        msg = str(err.get("msg", ""))
        return msg[len("Value error, "):] if msg.startswith("Value error, ") else msg
    return str(err.get("msg", "Недопустимое значение"))


_REQUEST_PARTS = ("body", "query", "path", "header", "cookie")


def validation_errors(exc: Any) -> List[Dict[str, Any]]:
    """Ошибки полей в виде [{field, message}] из RequestValidationError (запрос) или pydantic.ValidationError (модель).

    У ошибки запроса путь к полю начинается с указания, откуда пришло значение: ("body", "path"), ("query", "page"). Это первое слово
    отбрасывается — клиенту нужно имя поля. Отбрасывается именно первое: поле тела может само называться `path` или `body`, и если
    убирать такие слова из любого места пути, ошибка придёт без имени поля. У ошибки модели такого указания нет, там путь — это уже поля."""
    from_request = isinstance(exc, RequestValidationError)
    result = []
    for err in exc.errors():
        loc = list(err.get("loc", ()))
        if from_request and loc and loc[0] in _REQUEST_PARTS:
            loc = loc[1:]
        result.append({"field": ".".join(str(p) for p in loc) or None, "message": _pydantic_message(err)})
    return result


def invalid_fields(errors: List[Dict[str, Any]]) -> ApiError:
    """422 со списком ошибок полей; в detail — первые три, чтобы ответ читался и без разбора списка."""
    detail = "; ".join("%s: %s" % (e["field"], e["message"]) if e["field"] else e["message"] for e in errors[:3])
    return ApiError(422, "validation_error", HTTP_TITLES[422], detail or None, errors=errors)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError):
        return problem_response(request, exc)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        return problem_response(request, invalid_fields(validation_errors(exc)))

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        status = exc.status_code
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed", 413: "payload_too_large",
                415: "unsupported_media", 429: "rate_limited"}.get(status, "http_%d" % status)
        detail = exc.detail if isinstance(exc.detail, str) and exc.detail not in ("Not Found", "Method Not Allowed") else None
        if status == 404 and detail is None:
            detail = "Ресурс не найден"
        return problem_response(request, ApiError(status, code, HTTP_TITLES.get(status, "Ошибка"), detail, headers=dict(exc.headers or {})))

    @app.exception_handler(DBAPIError)
    async def _db(request: Request, exc: DBAPIError):
        err = translate_db_error(exc)
        if err.status >= 500:
            # Сообщение/DETAIL драйвера может содержать значения параметров и секреты.
            log.error("Ошибка БД SQLSTATE=%s", sqlstate_of(exc), extra={"request_id": getattr(request.state, "request_id", None)})
        return problem_response(request, err)

    @app.exception_handler(PoolTimeoutError)
    async def _pool(request: Request, exc: PoolTimeoutError):
        log.error("Нет свободных соединений с БД", extra={"request_id": getattr(request.state, "request_id", None)})
        return problem_response(request, ApiError(503, "db_busy", HTTP_TITLES[503], "Сервер перегружен, повторите запрос позже",
                                                  headers={"Retry-After": "2"}))

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("Необработанная ошибка: %s", exc, extra={"request_id": getattr(request.state, "request_id", None)})
        return problem_response(request, ApiError(500, "internal_error", HTTP_TITLES[500], "Произошла внутренняя ошибка; сообщите номер запроса администратору"))


_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def valid_request_id(value: Optional[str]) -> bool:
    return bool(value and _ID_RE.match(value))
