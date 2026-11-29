"""Сводка администратора (F33, метод 98)."""
from typing import Any, Dict, List, Optional
from datetime import datetime

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from ..core.context import get_context
from ..core.deps import CurrentUser, check_admin_network, guard
from ..db.session import run_tx
from ..schemas.common import errs
from ..services import admin_dashboard
from .admin_audit import AuditItem

router = APIRouter(prefix='/admin', tags=['Администрирование: дашборд'], dependencies=[Depends(check_admin_network)])


class DashboardSummary(BaseModel):
    users_total: int
    users_blocked: int
    events_total: int
    events_published: int
    orders_24h: int
    revenue_24h: str = Field(description='Сумма оплаченных заказов за 24 часа, десятичная строка')
    reviews_pending: int
    api_errors_24h: int
    api_requests_24h: int
    cache_entries: int
    import_failed_7d: int
    sync_open: int
    audit_24h: int


class CacheSummary(BaseModel):
    stale: int
    errors: int


class ChartBucket(BaseModel):
    start_at: datetime
    end_at: datetime
    requests: int
    errors: int
    cached: int


class SourceStatus(BaseModel):
    id: int
    code: str
    name: str
    status: str = Field(description='Последнее известное состояние; сетевой проверки при чтении нет')
    last_sync_at: Optional[datetime] = None


class DashboardOut(BaseModel):
    as_of: datetime
    summary: DashboardSummary
    cache: CacheSummary
    api_chart: List[ChartBucket] = Field(description='Последние 24 часа, 12 интервалов по два часа; начало включено, конец исключён')
    sources: List[SourceStatus] = Field(description='Не более 100 источников, в порядке ID')
    sources_total: int
    recent_actions: List[AuditItem] = Field(description='Шесть последних событий аудита')
    services: Dict[str, Any] = Field(description='БД, состояние планировщика и неизвестное состояние резервной копии')


@router.get('/dashboard', response_model=DashboardOut, summary='Панель администратора', responses=errs(401, 403))
def get_dashboard(response: Response, user: CurrentUser = Depends(guard('A'))):
    """Данные считаются при каждом запросе; клиент обновляет экран опросом раз в 15 секунд.

    Состояние источников — последнее известное, без обращения во внешнюю сеть. Состояние резервной копии неизвестно.
    """
    result = run_tx(admin_dashboard.dashboard, readonly=True, isolation='REPEATABLE READ')
    ctx = get_context()
    scheduler = ('disabled' if not ctx.settings.scheduler_enabled else
                 ('running' if getattr(ctx.scheduler, 'running', False) else 'stopped'))
    result['services'] = {'database': 'ok', 'scheduler': scheduler, 'backup': 'unknown'}
    response.headers['Cache-Control'] = 'no-store'
    return result
