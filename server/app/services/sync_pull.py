"""Изменения сервера для клиента (метод 137): что нужно подтянуть в локальный кеш после метки времени.

Принцип выдачи. Личные данные пользователя (избранное, подписки, интересы с весами, скрытые рекомендации) отдаются каждый раз
целиком: их единицы и десятки, а полный набор сам учитывает удаления — клиенту не нужны «надгробия». Справочники категорий,
городов и интересов — тоже целиком, но только если хоть одна запись изменилась после метки (это видно по журналу аудита:
у справочников нет поля «изменено»). Афиша и площадки их много, поэтому приходят только изменившиеся после метки (по `updated_at`),
афиша — постранично, а ушедшие из афиши (в корзине, сняты с публикации) — списком номеров.

Метка. Клиент хранит `next_since` из последнего ответа. Это время сервера минус запас в 30 секунд: транзакция, которая изменила
запись, но ещё не зафиксировалась в момент запроса, иначе выпала бы из следующей выдачи. Повторно пришедшая запись безвредна,
пропущенная — нет, поэтому запас в пользу повтора. Если метки нет или она старше 30 суток (срок хранения корзины), сервер не может
поручиться, что не потеряны окончательно удалённые мероприятия, и отвечает полной загрузкой (`full`): клиент заменяет локальную афишу.
"""
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.engine import Connection

from ..core.pagination import PageParams
from ..db import sql as q
from . import catalog, personal
from .sync_apply import CHANGE_ACTIONS

FULL_REFRESH_DAYS = 30        # срок хранения корзины: старше метка — полная загрузка
OVERLAP_SEC = 30              # запас метки next_since
VENUES_LIMIT = 1000           # площадок за один ответ
REMOVED_LIMIT = 2000          # номеров ушедших мероприятий и площадок за один ответ

_DIRECTORIES = {
    "category": ("categories", "SELECT id, name, slug, external_slug, description, sort_order FROM category ORDER BY sort_order, lower(name), id"),
    "city": ("cities", "SELECT id, name, slug, country_code, timezone, latitude, longitude, is_active FROM city ORDER BY lower(name), id"),
    "interest": ("interests", "SELECT id, category_id, name, slug FROM interest ORDER BY category_id, lower(name), id"),
}


def _changed_directories(conn: Connection, since: Optional[datetime]) -> set:
    """Какие из справочников изменились после метки. Нет метки — считаются изменёнными все."""
    if since is None:
        return set(_DIRECTORIES)
    rows = q.rows(conn, """
        SELECT DISTINCT entity_type FROM audit_log
         WHERE entity_type = ANY(CAST(:types AS text[])) AND created_at > :since AND action = ANY(CAST(:actions AS text[]))
    """, {"types": list(_DIRECTORIES), "since": since, "actions": list(CHANGE_ACTIONS)})
    return {r["entity_type"] for r in rows}


def _directories(conn: Connection, since: Optional[datetime], city_id: Optional[int]) -> Dict[str, Any]:
    result: Dict[str, Any] = {"categories": None, "cities": None, "interests": None}
    changed = _changed_directories(conn, since)
    for entity, (key, sql) in _DIRECTORIES.items():
        if entity in changed:
            result[key] = q.rows(conn, sql)
    where = ["v.deleted_at IS NULL"]
    params: Dict[str, Any] = {"limit": VENUES_LIMIT + 1, "removed": REMOVED_LIMIT}
    if since is not None:
        where.append("v.updated_at > :since")
        params["since"] = since
    if city_id is not None:
        where.append("v.city_id = :city")
        params["city"] = city_id
    venues = q.rows(conn, """
        SELECT v.id, v.city_id, v.name, v.address, v.latitude, v.longitude, v.capacity, v.phone, v.website_url, v.is_ready, v.updated_at
          FROM venue v WHERE %s ORDER BY v.updated_at, v.id LIMIT :limit
    """ % " AND ".join(where), params)
    result["venues_truncated"] = len(venues) > VENUES_LIMIT
    result["venues"] = venues[:VENUES_LIMIT]
    removed: List[int] = []
    if since is not None:
        gone = ["v.deleted_at IS NOT NULL", "v.updated_at > :since"] + (["v.city_id = :city"] if city_id is not None else [])
        removed = [r["id"] for r in q.rows(conn, "SELECT v.id FROM venue v WHERE %s ORDER BY v.updated_at, v.id LIMIT :removed"
                                           % " AND ".join(gone), params)]
    result["removed_venue_ids"] = removed
    return result


def _removed_events(conn: Connection, since: datetime, city_id: Optional[int]) -> List[int]:
    """Мероприятия, которые были в афише и ушли из неё: в корзине или возвращены в черновик. Ни разу не публиковавшиеся
    (чужие черновики) не попадают в список: их номера клиенту ни к чему."""
    where = ["e.updated_at > :since", "e.published_at IS NOT NULL", "(e.deleted_at IS NOT NULL OR e.status = 'draft')"]
    params: Dict[str, Any] = {"since": since, "limit": REMOVED_LIMIT}
    if city_id is not None:
        where.append("v.city_id = :city")
        params["city"] = city_id
    rows = q.rows(conn, "SELECT e.id FROM event e JOIN venue v ON v.id = e.venue_id WHERE %s ORDER BY e.updated_at, e.id LIMIT :limit"
                  % " AND ".join(where), params)
    return [r["id"] for r in rows]


def pull(conn: Connection, user_id: int, since: Optional[datetime], city_id: Optional[int], params: PageParams) -> Dict[str, Any]:
    now = q.scalar(conn, "SELECT clock_timestamp()")
    full = since is None or since < now - timedelta(days=FULL_REFRESH_DAYS)
    effective = None if full else since

    w = q.Where("e.deleted_at IS NULL", "e.status <> 'draft'")
    if city_id is not None:
        w.add("v.city_id = %s" % w.param(city_id))
    if effective is None:
        w.add("(e.status = 'published' AND e.end_at > CURRENT_TIMESTAMP) OR EXISTS "
              "(SELECT 1 FROM favorite fav WHERE fav.user_id = %s AND fav.event_id = e.id)" % w.param(user_id, "fu"))
    else:
        w.add("e.updated_at > %s" % w.param(effective))
    page = catalog.list_events(conn, w, params, me=user_id, default_order="e.updated_at, e.id", extra_cols=", e.updated_at")

    result: Dict[str, Any] = {
        "server_time": now, "next_since": now - timedelta(seconds=OVERLAP_SEC), "full": full, "events": page["items"],
        "page": page["page"], "pages": page["pages"], "total": page["total"], "removed_event_ids": [],
        "favorites": None, "subscriptions": None, "interests": None, "hidden_event_ids": None, "directories": None,
    }
    if params.page != 1:
        return result      # личные данные и справочники — только с первой страницей: следующие страницы дополняют афишу
    if effective is not None:
        result["removed_event_ids"] = _removed_events(conn, effective, city_id)
    result["favorites"] = q.rows(conn, "SELECT event_id, created_at AS added_at FROM favorite WHERE user_id = :u ORDER BY created_at DESC, id DESC",
                                 {"u": user_id})
    result["subscriptions"] = personal.all_subscriptions(conn, user_id)
    result["interests"] = q.rows(conn, "SELECT interest_id, weight FROM user_interest WHERE user_id = :u ORDER BY interest_id", {"u": user_id})
    result["hidden_event_ids"] = [r["event_id"] for r in q.rows(
        conn, "SELECT event_id FROM recommendation WHERE user_id = :u AND is_dismissed ORDER BY event_id", {"u": user_id})]
    result["directories"] = _directories(conn, effective, city_id)
    return result
