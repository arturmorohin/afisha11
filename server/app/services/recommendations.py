"""Персональные рекомендации (ЛИЧ-03, ЛИЧ-04, БП-28).

Балл мероприятия складывается из сигналов: интересы пользователя с весами 1–5, подписки (категория, интерес,
площадка, организатор), избранное и покупки (та же категория), рейтинг, популярность, город и близость даты.
Для каждой рекомендации хранится причина (JSON) — по ней клиент показывает «Почему это рекомендовано».
Результат кешируется в таблице recommendation на recommendation_ttl_min минут; скрытые пользователем
мероприятия («Не интересно») при пересчёте не возвращаются.
"""
from typing import Any, Dict, List

from sqlalchemy.engine import Connection

from ..db import sql as q
from . import settings as sysset

MAX_RECOMMENDATIONS = 50

_SCORE_SQL = """
WITH cand AS (
    SELECT e.id, e.category_id, e.venue_id, e.organizer_id, e.rating_avg, e.views_count, e.start_at, v.city_id
      FROM event e
      JOIN venue v ON v.id = e.venue_id
     WHERE e.status = 'published' AND e.deleted_at IS NULL AND e.end_at > CURRENT_TIMESTAMP
       AND (CAST(:city AS bigint) IS NULL OR v.city_id = :city)
       AND NOT EXISTS (SELECT 1 FROM recommendation r WHERE r.user_id = :u AND r.event_id = e.id AND r.is_dismissed)
       AND NOT EXISTS (SELECT 1 FROM order_header oh
                         JOIN order_item oi ON oi.order_id = oh.id
                         JOIN ticket_type tt ON tt.id = oi.ticket_type_id
                        WHERE oh.user_id = :u AND oh.status IN ('paid', 'completed') AND tt.event_id = e.id)
), sig AS (
    SELECT c.*,
           COALESCE((SELECT SUM(ui.weight) FROM user_interest ui JOIN event_interest ei ON ei.interest_id = ui.interest_id
                      WHERE ui.user_id = :u AND ei.event_id = c.id), 0) AS w_interest,
           ARRAY(SELECT i.name FROM user_interest ui JOIN event_interest ei ON ei.interest_id = ui.interest_id
                   JOIN interest i ON i.id = ui.interest_id
                  WHERE ui.user_id = :u AND ei.event_id = c.id ORDER BY ui.weight DESC, i.name LIMIT 3) AS interest_names,
           EXISTS (SELECT 1 FROM subscription s WHERE s.user_id = :u AND s.is_active AND s.category_id = c.category_id) AS sub_category,
           EXISTS (SELECT 1 FROM subscription s JOIN event_interest ei ON ei.interest_id = s.interest_id
                    WHERE s.user_id = :u AND s.is_active AND ei.event_id = c.id) AS sub_interest,
           EXISTS (SELECT 1 FROM subscription s WHERE s.user_id = :u AND s.is_active AND s.venue_id = c.venue_id) AS sub_venue,
           EXISTS (SELECT 1 FROM subscription s WHERE s.user_id = :u AND s.is_active AND s.organizer_id = c.organizer_id) AS sub_organizer,
           EXISTS (SELECT 1 FROM favorite f JOIN event fe ON fe.id = f.event_id
                    WHERE f.user_id = :u AND fe.category_id = c.category_id) AS fav_category,
           EXISTS (SELECT 1 FROM order_header oh JOIN order_item oi ON oi.order_id = oh.id
                     JOIN ticket_type tt ON tt.id = oi.ticket_type_id JOIN event pe ON pe.id = tt.event_id
                    WHERE oh.user_id = :u AND oh.status IN ('paid', 'completed') AND pe.category_id = c.category_id) AS bought_category
      FROM cand c
), scored AS (
    SELECT s.*,
           (LEAST(s.w_interest, 15) * 4
            + CASE WHEN s.sub_category THEN 15 ELSE 0 END + CASE WHEN s.sub_interest THEN 15 ELSE 0 END
            + CASE WHEN s.sub_venue THEN 12 ELSE 0 END + CASE WHEN s.sub_organizer THEN 20 ELSE 0 END
            + CASE WHEN s.fav_category THEN 8 ELSE 0 END + CASE WHEN s.bought_category THEN 8 ELSE 0 END
            + COALESCE((s.rating_avg - 3) * 4, 0)
            + LEAST(10, LN(1 + s.views_count) * 1.5)
            + CASE WHEN CAST(:city AS bigint) IS NOT NULL AND s.city_id = :city THEN 6 ELSE 0 END
            + GREATEST(0, 6 - EXTRACT(EPOCH FROM (s.start_at - CURRENT_TIMESTAMP)) / 86400 / 5)
           ) AS score
      FROM sig s
)
SELECT id AS event_id, ROUND(CAST(score AS numeric), 2) AS score,
       jsonb_strip_nulls(jsonb_build_object(
           'interests', CASE WHEN cardinality(interest_names) > 0 THEN to_jsonb(interest_names) END,
           'subscription_category', CASE WHEN sub_category THEN true END,
           'subscription_interest', CASE WHEN sub_interest THEN true END,
           'subscription_venue', CASE WHEN sub_venue THEN true END,
           'subscription_organizer', CASE WHEN sub_organizer THEN true END,
           'favorite_category', CASE WHEN fav_category THEN true END,
           'purchased_category', CASE WHEN bought_category THEN true END,
           'rating', rating_avg,
           'popular', CASE WHEN views_count >= 100 THEN true END
       )) AS reason
  FROM scored
 ORDER BY score DESC, start_at, id
 LIMIT :lim
"""


def reason_text(reason: Dict[str, Any]) -> str:
    """Человекочитаемая причина рекомендации для интерфейса."""
    parts: List[str] = []
    if reason.get("interests"):
        parts.append("Вас интересует: " + ", ".join(reason["interests"]))
    if reason.get("subscription_organizer"):
        parts.append("вы подписаны на организатора")
    if reason.get("subscription_category"):
        parts.append("вы подписаны на категорию")
    if reason.get("subscription_interest"):
        parts.append("вы подписаны на интерес")
    if reason.get("subscription_venue"):
        parts.append("вы подписаны на площадку")
    if reason.get("favorite_category"):
        parts.append("похоже на избранное")
    if reason.get("purchased_category"):
        parts.append("вы уже покупали билеты в этой категории")
    if reason.get("rating") and float(reason["rating"]) >= 4.5:
        parts.append("высокий рейтинг")
    if reason.get("popular"):
        parts.append("популярное")
    if not parts:
        parts.append("подходит по городу и дате")
    text = "; ".join(parts)
    return text[:1].upper() + text[1:]


def invalidate(conn: Connection, user_id: int) -> None:
    """Сбрасывает кеш: активные рекомендации удаляются (скрытые остаются, чтобы не вернуться), список пересоберётся."""
    q.execute(conn, "DELETE FROM recommendation WHERE user_id = :u AND NOT is_dismissed", {"u": user_id})


def refresh(conn: Connection, user_id: int) -> int:
    """Пересчитывает рекомендации пользователя; возвращает их число."""
    ttl = int(sysset.get("recommendation_ttl_min", conn))
    city = q.scalar(conn, "SELECT city_id FROM user_account WHERE id = :u", {"u": user_id})
    items = q.rows(conn, _SCORE_SQL, {"u": user_id, "city": city, "lim": MAX_RECOMMENDATIONS})
    # при малом числе мероприятий в городе добираем из остальных городов
    if len(items) < 12 and city is not None:
        taken = {i["event_id"] for i in items}
        more = [i for i in q.rows(conn, _SCORE_SQL, {"u": user_id, "city": None, "lim": MAX_RECOMMENDATIONS}) if i["event_id"] not in taken]
        items = (items + more)[:MAX_RECOMMENDATIONS]
    ids = [i["event_id"] for i in items]
    q.execute(conn, "DELETE FROM recommendation WHERE user_id = :u AND NOT is_dismissed AND NOT (event_id = ANY(:ids))",
              {"u": user_id, "ids": ids})
    for item in items:
        q.execute(conn, """
            INSERT INTO recommendation (user_id, event_id, score, reason, generated_at, expires_at)
            VALUES (:u, :e, :s, CAST(:r AS jsonb), CURRENT_TIMESTAMP, CURRENT_TIMESTAMP + make_interval(mins => :ttl))
            ON CONFLICT (user_id, event_id) DO UPDATE
               SET score = EXCLUDED.score, reason = EXCLUDED.reason, generated_at = EXCLUDED.generated_at,
                   expires_at = EXCLUDED.expires_at
             WHERE NOT recommendation.is_dismissed
        """, {"u": user_id, "e": item["event_id"], "s": item["score"], "r": q.jb(item["reason"]), "ttl": ttl})
    return len(items)


def ensure_fresh(conn: Connection, user_id: int) -> None:
    """Пересчитывает рекомендации, если кеша нет или он устарел."""
    fresh = q.scalar(conn, """
        SELECT 1 FROM recommendation WHERE user_id = :u AND NOT is_dismissed AND expires_at > CURRENT_TIMESTAMP LIMIT 1
    """, {"u": user_id})
    if fresh is None:
        refresh(conn, user_id)


def purge_stale(conn: Connection) -> int:
    """Удаляет просроченные рекомендации, которые не были скрыты."""
    return q.execute(conn, "DELETE FROM recommendation WHERE NOT is_dismissed AND expires_at < CURRENT_TIMESTAMP - INTERVAL '1 day'")


def list_for_user(conn: Connection, user_id: int, limit: int, offset: int = 0) -> Dict[str, Any]:
    """Рекомендации пользователя карточками мероприятий с баллом и причиной; при устаревшем кеше он пересчитывается."""
    from .catalog import EVENT_COLS, EVENT_FROM

    ensure_fresh(conn, user_id)
    join = (" JOIN recommendation r ON r.event_id = e.id AND r.user_id = :ru AND NOT r.is_dismissed"
            " AND r.expires_at > CURRENT_TIMESTAMP"
            " WHERE e.deleted_at IS NULL AND e.status = 'published' AND e.end_at > CURRENT_TIMESTAMP")
    params: Dict[str, Any] = {"ru": user_id}
    total = q.scalar(conn, "SELECT count(*) FROM " + EVENT_FROM + join, params)
    items = q.rows(conn, """
        SELECT %s, EXISTS (SELECT 1 FROM favorite fv WHERE fv.user_id = :ru AND fv.event_id = e.id) AS is_favorite,
               r.id AS recommendation_id, r.score, r.reason, r.generated_at
          FROM %s%s ORDER BY r.score DESC, e.start_at, e.id LIMIT :lim OFFSET :off
    """ % (EVENT_COLS, EVENT_FROM, join), dict(params, lim=limit, off=offset))
    for item in items:
        item["reason_text"] = reason_text(item.get("reason") or {})
    return {"items": items, "total": total}
