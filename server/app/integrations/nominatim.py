"""Геокодирование адресов через OpenStreetMap Nominatim (ВНЕ-08, БП-31).

Условия использования сервиса: не чаще одного запроса в секунду (ограничение задаёт api_source.rate_limit_per_sec),
идентифицирующий User-Agent с контактом (api_source.user_agent), кеширование ответов (30 суток), указание
«© OpenStreetMap contributors». Пакетное геокодирование запрещено — этот модуль принимает по одному адресу.
"""
import re
from typing import Any, Dict, List, Optional

from .http import fetch_json

SOURCE = "nominatim"
ATTRIBUTION = "© OpenStreetMap contributors"
MAX_QUERY_LENGTH = 300


def normalize_query(query: str) -> str:
    """Единый вид строки поиска: лишние пробелы убраны, регистр понижен — запросы с разным написанием попадают в один кеш."""
    text = re.sub(r"\s+", " ", query or "").strip().casefold()
    return re.sub(r"\s*,\s*", ", ", text).strip(", ")[:MAX_QUERY_LENGTH]


def _num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def search(query: str, limit: int = 1, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Возвращает до `limit` найденных объектов: координаты в градусах, адрес в виде одной строки, источник."""
    return search_meta(query, limit, user_id)["items"]


def search_meta(query: str, limit: int = 1, user_id: Optional[int] = None) -> Dict[str, Any]:
    """То же, что search, но с признаками происхождения ответа: {items, from_cache, stale}."""
    q = normalize_query(query)
    if not q:
        return {"items": [], "from_cache": False, "stale": False}
    result = fetch_json(SOURCE, "/search", {
        "q": q, "format": "jsonv2", "limit": max(1, min(int(limit), 5)), "accept-language": "ru", "addressdetails": 0,
    }, user_id=user_id)
    items = result.data if isinstance(result.data, list) else []
    found = []
    for item in items:
        lat, lon = _num(item.get("lat")), _num(item.get("lon"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        found.append({
            "latitude": round(lat, 6),
            "longitude": round(lon, 6),
            "display_name": item.get("display_name"),
            "type": item.get("type"),
            "importance": _num(item.get("importance")),
            "osm_type": item.get("osm_type"),
            "osm_id": item.get("osm_id"),
            "attribution": ATTRIBUTION,
        })
    return {"items": found, "from_cache": result.from_cache, "stale": result.stale}
