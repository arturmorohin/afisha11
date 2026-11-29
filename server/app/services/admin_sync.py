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


def _locked_operation(conn, operation_id):
    from ..core.errors import not_found
    row = q.one(conn, '''SELECT id, user_id, entity_type, entity_id, operation, payload, client_updated_at,
                                status::text AS status, conflict_resolution
                           FROM sync_operation WHERE id = :id FOR UPDATE''', {'id': operation_id})
    if row is None:
        raise not_found('Операция синхронизации')
    return row


def change(conn, admin, operation_id, action, resolution=None, comment=None):
    """Блокировка строки сериализует запросы, применение, смену статуса, уведомление и аудит — одна транзакция."""
    from ..core.errors import conflict
    from . import notifications, sync_apply
    from .sync_apply import Op, Outcome

    row = _locked_operation(conn, operation_id)
    status = row['status']
    # Повтор успешно завершённого решения не применяет содержимое и не пишет аудит второй раз.
    if action == 'resolve' and status in ('applied', 'discarded') and row['conflict_resolution'] == resolution:
        return {'id': operation_id, 'status': status, 'conflict_resolution': resolution, 'duplicate': True}
    if action == 'retry' and status == 'pending':
        return {'id': operation_id, 'status': status, 'conflict_resolution': None, 'duplicate': True}
    if action == 'discard' and status == 'discarded' and row['conflict_resolution'] is None:
        return {'id': operation_id, 'status': status, 'conflict_resolution': None, 'duplicate': True}
    required = 'conflict' if action == 'resolve' else 'failed'
    if status != required:
        raise conflict('Действие недоступно для текущего статуса операции', 'sync_invalid_status')

    if action == 'resolve' and resolution == 'client_wins':
        actor = sync_queue.load_actor(conn, row['user_id'], lock=True)
        if actor is None:
            raise conflict(sync_queue.ACTOR_GONE, 'sync_author_unavailable')
        q.execute(conn, "SELECT set_config('afisha.user_id', :u, true)", {'u': str(actor.id)})
        result = sync_apply.apply(conn, actor, Op(row['entity_type'], row['operation'], row['entity_id'],
                                                 row['payload'] or {}, row['client_updated_at'], actor.id, operation_id), force=True)
        if result.status != 'applied':
            # В основной схеме нет перехода conflict -> failed. Не меняем конфликт и не раскрываем payload/ошибку.
            raise conflict('Версию клиента нельзя применить с текущими правами и ограничениями объекта', 'sync_apply_refused')
        q.execute(conn, "SELECT set_config('afisha.user_id', :u, true)", {'u': str(admin.id)})
        sync_queue.record(conn, operation_id, result, resolution)
        new_status = 'applied'
    elif action == 'resolve':
        sync_queue.record(conn, operation_id, Outcome('discarded', row['entity_id']), resolution)
        new_status = 'discarded'
    elif action == 'retry':
        q.execute(conn, """UPDATE sync_operation SET status = 'pending', error_message = NULL,
                            processed_at = NULL, conflict_resolution = NULL WHERE id = :id""", {'id': operation_id})
        new_status = 'pending'
    else:
        sync_queue.record(conn, operation_id, Outcome('discarded', row['entity_id']))
        new_status = 'discarded'

    audit.write(conn, admin.id, 'sync', 'sync_operation', operation_id, 'info',
                {'status': status}, {'status': new_status, 'action': action, 'resolution': resolution}, admin.ip)
    if action == 'resolve':
        body = 'Операция №%d: %s' % (operation_id, 'применена версия клиента' if resolution == 'client_wins'
                                      else 'оставлена версия сервера')
        if comment:
            body += '. ' + applog.mask_secrets(comment)
        notifications.notify(conn, row['user_id'], 'system', 'Конфликт синхронизации разрешён', body)
    return {'id': operation_id, 'status': new_status, 'conflict_resolution': resolution, 'duplicate': False}
