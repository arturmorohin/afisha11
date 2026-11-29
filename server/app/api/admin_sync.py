"""Чтение состояния и очереди синхронизации (F38)."""
from typing import Annotated, Any, Dict, List, Optional
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response
from pydantic import BaseModel, Field

from ..core.deps import CurrentUser, check_admin_network, guard
from ..core.pagination import PageParams, page_params, parse_choices, respond
from ..db.session import run_tx
from ..schemas.common import Page, errs
from ..schemas.sync import ENTITY_TYPES, OPERATIONS, STATUSES, ResolveIn, SyncRunIn
from ..services import admin_sync, external_sync

router = APIRouter(prefix='/admin/sync', tags=['Администрирование: синхронизация'], dependencies=[Depends(check_admin_network)])


class Counts(BaseModel):
    pending: int
    conflict: int
    failed: int
    applied: int
    discarded: int


class SyncStatus(BaseModel):
    counts: Counts
    last_sync_at: Optional[datetime]
    sources: List[Dict[str, Any]]
    sources_total: int
    runs: List[Dict[str, Any]]
    runs_scope: str = Field(description='Состояние последних запусков хранится только в текущем процессе')


class QueueItem(BaseModel):
    id: int
    user_id: int
    user_login: str
    client_uuid: UUID
    device_id: Optional[str]
    entity_type: str
    entity_id: Optional[int]
    operation: str
    payload: Dict[str, Any]
    client_updated_at: datetime
    status: str
    conflict_resolution: Optional[str]
    error_message: Optional[str]
    received_at: datetime
    processed_at: Optional[datetime]


@router.get('/status', response_model=SyncStatus, summary='Состояние синхронизации', responses=errs(401, 403))
def status(response: Response, user: CurrentUser = Depends(guard('A'))):
    """Счётчики очереди и состояние источников из БД; последние запуски видны только в текущем процессе."""
    response.headers['Cache-Control'] = 'no-store'
    return run_tx(admin_sync.status, readonly=True, isolation='REPEATABLE READ')


@router.get('/queue', response_model=Page[QueueItem], summary='Очередь операций всех пользователей', responses=errs(401, 403, 422))
def queue(response: Response, status: Optional[str] = Query(None, description='Статусы через запятую'),
          entity_type: Optional[str] = Query(None, description='Типы сущностей через запятую'),
          user_id: Optional[int] = Query(None, ge=1), operation: Optional[str] = Query(None),
          params: PageParams = Depends(page_params), user: CurrentUser = Depends(guard('A'))):
    statuses = parse_choices(status, STATUSES, 'status')
    types = parse_choices(entity_type, ENTITY_TYPES, 'entity_type')
    ops = parse_choices(operation, OPERATIONS, 'operation')
    if len(ops) > 1:
        from ..core.errors import unprocessable
        raise unprocessable('Укажите одну операцию', 'operation')
    result = run_tx(lambda c: admin_sync.queue(c, params, statuses, types, user_id, ops[0] if ops else None),
                    readonly=True, isolation='REPEATABLE READ')
    returned = respond(result, params)
    if isinstance(returned, Response):
        returned.headers['Cache-Control'] = 'no-store'
    else:
        response.headers['Cache-Control'] = 'no-store'
    return returned


class OperationResult(BaseModel):
    id: int
    status: str
    conflict_resolution: Optional[str] = None
    duplicate: bool


@router.post('/operations/{operation_id}/resolve', response_model=OperationResult, summary='Разрешить конфликт',
             responses=errs(401, 403, 404, 409, 422))
def resolve(operation_id: Annotated[int, Path(ge=1)], body: ResolveIn, user: CurrentUser = Depends(guard('A'))):
    """Только conflict → discarded (server_wins) или → applied (client_wins). Применение идёт от автора с актуальными правами.

    Если применять нельзя, конфликт сохраняется и возвращается 409. Повтор того же решения возвращает duplicate=true.
    """
    return run_tx(lambda c: admin_sync.change(c, user, operation_id, 'resolve', body.resolution, body.comment), user_id=user.id, ip=user.ip)


@router.post('/operations/{operation_id}/retry', response_model=OperationResult, summary='Поставить ошибочную операцию на повтор',
             responses=errs(401, 403, 404, 409))
def retry(operation_id: Annotated[int, Path(ge=1)], user: CurrentUser = Depends(guard('A'))):
    """Только failed → pending; повтор пока pending безопасен. Планировщик повторяет операцию от имени автора."""
    return run_tx(lambda c: admin_sync.change(c, user, operation_id, 'retry'), user_id=user.id, ip=user.ip)


@router.post('/operations/{operation_id}/discard', response_model=OperationResult, summary='Отбросить ошибочную операцию',
             responses=errs(401, 403, 404, 409))
def discard(operation_id: Annotated[int, Path(ge=1)], user: CurrentUser = Depends(guard('A'))):
    """Только failed → discarded; повтор возвращает duplicate=true."""
    return run_tx(lambda c: admin_sync.change(c, user, operation_id, 'discard'), user_id=user.id, ip=user.ip)


class StartResult(BaseModel):
    id: int
    source: str
    mode: str
    status: str
    started_at: datetime
    runs_scope: str = 'process'


@router.post('/run', response_model=StartResult, status_code=202, summary='Запустить загрузку внешнего источника',
             responses=errs(401, 403, 404, 409, 422))
def run(body: SyncRunIn, user: CurrentUser = Depends(guard('A'))):
    """Фоновая загрузка KudaGo. incremental использует свежий кеш, full обращается к источнику без него.

    Один запуск источника в одной БД между процессами; параллельный запрос возвращает 409. Состояние текущего
    запуска и номер доступны только в текущем процессе; итоги сохраняются в БД. Если запуск не поставлен в пул,
    блокировка освобождается. Запрос запуска и итог записываются в аудит без входных данных или секретов.
    """
    run = external_sync.start(body.source, mode=body.mode, cities=body.cities,
                              days=body.days if body.days is not None else external_sync.DEFAULT_DAYS,
                              max_pages=body.max_pages if body.max_pages is not None else external_sync.DEFAULT_PAGES,
                              user_id=user.id, audit_request=True, ip=user.ip)
    return {'id': run.id, 'source': run.source, 'mode': run.mode, 'status': run.status,
            'started_at': run.started_at, 'runs_scope': 'process'}
