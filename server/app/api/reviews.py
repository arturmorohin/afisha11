"""Отзывы и модерация (приложение Г.6, методы 58–63)."""
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request, Response

from ..core.deps import CurrentUser, guard
from ..core.errors import not_found
from ..core.etag import check_if_match
from ..core.pagination import PageParams, page_params, respond
from ..db.session import run_tx
from ..schemas.common import Page, errs
from ..schemas.reviews import DecisionIn, ModerationDetail, QueueItem, ReviewIn, ReviewOut
from ..services import reviews

router = APIRouter(tags=["Отзывы"])
moderation = APIRouter(prefix="/moderation", tags=["Модерация отзывов"])


# ---------------------------------------------------------------- 58. Мои отзывы

@router.get("/me/reviews", response_model=Page[ReviewOut], summary="Мои отзывы со статусами модерации", responses=errs(401, 422))
def list_my_reviews(
    status: Optional[str] = Query(None, description="pending, approved или rejected; можно несколько через запятую"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("U")),
):
    """У отклонённого отзыва есть причина (`reject_reason`). Сортировка: `created_at`, `updated_at`, `rating`."""
    return respond(run_tx(lambda c: reviews.my_reviews(c, user.id, params, status), readonly=True), params)


# ---------------------------------------------------------------- 59. Создать или изменить свой отзыв

@router.put("/events/{event_id}/reviews/me", response_model=ReviewOut, summary="Создать или изменить свой отзыв",
            responses={**errs(401, 403, 404, 409, 422), 201: {"model": ReviewOut, "description": "Отзыв создан и отправлен на модерацию"}})
def put_my_review(event_id: int, body: ReviewIn, response: Response, user: CurrentUser = Depends(guard("U", "review", "write"))):
    """Отзыв можно оставить после покупки билета (UA020) и после начала мероприятия (UA021). Один отзыв на мероприятие:
    повторный запрос изменяет его. Новый и изменённый отзыв получает статус `pending`; повтор без изменений текста и
    оценки статус не меняет. Одобренный отзыв после правки снова проходит модерацию."""
    review, created = run_tx(lambda c: reviews.upsert_my_review(c, user.id, event_id, body.rating, body.content), user_id=user.id, ip=user.ip)
    if created:
        response.status_code = 201
        response.headers["Location"] = "/api/v1/events/%d/reviews/me" % event_id
    return review


# ---------------------------------------------------------------- 60. Удалить свой отзыв

@router.delete("/events/{event_id}/reviews/me", status_code=204, summary="Удалить свой отзыв (мягкое удаление)", responses=errs(401, 404))
def delete_my_review(event_id: int, user: CurrentUser = Depends(guard("U", "review", "write"))):
    """Рейтинг мероприятия пересчитывается. После удаления можно написать новый отзыв."""
    if not run_tx(lambda c: reviews.delete_my_review(c, user.id, event_id), user_id=user.id, ip=user.ip):
        raise not_found("Отзыв")
    return Response(status_code=204)


# ---------------------------------------------------------------- 61. Очередь модерации

@moderation.get("/reviews", response_model=Page[QueueItem], summary="Очередь модерации: статус, мероприятие, период", responses=errs(401, 403, 422))
def moderation_queue(
    status: Optional[str] = Query(None, description="По умолчанию pending. Допустимо: pending, approved, rejected (можно несколько "
                                                   "через запятую) или all"),
    event_id: Optional[int] = Query(None, ge=1, description="Отзывы на мероприятие"),
    date_from: Optional[str] = Query(None, description="Отзыв написан не раньше: ГГГГ-ММ-ДД или момент ISO 8601"),
    date_to: Optional[str] = Query(None, description="Отзыв написан не позже: ГГГГ-ММ-ДД (включая весь день) или момент ISO 8601"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("M", "review", "moderate")),
):
    """Ожидающие отзывы — в порядке поступления (старые первыми); история решений — недавние первыми."""
    return respond(run_tx(lambda c: reviews.queue_page(c, params, status, event_id, date_from, date_to), readonly=True), params)


# ---------------------------------------------------------------- 62. Отзыв с контекстом

@moderation.get("/reviews/{review_id}", response_model=ModerationDetail, summary="Отзыв на проверке с контекстом",
                responses=errs(401, 403, 404))
def moderation_review(review_id: int, response: Response, user: CurrentUser = Depends(guard("M", "review", "moderate"))):
    """Текст, автор (его прежние отзывы), подтверждение покупки, мероприятие с рейтингом и допустимые решения. Ответ содержит
    ETag: передайте его в `If-Match` при решении, чтобы не одобрить отзыв, который автор успел изменить."""
    row = run_tx(lambda c: reviews.detail(c, review_id, user.id), readonly=True)
    response.headers["ETag"] = reviews.review_etag(row)
    return row


# ---------------------------------------------------------------- 63. Решение

@moderation.post("/reviews/{review_id}/decision", response_model=QueueItem, summary="Решение: approved или rejected (с причиной)",
                 responses=errs(401, 403, 404, 409, 412, 422))
def moderation_decision(review_id: int, body: DecisionIn, request: Request, user: CurrentUser = Depends(guard("M", "review", "moderate"))):
    """Одобрить можно ожидающий отзыв, отклонить — ожидающий или одобренный (причина от 5 знаков). Отклонённый отзыв
    снова попадает в очередь только после правки автором. Автор получает уведомление о решении. Свой отзыв модерировать
    нельзя. С заголовком `If-Match` решение применяется, только если отзыв не менялся (иначе 412)."""
    return run_tx(lambda c: reviews.decide(c, user, review_id, body.decision, body.reason, lambda etag: check_if_match(request, etag)),
                  user_id=user.id, ip=user.ip)
