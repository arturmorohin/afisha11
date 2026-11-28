"""Синхронизация клиента (приложение Г.11, методы 136–138): отправка офлайн-очереди, получение изменений сервера, статусы операций."""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query

from ..core.deps import CurrentUser, guard
from ..core.pagination import PageParams, page_params, respond
from ..db.session import run_tx
from ..schemas.common import errs
from ..schemas.sync import ENTITY_TYPES, OperationsPage, PullOut, PushIn, PushOut, STATUSES, aware
from ..services import sync_pull, sync_queue

router = APIRouter(prefix="/sync", tags=["Синхронизация клиента"])


@router.post("/push", response_model=PushOut, summary="Отправить накопленные офлайн-изменения (идемпотентно по client_uuid)",
             responses={**errs(401, 422), 503: {"description": "Сбой сервера или БД посреди пачки: повторите всю пачку целиком"}})
def push(body: PushIn, user: CurrentUser = Depends(guard("U"))):
    """Операции применяются по порядку, **каждая в своей транзакции**: ошибка одной не влияет на остальные. В ответе — результат по
    каждой операции в том же порядке:

    * `applied` — применена (если она ничего не изменила, например объект уже был в нужном состоянии, в `message` есть пометка);
    * `conflict` — общий объект (мероприятие, справочник, отзыв) на сервере изменил другой пользователь позже `client_updated_at`;
      операция ждёт решения администратора, а серверная версия сохранена в её содержимом под ключом `_server`;
    * `failed` — отклонена, причина в `message` (права, поля, несуществующий объект, часы клиента опережают сервер больше чем на 5 минут);
    * `pending` — принята и ждёт обработки.

    **Повторная отправка безопасна**: операция опознаётся по `client_uuid`, вторая отправка возвращает прежний результат с
    `duplicate: true`. Если `client_uuid` уже занят чужой операцией или этой же, но с другим содержимым, результат — `failed`
    без записи в очередь. Сбой сервера (503) — повторите всю пачку целиком.

    Для **личных данных** (избранное, подписки, интересы, профиль, скрытие рекомендаций) побеждает последнее изменение по
    `client_updated_at`, конфликтов нет: более старая операция, пришедшая позже, ничего не меняет. Содержимое операции — то же тело,
    что у обычного метода для этой сущности (см. таблицу в описании схемы `PushOperation`), и права проверяются те же. До 200
    операций, содержимое каждой до 64 КБ, запрос целиком до 2 МБ (общий предел сервера, иначе 413)."""
    return sync_queue.push(user, body)


@router.get("/pull", response_model=PullOut, summary="Изменения сервера после метки времени: мои данные, справочники, афиша",
            responses=errs(401, 422))
def pull(since: Optional[datetime] = Query(None, description="Метка `next_since` из прошлого ответа; без неё — полная загрузка. "
                                                              "Знак «+» часового пояса в адресе нужно кодировать как %2B"),
         city_id: Optional[int] = Query(None, ge=1, description="Только мероприятия и площадки этого города"),
         page: int = Query(1, ge=1, description="Страница афиши, с 1; личные данные и справочники приходят только с первой"),
         page_size: int = Query(100, ge=1, le=100, description="Мероприятий на странице"),
         user: CurrentUser = Depends(guard("U"))):
    """Что подтянуть в локальный кеш: **личные данные целиком** (избранное, подписки, интересы с весами, скрытые рекомендации),
    **справочники** (категории, города, интересы — целиком, если менялись; площадки — изменившиеся) и **афиша** — мероприятия,
    изменившиеся после метки, постранично. Ушедшие из афиши мероприятия приходят номерами (`removed_event_ids`). Если метки нет
    или она старше 30 суток, ответ — полная загрузка (`full: true`): локальную афишу нужно заменить, а не дополнить. Сохраните
    `next_since` с первой страницы и передайте в следующий запрос."""
    since = aware(since) if since is not None else None
    return run_tx(lambda c: sync_pull.pull(c, user.id, since, city_id, PageParams(page=page, page_size=page_size)), readonly=True)


@router.get("/operations", response_model=OperationsPage, summary="Статусы моих операций очереди, в том числе конфликты",
            responses=errs(401, 422))
def my_operations(status: Optional[str] = Query(None, description="Статусы через запятую: " + ", ".join(STATUSES)),
                  entity_type: Optional[str] = Query(None, description="Типы сущностей через запятую: " + ", ".join(ENTITY_TYPES)),
                  params: PageParams = Depends(page_params), user: CurrentUser = Depends(guard("U"))):
    """Операции текущего пользователя, новые первыми. `counts` — сколько операций ждёт обработки, в конфликте и с ошибкой (по
    всем страницам и независимо от фильтров): по нему клиент рисует индикатор. Сортировка: `received_at`, `client_updated_at`,
    `processed_at`, `id`."""
    return respond(run_tx(lambda c: sync_queue.my_operations(c, user.id, params, status, entity_type), readonly=True), params)
