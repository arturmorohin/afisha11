"""ETag и оптимистичная блокировка (4.8 ТЗ): чтение возвращает ETag, изменение с If-Match, не совпавшим с версией, — 412."""
import hashlib
import json
from datetime import datetime
from typing import Any, Iterable, Optional

from fastapi import Request, Response

from .errors import ApiError, HTTP_TITLES


class NotModified(Exception):
    """Данные не изменились (If-None-Match совпал): ответ 304 без тела."""

    def __init__(self, etag: str):
        super().__init__("not modified")
        self.etag = etag


def make_etag(*parts: Any) -> str:
    """Слабый ETag из частей (идентификатор, момент изменения, версия...)."""
    raw = "|".join(p.isoformat() if isinstance(p, datetime) else str(p) for p in parts)
    return 'W/"%s"' % hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def etag_of_json(data: Any) -> str:
    raw = json.dumps(data, sort_keys=True, default=str, ensure_ascii=False)
    return 'W/"%s"' % hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _tags(header: str) -> Iterable[str]:
    for part in header.split(","):
        part = part.strip()
        if part:
            yield part[2:] if part.startswith("W/") else part


def _same(a: str, b: str) -> bool:
    return (a[2:] if a.startswith("W/") else a) == (b[2:] if b.startswith("W/") else b)


def check_if_match(request: Request, current_etag: str) -> None:
    """Если передан If-Match и он не совпадает с текущей версией — 412."""
    header = request.headers.get("if-match")
    if header is None or header.strip() == "*":
        return
    if not any(_same(tag, current_etag) for tag in _tags(header)):
        raise ApiError(412, "precondition_failed", HTTP_TITLES[412],
                       "Данные изменены другим пользователем: обновите их и повторите изменение",
                       headers={"ETag": current_etag})


def apply_etag(request: Request, response: Response, etag: str) -> None:
    """Для GET: заголовок ETag и ответ 304, если клиент уже имеет эту версию."""
    header = request.headers.get("if-none-match")
    if header and (header.strip() == "*" or any(_same(tag, etag) for tag in _tags(header))):
        raise NotModified(etag)
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "private, max-age=0, must-revalidate"


def not_modified_response(exc: NotModified) -> Response:
    return Response(status_code=304, headers={"ETag": exc.etag})
