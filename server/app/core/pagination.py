"""Страницы, сортировка и выбор полей списков (общие параметры, таблица 20 ТЗ)."""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from fastapi import Query
from fastapi.responses import JSONResponse
from pydantic_core import to_jsonable_python

from .errors import unprocessable

MAX_PAGE_SIZE = 100


@dataclass
class PageParams:
    page: int = 1
    page_size: int = 12
    sort: List[Tuple[str, bool]] = field(default_factory=list)  # (поле, по убыванию)
    fields: Optional[List[str]] = None

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def page_params(
    page: int = Query(1, ge=1, description="Номер страницы, с 1"),
    page_size: Optional[int] = Query(None, ge=1, le=MAX_PAGE_SIZE, description="Размер страницы (по умолчанию — параметр default_page_size, не более 100)"),
    sort: Optional[str] = Query(None, description="Поля через запятую; «-» перед именем — по убыванию: sort=start_at,-rating_avg"),
    fields: Optional[str] = Query(None, description="Список возвращаемых полей через запятую"),
) -> PageParams:
    from ..services.settings import default_page_size  # отложенный импорт: слой служб зависит от ядра

    items: List[Tuple[str, bool]] = []
    if sort:
        for raw in sort.split(","):
            raw = raw.strip()
            if raw:
                items.append((raw.lstrip("-+ "), raw.startswith("-")))
    cols = [c.strip() for c in fields.split(",") if c.strip()] if fields else None
    return PageParams(page=page, page_size=page_size or default_page_size(), sort=items, fields=cols)


def order_by(params: PageParams, allowed: Mapping[str, str], default: str, tiebreak: Optional[str] = None) -> str:
    """Собирает ORDER BY по белому списку «имя поля → выражение SQL»; неизвестное поле — 422."""
    parts: List[str] = []
    for name, desc in params.sort:
        expr = allowed.get(name)
        if expr is None:
            raise unprocessable("Сортировка по полю «%s» недоступна; допустимо: %s" % (name, ", ".join(sorted(allowed))), "sort")
        parts.append("%s %s NULLS LAST" % (expr, "DESC" if desc else "ASC"))
    if not parts:
        return default if " " in default or "," in default else "%s" % default
    if tiebreak:
        parts.append(tiebreak)
    return ", ".join(parts)


def parse_choices(value: Optional[str], allowed: Sequence[str], field_name: str) -> List[str]:
    """Значение или несколько через запятую из допустимого набора (фильтр по статусам); иначе 422 с указанием поля."""
    result: List[str] = []
    for part in (value or "").split(","):
        part = part.strip()
        if not part:
            continue
        if part not in allowed:
            raise unprocessable("Недопустимое значение «%s»; допустимо: %s" % (part, ", ".join(allowed)), field_name)
        if part not in result:
            result.append(part)
    return result


def pick_fields(item: Dict[str, Any], names: Optional[Sequence[str]]) -> Dict[str, Any]:
    if not names:
        return item
    return {k: v for k, v in item.items() if k in names}


def page_of(items: List[Dict[str, Any]], total: int, params: PageParams) -> Dict[str, Any]:
    pages = max(1, -(-total // params.page_size)) if total else 1
    return {
        "items": [pick_fields(i, params.fields) for i in items] if params.fields else items,
        "page": params.page,
        "page_size": params.page_size,
        "total": total,
        "pages": pages,
    }


def respond(result: Dict[str, Any], params: PageParams):
    """Результат списка для возврата из метода. Если запрошен выбор полей (`fields`), ответ собирается напрямую, минуя
    проверку моделью ответа: в модели основные поля обязательны, а сокращённый ответ их намеренно не содержит."""
    if params.fields:
        return JSONResponse(to_jsonable_python(result))
    return result
