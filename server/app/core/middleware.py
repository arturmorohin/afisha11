"""Промежуточное звено запроса: номер запроса (X-Request-ID), ограничение размера, ограничение частоты, журнал запросов."""
import ipaddress
import logging
import time
import uuid
from typing import Optional

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import security
from .applog import mask_secrets, request_id_var, user_id_var
from .context import get_context
from .errors import HTTP_TITLES, PROBLEM_JSON, problem_body, valid_request_id
from .netaddr import last_forwarded

log = logging.getLogger("afisha.http")

API_PREFIX = "/api/v1"
AUTH_LIMITED = {("POST", API_PREFIX + "/auth/login"), ("POST", API_PREFIX + "/auth/register"),
                ("POST", API_PREFIX + "/auth/2fa/verify")}
UNLIMITED_PREFIXES = (API_PREFIX + "/health", API_PREFIX + "/docs", API_PREFIX + "/redoc", API_PREFIX + "/openapi.json")
UPLOAD_PREFIX = API_PREFIX + "/import/"
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_BODY_BYTES = 2 * 1024 * 1024
UPLOAD_SLACK = 1024 * 1024

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _client_ip(scope: Scope, headers: Headers, trust_proxy: bool) -> Optional[str]:
    if trust_proxy:
        forwarded = last_forwarded(headers.get("x-forwarded-for"))
        if forwarded:
            return forwarded
    client = scope.get("client")
    return client[0] if client else None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        ctx = get_context()
        headers = Headers(scope=scope)
        incoming = headers.get("x-request-id")
        # Номер должен совпадать в ответе и после маскирования журнала. Недоверенный
        # заголовок, похожий на телефон/карту/секрет, не помещаем в лог как исключение.
        rid = incoming if valid_request_id(incoming) and mask_secrets(incoming) == incoming else None
        while rid is None:
            candidate = uuid.uuid4().hex
            if mask_secrets(candidate) == candidate:
                rid = candidate
        scope.setdefault("state", {})["request_id"] = rid
        token = request_id_var.set(rid)
        method, path = scope["method"], scope["path"]
        ip = _client_ip(scope, headers, ctx.settings.trust_proxy)
        started = time.perf_counter()
        info = {"status": 500, "rate_headers": {}}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                info["status"] = message["status"]
                out = MutableHeaders(scope=message)
                out["X-Request-ID"] = rid
                for key, value in SECURITY_HEADERS.items():
                    if key == "Cache-Control" and "cache-control" in out:
                        continue
                    out[key] = value
                for key, value in info["rate_headers"].items():
                    out[key] = value
            await send(message)

        try:
            early = self._precheck(scope, headers, method, path, ip, rid, ctx, info)
            if early is not None:
                info["status"] = early.status_code
                await early(scope, receive, send_wrapper)
                return
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = (time.perf_counter() - started) * 1000
            if not path.startswith(API_PREFIX + "/health"):
                level = logging.WARNING if info["status"] >= 500 else logging.INFO
                log.log(level, "%s %s -> %s", method, path, info["status"],
                        extra={"method": method, "path": path, "status": info["status"],
                               "duration_ms": round(elapsed, 1), "ip": ip, "request_id": rid})
            request_id_var.reset(token)
            user_id_var.set(None)

    def _precheck(self, scope, headers, method, path, ip, rid, ctx, info):
        """Размер тела и ограничение частоты; возвращает готовый ответ при отказе."""
        length = headers.get("content-length")
        if length and length.isdigit():
            limit = (MAX_UPLOAD_BYTES + UPLOAD_SLACK) if path.startswith(UPLOAD_PREFIX) else MAX_BODY_BYTES
            if int(length) > limit:
                return self._problem(413, "payload_too_large", "Размер запроса превышает допустимый (файл — не более 50 МБ)", rid)

        if not path.startswith(API_PREFIX) or path.startswith(UNLIMITED_PREFIXES):
            return None

        if (method, path) in AUTH_LIMITED and ctx.auth_limiter.enabled:
            ok, _, retry = ctx.auth_limiter.hit("auth:%s" % ip)
            if not ok:
                return self._limited(retry, ctx.auth_limiter.limit, rid)

        if ctx.limiter.enabled:
            ok, remaining, retry = ctx.limiter.hit(self._identity(headers, ip, ctx))
            info["rate_headers"] = {"X-RateLimit-Limit": str(ctx.limiter.limit), "X-RateLimit-Remaining": str(remaining)}
            if not ok:
                return self._limited(retry, ctx.limiter.limit, rid)
        return None

    @staticmethod
    def _identity(headers: Headers, ip: Optional[str], ctx) -> str:
        auth = headers.get("authorization") or ""
        if auth[:7].lower() == "bearer ":
            try:
                payload = security.decode_token(ctx.settings.jwt_secret, auth[7:].strip(), "access")
                return "u:%d" % payload["uid"]
            except security.TokenError:
                pass
        return "ip:%s" % ip

    @staticmethod
    def _problem(status: int, code: str, detail: str, rid: str, headers: Optional[dict] = None) -> JSONResponse:
        body = problem_body(status, code, HTTP_TITLES.get(status, "Ошибка"), detail, rid)
        return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON, headers=headers)

    def _limited(self, retry: int, limit: int, rid: str) -> JSONResponse:
        return self._problem(429, "rate_limited", "Превышена частота запросов (%d в минуту); повторите через %d с" % (limit, retry),
                             rid, {"Retry-After": str(retry), "X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": "0"})


def is_private(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return False
