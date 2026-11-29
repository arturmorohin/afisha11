"""Журнал аудита (АДМ-07, метод 128): только чтение и фильтрация."""
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query

from ..core.deps import CurrentUser, check_admin_network, guard
from ..core.errors import unprocessable
from ..core.pagination import PageParams, order_by, page_of, page_params, parse_choices, respond
from ..db import sql as q
from ..db.session import run_tx
from ..schemas.common import Loose, Page, errs
from ..services import audit
from ..services.catalog import parse_moment, zone

router = APIRouter(prefix="/admin", tags=["Администрирование: аудит"], dependencies=[Depends(check_admin_network)])
SORTS = {"id": "a.id", "created_at": "a.created_at", "user_id": "a.user_id", "action": "a.action",
         "entity_type": "a.entity_type", "severity": "a.severity"}


class AuditItem(Loose):
    id: int
    created_at: datetime
    user_id: Optional[int] = None
    user_login: Optional[str] = None
    action: str
    entity_type: str
    entity_id: Optional[int] = None
    severity: str
    ip_address: Optional[str] = None
    old_values: Optional[Dict[str, Any]] = None
    new_values: Optional[Dict[str, Any]] = None


def _list(conn, params, user_id, actions, entity_type, severity, date_from, date_to):
    w = q.Where()
    if user_id is not None:
        w.add("a.user_id = %s" % w.param(user_id))
    if actions:
        w.add("a.action = ANY(CAST(%s AS text[]))" % w.param(actions))
    if entity_type:
        w.add("a.entity_type = %s" % w.param(entity_type))
    if severity:
        w.add("a.severity = ANY(CAST(%s AS text[]))" % w.param(severity))
    if date_from:
        w.add("a.created_at >= %s" % w.param(date_from))
    if date_to:
        w.add("a.created_at <= %s" % w.param(date_to))
    order = order_by(params, SORTS, "a.created_at DESC, a.id DESC", "a.id DESC")
    total = q.scalar(conn, "SELECT count(*) FROM audit_log a" + w.sql(), w.params)
    items = q.rows(conn, """
        SELECT a.id, a.created_at, a.user_id, u.login AS user_login, a.action, a.entity_type, a.entity_id,
               a.severity, host(a.ip_address) AS ip_address, a.old_values, a.new_values,
               CASE WHEN a.entity_type = 'app_setting' THEN (SELECT s.setting_key FROM app_setting s WHERE s.id = a.entity_id) END AS setting_key
          FROM audit_log a LEFT JOIN user_account u ON u.id = a.user_id
    """ + w.sql() + " ORDER BY %s LIMIT %d OFFSET %d" % (order, params.page_size, params.offset), w.params)
    for item in items:
        key = item.pop("setting_key")
        for field in ("old_values", "new_values"):
            item[field] = audit.scrub_snapshot(item[field], item["entity_type"], key)
    return page_of(items, total, params)


@router.get("/audit", response_model=Page[AuditItem], summary="Журнал аудита с фильтрами", responses=errs(401, 403, 422))
def audit_list(user_id: Optional[int] = Query(None, ge=1),
               action: Optional[str] = Query(None, description="Действие или несколько через запятую"),
               entity_type: Optional[str] = Query(None, min_length=1, max_length=50),
               severity: Optional[str] = Query(None, description="info, warning, error, security"),
               date_from: Optional[str] = Query(None, description="Дата или ISO 8601, включительно"),
               date_to: Optional[str] = Query(None, description="Дата или ISO 8601, включительно"),
               params: PageParams = Depends(page_params), user: CurrentUser = Depends(guard("A"))):
    actions = parse_choices(action, audit.ACTIONS, "action")
    severities = parse_choices(severity, audit.SEVERITIES, "severity")
    start = parse_moment(date_from, "date_from", zone(None))
    end = parse_moment(date_to, "date_to", zone(None), end_of_day=True)
    if start and end and start > end:
        raise unprocessable("Начало периода позже окончания", "date_from")
    result = run_tx(lambda c: _list(c, params, user_id, actions, entity_type, severities, start, end), readonly=True,
                    isolation="REPEATABLE READ")
    return respond(result, params)
