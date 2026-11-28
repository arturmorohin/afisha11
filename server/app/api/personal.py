"""Личные данные пользователя (приложение Г.4, методы 33–49): избранное, подписки, рекомендации, уведомления, фильтры."""
from typing import List, Optional

from fastapi import APIRouter, Depends, Query, Request, Response

from ..core.context import get_context
from ..core.deps import CurrentUser, guard
from ..core.errors import ApiError, HTTP_TITLES, not_found, unprocessable
from ..core.pagination import PageParams, page_of, page_params, respond
from ..core.ratelimit import SlidingWindowLimiter
from ..db.session import run_tx
from ..schemas.catalog import RecommendationCard
from ..schemas.common import Page, errs
from ..schemas.personal import (FavoriteEventCard, FavoriteOut, FilterIn, FilterOut, FILTER_SCREENS, NOTIFICATION_TYPES,
                                NotificationOut, RefreshOut, SubscriptionIn, SubscriptionOut, SubscriptionPatch,
                                UnreadCountOut, UpdatedOut)
from ..services import personal, recommendations

router = APIRouter(prefix="/me", tags=["Личные данные"])

# Пересчёт рекомендаций — тяжёлый запрос: не чаще 3 раз в минуту на пользователя
_refresh_limiter = SlidingWindowLimiter(limit=3, window=60.0)


# ---------------------------------------------------------------- 33–35. Избранное

@router.get("/favorites", response_model=Page[FavoriteEventCard], summary="Избранные мероприятия", responses=errs(401))
def list_favorites(params: PageParams = Depends(page_params), user: CurrentUser = Depends(guard("U"))):
    """Новые добавления первыми. Сортировка: `sort=-added_at`, `start_at`, `title`, `rating_avg`, `price_min`."""
    return respond(run_tx(lambda c: personal.favorites_page(c, user.id, params), readonly=True), params)


@router.put("/favorites/{event_id}", response_model=FavoriteOut, summary="Добавить в избранное (идемпотентно)", responses=errs(401, 404))
def add_favorite(event_id: int, user: CurrentUser = Depends(guard("U"))):
    """Повторный вызов не создаёт дубликата и возвращает исходное время добавления — поэтому «Отменить» в уведомлении
    после удаления просто повторяет этот запрос."""
    return run_tx(lambda c: personal.add_favorite(c, user.id, event_id), user_id=user.id, ip=user.ip)


@router.delete("/favorites/{event_id}", status_code=204, summary="Убрать из избранного", responses=errs(401))
def remove_favorite(event_id: int, user: CurrentUser = Depends(guard("U"))):
    """Идемпотентно: если мероприятия в избранном нет, ответ тот же (204)."""
    run_tx(lambda c: personal.remove_favorite(c, user.id, event_id), user_id=user.id, ip=user.ip)
    return Response(status_code=204)


# ---------------------------------------------------------------- 36–39. Подписки

@router.get("/subscriptions", response_model=Page[SubscriptionOut], summary="Подписки: категория, интерес, площадка, организатор",
            responses=errs(401, 422))
def list_subscriptions(
    target_type: Optional[str] = Query(None, description="category, interest, venue или organizer"),
    is_active: Optional[bool] = Query(None, description="Только включённые или только выключенные"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("U")),
):
    return respond(run_tx(lambda c: personal.subscriptions_page(c, user.id, params, target_type, is_active), readonly=True), params)


@router.post("/subscriptions", response_model=SubscriptionOut, status_code=201, summary="Создать подписку (ровно одна цель)",
             responses=errs(401, 409, 422))
def create_subscription(body: SubscriptionIn, response: Response, user: CurrentUser = Depends(guard("U"))):
    """Укажите одну из целей: `category_id`, `interest_id`, `venue_id` или `organizer_id`. Повторная подписка на ту же
    цель — 409."""
    created = run_tx(lambda c: personal.create_subscription(c, user.id, body.model_dump()), user_id=user.id, ip=user.ip)
    response.headers["Location"] = "/api/v1/me/subscriptions/%d" % created["id"]
    return created


@router.patch("/subscriptions/{subscription_id}", response_model=SubscriptionOut, summary="Включить или выключить подписку",
              responses=errs(401, 404, 422))
def update_subscription(subscription_id: int, body: SubscriptionPatch, user: CurrentUser = Depends(guard("U"))):
    return run_tx(lambda c: personal.update_subscription(c, user.id, subscription_id, body.model_dump(exclude_unset=True)),
                  user_id=user.id, ip=user.ip)


@router.delete("/subscriptions/{subscription_id}", status_code=204, summary="Удалить подписку", responses=errs(401, 404))
def delete_subscription(subscription_id: int, user: CurrentUser = Depends(guard("U"))):
    if not run_tx(lambda c: personal.delete_subscription(c, user.id, subscription_id), user_id=user.id, ip=user.ip):
        raise not_found("Подписка")
    return Response(status_code=204)


# ---------------------------------------------------------------- 40–42. Рекомендации

@router.get("/recommendations", response_model=Page[RecommendationCard], summary="Персональные рекомендации с обоснованием",
            responses=errs(401))
def list_recommendations(params: PageParams = Depends(page_params), user: CurrentUser = Depends(guard("U"))):
    """Балл и причина каждой рекомендации (`reason`, `reason_text`). Кеш живёт `recommendation_ttl_min` минут и при
    устаревании пересчитывается при чтении; скрытые пользователем мероприятия не возвращаются."""
    def tx(conn):
        page = recommendations.list_for_user(conn, user.id, params.page_size, params.offset)
        return page_of(page["items"], page["total"], params)

    return respond(run_tx(tx, user_id=user.id, ip=user.ip), params)


@router.post("/recommendations/refresh", response_model=RefreshOut, summary="Пересчитать рекомендации",
             responses={**errs(401), 429: {"description": "Не чаще 3 раз в минуту"}})
def refresh_recommendations(user: CurrentUser = Depends(guard("U"))):
    ok, _, retry = _refresh_limiter.hit("refresh:%d" % user.id)
    if not ok:
        raise ApiError(429, "rate_limited", HTTP_TITLES[429], "Рекомендации можно пересчитывать не чаще 3 раз в минуту",
                       headers={"Retry-After": str(retry)})

    def tx(conn):
        recommendations.invalidate(conn, user.id)
        return {"count": recommendations.refresh(conn, user.id)}

    return run_tx(tx, user_id=user.id, ip=user.ip)


@router.post("/recommendations/{event_id}/dismiss", status_code=204, summary="Скрыть рекомендацию («Не интересно»)",
             responses=errs(401, 404))
def dismiss_recommendation(event_id: int, user: CurrentUser = Depends(guard("U"))):
    """Скрытое мероприятие не возвращается ни в списке, ни при следующих пересчётах."""
    run_tx(lambda c: personal.dismiss_recommendation(c, user.id, event_id), user_id=user.id, ip=user.ip)
    return Response(status_code=204)


# ---------------------------------------------------------------- 43–46. Уведомления

@router.get("/notifications", response_model=Page[NotificationOut], summary="Журнал уведомлений, фильтр «непрочитанные»",
            responses=errs(401, 422))
def list_notifications(
    unread: bool = Query(False, description="Только непрочитанные"),
    type: Optional[str] = Query(None, description="Тип: " + ", ".join(NOTIFICATION_TYPES)),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("U")),
):
    if type is not None and type not in NOTIFICATION_TYPES:
        raise unprocessable("Тип уведомления: " + ", ".join(NOTIFICATION_TYPES), "type")
    return respond(run_tx(lambda c: personal.notifications_page(c, user.id, params, unread, type), readonly=True), params)


@router.get("/notifications/unread-count", response_model=UnreadCountOut, summary="Число непрочитанных для значка в шапке",
            responses=errs(401))
def unread_count(user: CurrentUser = Depends(guard("U"))):
    return {"count": run_tx(lambda c: personal.unread_count(c, user.id), readonly=True)}


@router.post("/notifications/read-all", response_model=UpdatedOut, summary="Отметить все прочитанными", responses=errs(401))
def read_all(user: CurrentUser = Depends(guard("U"))):
    return {"updated": run_tx(lambda c: personal.mark_all_read(c, user.id), user_id=user.id, ip=user.ip)}


@router.post("/notifications/{notification_id}/read", response_model=NotificationOut, summary="Отметить прочитанным",
             responses=errs(401, 404))
def read_one(notification_id: int, user: CurrentUser = Depends(guard("U"))):
    return run_tx(lambda c: personal.mark_read(c, user.id, notification_id), user_id=user.id, ip=user.ip)


# ---------------------------------------------------------------- 47–49. Сохранённые фильтры

@router.get("/filters", response_model=List[FilterOut], summary="Сохранённые фильтры экрана", responses=errs(401, 422))
def list_filters(screen: Optional[str] = Query(None, description="Экран: " + ", ".join(FILTER_SCREENS)),
                 user: CurrentUser = Depends(guard("U"))):
    if screen is not None and screen not in FILTER_SCREENS:
        raise unprocessable("Экран: " + ", ".join(FILTER_SCREENS), "screen")
    return run_tx(lambda c: personal.list_filters(c, user.id, screen), readonly=True)


@router.post("/filters", response_model=FilterOut, status_code=201, summary="Сохранить фильтр", responses=errs(401, 409, 422))
def save_filter(body: FilterIn, response: Response, user: CurrentUser = Depends(guard("U"))):
    """Название уникально в пределах экрана пользователя. Фильтр с `is_default = true` становится единственным
    фильтром по умолчанию для экрана."""
    created = run_tx(lambda c: personal.save_filter(c, user.id, body.model_dump()), user_id=user.id, ip=user.ip)
    response.headers["Location"] = "/api/v1/me/filters/%d" % created["id"]
    return created


@router.delete("/filters/{filter_id}", status_code=204, summary="Удалить сохранённый фильтр", responses=errs(401, 404))
def delete_filter(filter_id: int, user: CurrentUser = Depends(guard("U"))):
    if not run_tx(lambda c: personal.delete_filter(c, user.id, filter_id), user_id=user.id, ip=user.ip):
        raise not_found("Фильтр")
    return Response(status_code=204)
