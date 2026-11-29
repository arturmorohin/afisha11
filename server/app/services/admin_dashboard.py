"""Данные F33 без кэша, сетевых проверок и изменения состояния системы."""
from datetime import datetime, timedelta

from ..db import sql as q
from . import audit, api_sources


def api_chart(conn, end: datetime):
    """12 соседних двухчасовых полуоткрытых интервалов [end-24h, end)."""
    start = end - timedelta(hours=24)
    error = api_sources.error_cond('l')
    rows = q.rows(conn, """
        SELECT CAST(floor(extract(epoch FROM (l.created_at - :start)) / 7200) AS int) AS n,
               count(*) AS requests,
               count(*) FILTER (WHERE NOT l.from_cache AND %s) AS errors,
               count(*) FILTER (WHERE l.from_cache) AS cached
          FROM api_request_log l
         WHERE l.created_at >= :start AND l.created_at < :end
         GROUP BY 1 ORDER BY 1
    """ % error, {'start': start, 'end': end})
    counts = {r['n']: r for r in rows}
    return [{'start_at': start + timedelta(hours=2 * i), 'end_at': start + timedelta(hours=2 * (i + 1)),
             'requests': counts.get(i, {}).get('requests', 0), 'errors': counts.get(i, {}).get('errors', 0),
             'cached': counts.get(i, {}).get('cached', 0)} for i in range(12)]


def dashboard(conn):
    now = q.scalar(conn, 'SELECT CURRENT_TIMESTAMP')
    summary = q.one(conn, 'SELECT *, revenue_24h::text AS revenue_text FROM v_admin_dashboard')
    summary['revenue_24h'] = summary.pop('revenue_text')
    # v_admin_dashboard считает только error_message; используем принятое службой
    # источников правило, которое также учитывает HTTP 4xx/5xx и таймауты.
    chart = api_chart(conn, now)
    summary['api_requests_24h'] = sum(bucket['requests'] for bucket in chart)
    summary['api_errors_24h'] = sum(bucket['errors'] for bucket in chart)
    summary['audit_24h'] = q.scalar(conn, "SELECT count(*) FROM audit_log WHERE created_at >= :start AND created_at < :end",
                                    {'start': now - timedelta(hours=24), 'end': now})
    cache = q.one(conn, """SELECT count(*) FILTER (WHERE (status = 'ok' AND expires_at <= CURRENT_TIMESTAMP)
                                                     OR status = 'invalidated') AS stale,
                                 count(*) FILTER (WHERE status = 'error') AS errors
                            FROM api_cache""")
    sources = q.rows(conn, """SELECT id, code, name, CASE WHEN is_enabled THEN last_status ELSE 'disabled' END AS status,
                              last_sync_at FROM api_source ORDER BY id LIMIT 100""")
    total_sources = q.scalar(conn, 'SELECT count(*) FROM api_source')
    recent = q.rows(conn, """SELECT a.id, a.created_at, a.user_id, u.login AS user_login, a.action, a.entity_type,
                                a.entity_id, a.severity, a.old_values, a.new_values,
                                CASE WHEN a.entity_type = 'app_setting' THEN s.setting_key END AS setting_key
                           FROM audit_log a LEFT JOIN user_account u ON u.id = a.user_id
                           LEFT JOIN app_setting s ON a.entity_type = 'app_setting' AND s.id = a.entity_id
                          ORDER BY a.created_at DESC, a.id DESC LIMIT 6""")
    for item in recent:
        key = item.pop('setting_key')
        for field in ('old_values', 'new_values'):
            item[field] = audit.scrub_snapshot(item[field], item['entity_type'], key)
    return {'as_of': now, 'summary': summary, 'cache': cache, 'api_chart': chart, 'sources': sources,
            'sources_total': total_sources, 'recent_actions': recent}
