"""Административный просмотр общей очереди синхронизации (F38)."""
from typing import Optional

from ..core import applog
from ..core.pagination import PageParams, order_by, page_of
from ..db import sql as q
from . import audit, external_sync, sync_queue


def status(conn):
    counts = q.one(conn, """SELECT count(*) FILTER (WHERE status = 'pending') AS pending,
                                   count(*) FILTER (WHERE status = 'conflict') AS conflict,
                                   count(*) FILTER (WHERE status = 'failed') AS failed,
                                   count(*) FILTER (WHERE status = 'applied') AS applied,
                                   count(*) FILTER (WHERE status = 'discarded') AS discarded
                              FROM sync_operation""")
    sources = q.rows(conn, """SELECT id, code, name, is_enabled, last_sync_at, last_status
                               FROM api_source ORDER BY id LIMIT 100""")
    # Сервис внешней синхронизации хранит активные запуски в памяти процесса.
    runs = [{'id': r.id, 'source': r.source, 'status': r.status, 'step': applog.mask_secrets(r.step),
             'started_at': r.started_at, 'finished_at': r.finished_at} for r in external_sync.runs()[:20]]
    return {'counts': counts, 'last_sync_at': q.scalar(conn, 'SELECT max(last_sync_at) FROM api_source'),
            'sources': sources, 'sources_total': q.scalar(conn, 'SELECT count(*) FROM api_source'),
            'runs': runs, 'runs_scope': 'process'}


def queue(conn, params: PageParams, statuses, entity_types, user_id: Optional[int], operation: Optional[str]):
    where = q.Where()
    if statuses:
        where.add('s.status::text = ANY(CAST(%s AS text[]))' % where.param(statuses))
    if entity_types:
        where.add('s.entity_type = ANY(CAST(%s AS text[]))' % where.param(entity_types))
    if user_id is not None:
        where.add('s.user_id = %s' % where.param(user_id))
    if operation:
        where.add('s.operation = %s' % where.param(operation))
    order = order_by(params, sync_queue.SORTS, 's.received_at DESC, s.id DESC', 's.id DESC')
    total = q.scalar(conn, 'SELECT count(*) FROM sync_operation s' + where.sql(), where.params)
    items = q.rows(conn, '''SELECT s.user_id, u.login AS user_login, %s FROM sync_operation s
                             JOIN user_account u ON u.id = s.user_id%s ORDER BY %s LIMIT %d OFFSET %d'''
                   % (sync_queue.OPERATION_COLUMNS, where.sql(), order, params.page_size, params.offset), where.params)
    for item in items:
        item['payload'] = audit.scrub(item['payload'])
        if item['error_message']:
            item['error_message'] = applog.mask_secrets(item['error_message'])
    return page_of(items, total, params)
