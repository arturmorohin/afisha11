"""Адаптер KudaGo Public API v1.4 (ВНЕ-01, ВНЕ-07, глава 4.9 ТЗ).

Адаптер делает две вещи: ходит за страницами ответов через общий клиент (кеш, повторы, ограничение частоты и журнал запросов —
всё это уже в `http.fetch_json`) и приводит «сырые» записи KudaGo к одной понятной форме, с которой работает служба загрузки
(`services/external_sync.py`). Если KudaGo поменяет формат, правки нужны только здесь (риск Р-01 из ТЗ).

Что известно о формате ответа (по публичной документации KudaGo; перед защитой его стоит сверить на живом API):

* списки приходят постранично: {"count": N, "next": «адрес следующей страницы» | null, "results": [...]};
* у события `dates` — список периодов {"start": …, "end": …} в секундах Unix (UTC); «даты нет» передаётся отрицательным числом
  (например, −62135433000, это 0001 год) — такие значения считаются отсутствующими;
* `place` при expand=place — объект площадки (id, title, address, coords {lat, lon}, …), без expand — только {"id": …};
* возраст `age_restriction` — строка вида «16+» (может быть пустой или числом);
* `images` — список {"image": адрес, …}; `site_url` — страница события на kudago.com;
* координаты площадки — `coords` {"lat": …, "lon": …}.

Любая запись, которую нельзя привести к форме, пропускается с причиной: одна «кривая» запись не должна ронять загрузку.
"""
import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .http import ApiResult, fetch_json

SOURCE = "kudago"
PAGE_SIZE = 100
DEFAULT_EVENT_HOURS = 3               # событие без времени окончания считается идущим три часа
ALLOWED_AGES = (0, 6, 12, 16, 18)     # допустимые значения event.age_limit
MAX_TEXT = 10_000
MAX_YEAR = 2100

EVENT_FIELDS = "id,title,description,dates,place,location,categories,age_restriction,images,site_url,is_free"
PLACE_FIELDS = "id,title,address,coords,phone,site_url,location,description,is_closed"

_TAGS = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"[ \t\r\f\v\xa0]+")
_BLANK_LINES = re.compile(r"\n{3,}")


@dataclass
class Page:
    """Одна страница списка: записи и признаки происхождения ответа (из кеша, устаревший)."""
    items: List[Any]                 # записи как пришли: не-объекты отсеивает и считает пропущенными служба загрузки
    has_next: bool
    from_cache: bool
    stale: bool
    fetched_at: Optional[datetime] = None


@dataclass
class ExtPlace:
    external_id: str
    name: str
    address: str
    latitude: Optional[float]
    longitude: Optional[float]
    phone: Optional[str]
    website_url: Optional[str]
    description: Optional[str]


@dataclass
class ExtEvent:
    external_id: str
    title: str
    description: Optional[str]
    start_at: datetime
    end_at: datetime
    age_limit: int
    image_url: Optional[str]
    source_url: Optional[str]
    category_slugs: List[str]
    place: Optional[ExtPlace] = None
    place_external_id: Optional[str] = None
    notes: List[str] = field(default_factory=list)


# ---------------------------------------------------------------- чтение страниц

def _page(path: str, params: Dict[str, Any], page: int, user_id: Optional[int], use_cache: bool, allow_stale: bool) -> Page:
    result: ApiResult = fetch_json(SOURCE, path, dict(params, page=page, page_size=PAGE_SIZE), user_id=user_id, use_cache=use_cache, allow_stale=allow_stale)
    data = result.data
    if isinstance(data, list):                                   # справочники (категории, города) приходят списком без страниц
        return Page(list(data), False, result.from_cache, result.stale, result.fetched_at)
    if not isinstance(data, dict):
        return Page([], False, result.from_cache, result.stale, result.fetched_at)
    items = data.get("results")
    return Page(list(items) if isinstance(items, list) else [], bool(data.get("next")), result.from_cache, result.stale, result.fetched_at)


def pages(path: str, params: Dict[str, Any], *, max_pages: int, user_id: Optional[int] = None, use_cache: bool = True, allow_stale: bool = True) -> Iterator[Page]:
    """Постраничное чтение: следующая страница запрашивается, пока в ответе есть `next` и не достигнут предел max_pages."""
    for number in range(1, max(1, max_pages) + 1):
        page = _page(path, params, number, user_id, use_cache, allow_stale)
        yield page
        if not page.has_next or not page.items:
            return


def places_pages(location: str, *, max_pages: int, user_id: Optional[int] = None, use_cache: bool = True, allow_stale: bool = True) -> Iterator[Page]:
    return pages("/places/", {"location": location, "lang": "ru", "text_format": "text", "fields": PLACE_FIELDS},
                 max_pages=max_pages, user_id=user_id, use_cache=use_cache, allow_stale=allow_stale)


def floor_hour(moment: datetime) -> datetime:
    """Начало часа. Границы периода в запросе округляются до часа: адрес запроса (а значит, и ключ кеша) меняется раз в час, а не
    каждую секунду, и повторная загрузка в пределах срока жизни кеша не ходит в сеть. Лишнее в пределах часа отсеивает
    `pick_dates` (уже закончившиеся события пропускаются)."""
    return moment.replace(minute=0, second=0, microsecond=0)


def events_pages(location: str, since: datetime, until: datetime, *, max_pages: int, user_id: Optional[int] = None,
                 use_cache: bool = True, allow_stale: bool = True) -> Iterator[Page]:
    """Мероприятия города, актуальные в промежутке [since, until]. Площадка приходит вместе с событием (expand=place)."""
    params = {"location": location, "lang": "ru", "text_format": "text", "fields": EVENT_FIELDS, "expand": "place",
              "actual_since": int(floor_hour(since).timestamp()), "actual_until": int(floor_hour(until).timestamp())}
    return pages("/events/", params, max_pages=max_pages, user_id=user_id, use_cache=use_cache, allow_stale=allow_stale)


def categories(user_id: Optional[int] = None, use_cache: bool = True, allow_stale: bool = True) -> List[Dict[str, Any]]:
    """Справочник категорий KudaGo: [{"id", "slug", "name"}]."""
    # Историческая спецификация справочника указывала lang, order_by, fields, а не параметры пагинации.
    data = fetch_json(SOURCE, "/event-categories/", {"lang": "ru"}, user_id=user_id, use_cache=use_cache, allow_stale=allow_stale).data
    items = data if isinstance(data, list) else data.get("results", []) if isinstance(data, dict) else []
    return [c for c in items if isinstance(c, dict)] if isinstance(items, list) else []


# ---------------------------------------------------------------- приведение значений

def clean_text(value: Any, limit: int = MAX_TEXT) -> Optional[str]:
    """Текст без разметки: теги убраны, сущности разобраны, лишние пробелы и пустые строки свёрнуты."""
    if not isinstance(value, str):
        return None
    text = html.unescape(_TAGS.sub(" ", value.replace("<br>", "\n").replace("</p>", "\n")))
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.splitlines())
    text = _BLANK_LINES.sub("\n\n", text).strip()
    return text[:limit] or None


def title_case(text: str) -> str:
    """KudaGo присылает названия строчными буквами («концерт группы …»): первая буква делается заглавной."""
    return text[:1].upper() + text[1:] if text else text


def http_url(value: Any, limit: int = 500) -> Optional[str]:
    """Адрес только http(s) и не длиннее поля БД: чужие схемы (javascript:, data:) в базу не попадают."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value[:8].lower().startswith(("http://", "https://")) and len(value) <= limit else None


def timestamp(value: Any) -> Optional[datetime]:
    """Секунды Unix → момент UTC. Отрицательные («даты нет») и нереальные значения — None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value <= 0:
        return None
    try:
        moment = datetime.fromtimestamp(value, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return moment if moment.year <= MAX_YEAR else None


def age_limit(value: Any) -> int:
    """«16+» → 16. Значение округляется вверх до допустимого в БД (0, 6, 12, 16, 18): ограничение не должно стать мягче."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = int(value)
    elif isinstance(value, str):
        found = re.search(r"\d+", value)
        number = int(found.group()) if found else 0
    else:
        number = 0
    for allowed in ALLOWED_AGES:
        if number <= allowed:
            return allowed
    return ALLOWED_AGES[-1]


def coordinates(raw: Any) -> Tuple[Optional[float], Optional[float]]:
    """{"lat": …, "lon": …} → (широта, долгота) или (None, None): в БД координаты хранятся только парой и в допустимых пределах."""
    if not isinstance(raw, dict):
        return None, None
    try:
        lat, lon = float(raw.get("lat")), float(raw.get("lon"))
    except (TypeError, ValueError):
        return None, None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None, None
    return round(lat, 6), round(lon, 6)


def external_id(value: Any) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    text = str(value).strip()
    return text[:64] or None


# ---------------------------------------------------------------- приведение записей

def place_from(raw: Any) -> Tuple[Optional[ExtPlace], Optional[str]]:
    """Площадка из записи KudaGo. Возвращает (площадка, причина пропуска): без названия площадку не создать."""
    if not isinstance(raw, dict):
        return None, "нет данных площадки"
    ext = external_id(raw.get("id"))
    if ext is None:
        return None, "у площадки нет номера"
    name = clean_text(raw.get("title"), 150)
    if not name:
        return None, "у площадки нет названия"
    lat, lon = coordinates(raw.get("coords"))
    phone = clean_text(raw.get("phone"), 30)
    return ExtPlace(
        external_id=ext, name=title_case(name), address=clean_text(raw.get("address"), 255) or "Адрес не указан",
        latitude=lat, longitude=lon, phone=phone, website_url=http_url(raw.get("site_url"), 255),
        description=clean_text(raw.get("description"))), None


def pick_dates(raw: Any, now: datetime) -> Tuple[Optional[datetime], Optional[datetime], Optional[str]]:
    """Какой период события записать. У события может быть много дат (спектакль идёт месяц): берётся ближайший не закончившийся.
    Если начало не указано (идущая выставка), началом считается начало текущих суток по UTC; нет конца — событие длится
    DEFAULT_EVENT_HOURS часов. Возвращает (начало, конец, причина пропуска)."""
    if not isinstance(raw, list):
        return None, None, "нет дат"
    periods = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        start, end = timestamp(item.get("start")), timestamp(item.get("end"))
        if start is None and end is None:
            continue
        periods.append((start, end))
    if not periods:
        return None, None, "нет дат"
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    candidates = []
    for start, end in periods:
        begin = start or (min(midnight, end - timedelta(hours=1)) if end else None)
        finish = end or begin + timedelta(hours=DEFAULT_EVENT_HOURS)
        if finish <= begin:
            finish = begin + timedelta(hours=DEFAULT_EVENT_HOURS)
        if finish > now:
            candidates.append((begin, finish))
    if not candidates:
        return None, None, "событие уже закончилось"
    begin, finish = min(candidates)
    return begin, finish, None


def event_from(raw: Any, now: Optional[datetime] = None) -> Tuple[Optional[ExtEvent], Optional[str]]:
    """Событие из записи KudaGo: (событие, None) или (None, причина пропуска)."""
    now = now or datetime.now(timezone.utc)
    if not isinstance(raw, dict):
        return None, "запись не является объектом"
    ext = external_id(raw.get("id"))
    if ext is None:
        return None, "у события нет номера"
    source_title = raw.get("title")
    # Исходное название источника не усекать до поля БД. Слишком длинная запись
    # пропускается с причиной, даже если после удаления краевых пробелов подошла бы.
    if isinstance(source_title, str) and len(source_title) > 200:
        return None, "название события длиннее 200 символов"
    title = clean_text(source_title, 200)
    if not title:
        return None, "у события нет названия"
    title = title_case(title)
    if len(title) > 200:  # верхний регистр Unicode может увеличить число кодовых точек
        return None, "название события длиннее 200 символов"
    start, end, reason = pick_dates(raw.get("dates"), now)
    if reason:
        return None, reason
    place_raw = raw.get("place")
    if not isinstance(place_raw, dict) or external_id(place_raw.get("id")) is None:
        return None, "нет площадки"
    place, _ = place_from(place_raw)                      # полные данные площадки есть, только если запрошен expand=place
    images = raw.get("images")
    image = images[0].get("image") if isinstance(images, list) and images and isinstance(images[0], dict) else None
    slugs = [s for s in raw.get("categories", []) if isinstance(s, str)] if isinstance(raw.get("categories"), list) else []
    return ExtEvent(
        external_id=ext, title=title, description=clean_text(raw.get("description")), start_at=start, end_at=end,
        age_limit=age_limit(raw.get("age_restriction")), image_url=http_url(image), source_url=http_url(raw.get("site_url")),
        category_slugs=slugs, place=place, place_external_id=external_id(place_raw.get("id"))), None
