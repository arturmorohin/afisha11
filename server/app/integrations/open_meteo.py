"""Прогноз погоды Open-Meteo (ВНЕ-09): запрос по координатам площадки, кеш 3 часа, горизонт 16 суток.

Один запрос возвращает все 16 суток для точки, поэтому ответ в кеше обслуживает любую дату мероприятий этой площадки.
Для дат дальше горизонта (и для прошедших) запрос не выполняется: возвращается пояснение.
"""
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Optional

from .http import ApiResult, fetch_json

SOURCE = "open_meteo"
HORIZON_DAYS = 16
SOURCE_NAME = "Open-Meteo"
SOURCE_URL = "https://open-meteo.com/"
DAILY = "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"

# Коды погоды WMO → текст (https://open-meteo.com/en/docs, раздел Weather variables)
WMO_TEXT = {
    0: "Ясно", 1: "Преимущественно ясно", 2: "Переменная облачность", 3: "Пасмурно",
    45: "Туман", 48: "Изморозь",
    51: "Слабая морось", 53: "Морось", 55: "Сильная морось", 56: "Слабая ледяная морось", 57: "Сильная ледяная морось",
    61: "Слабый дождь", 63: "Дождь", 65: "Сильный дождь", 66: "Слабый ледяной дождь", 67: "Сильный ледяной дождь",
    71: "Слабый снег", 73: "Снег", 75: "Сильный снег", 77: "Снежные зёрна",
    80: "Слабый ливень", 81: "Ливень", 82: "Сильный ливень", 85: "Слабый снегопад", 86: "Сильный снегопад",
    95: "Гроза", 96: "Гроза с небольшим градом", 99: "Гроза с сильным градом",
}


def describe(code: Optional[int]) -> Optional[str]:
    if code is None:
        return None
    return WMO_TEXT.get(int(code), "Погодный код %d" % int(code))


def unavailable(reason: str, message: str, **extra: Any) -> Dict[str, Any]:
    out = {"available": False, "reason": reason, "message": message, "source": SOURCE_NAME, "source_url": SOURCE_URL}
    out.update(extra)
    return out


def _pick(daily: Dict[str, Any], name: str, index: int) -> Any:
    values = daily.get(name)
    if isinstance(values, list) and 0 <= index < len(values):
        return values[index]
    return None


def extract_day(result: ApiResult, day: date) -> Dict[str, Any]:
    """Достаёт из ответа Open-Meteo данные нужной даты."""
    daily = (result.data or {}).get("daily") if isinstance(result.data, dict) else None
    times = (daily or {}).get("time") or []
    iso = day.isoformat()
    if iso not in times:
        return unavailable("no_data", "Для этой даты прогноз пока не опубликован", date=iso)
    i = times.index(iso)
    code = _pick(daily, "weather_code", i)
    fetched = result.fetched_at
    return {
        "available": True,
        "date": iso,
        "temperature_max": _pick(daily, "temperature_2m_max", i),
        "temperature_min": _pick(daily, "temperature_2m_min", i),
        "precipitation_probability": _pick(daily, "precipitation_probability_max", i),
        "weather_code": code,
        "description": describe(code),
        "source": SOURCE_NAME,
        "source_url": SOURCE_URL,
        "fetched_at": fetched.isoformat() if isinstance(fetched, datetime) else None,
        "from_cache": result.from_cache,
        "stale": result.stale,
    }


def forecast(latitude: float, longitude: float, day: date, tz_name: str = "Europe/Moscow",
             user_id: Optional[int] = None, today: Optional[date] = None) -> Dict[str, Any]:
    """Прогноз на дату `day` для точки. Исключений о недоступности источника не бросает за пределами ExternalApiError."""
    today = today or datetime.now(timezone.utc).date()
    if day < today - timedelta(days=1):
        return unavailable("past", "Мероприятие уже прошло: прогноз показывается только на будущие даты", date=day.isoformat())
    if day > today + timedelta(days=HORIZON_DAYS):
        return unavailable("beyond_horizon", "Прогноз доступен не дальше чем на %d суток вперёд" % HORIZON_DAYS, date=day.isoformat())
    result = fetch_json(SOURCE, "/forecast", {
        "latitude": round(float(latitude), 2),
        "longitude": round(float(longitude), 2),
        "daily": DAILY,
        "timezone": tz_name,
        "forecast_days": HORIZON_DAYS,
    }, user_id=user_id)
    return extract_day(result, day)
