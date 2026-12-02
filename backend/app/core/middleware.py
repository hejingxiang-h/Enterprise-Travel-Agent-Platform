import logging
from time import perf_counter
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_response
from app.core.logging import request_id_context

logger = logging.getLogger(__name__)
_REQUEST_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}


class RequestContextMiddleware:
    """覆盖每个 HTTP 请求，生成可信请求标识并记录请求耗时。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_context.set(request_id)
        status_code = 500
        started_at = perf_counter()

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            route = scope.get("route")
            method = scope["method"]
            try:
                # 使用匹配后的路由模板，避免动态标识、查询串和请求正文进入日志。
                logger.info(
                    "HTTP request completed",
                    extra={
                        "method": method if method in _REQUEST_METHODS else "OTHER",
                        "route": route.path if isinstance(route, Route) else None,
                        "status_code": status_code,
                        "duration_ms": round((perf_counter() - started_at) * 1000, 3),
                    },
                )
            finally:
                request_id_context.reset(token)


class UnhandledErrorMiddleware:
    """在发送响应前统一处理未知异常，使 CORS 和请求标识仍能生效。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def track_response_start(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, track_response_start)
        except Exception:
            logger.exception("Unhandled application error")
            if response_started:
                # 响应开始后不能再写一个状态码，关闭连接并隐藏原始异常。
                raise RuntimeError("HTTP response interrupted") from None
            response = error_response(
                Request(scope),
                status_code=500,
                code=50000,
                message="Internal server error",
            )
            await response(scope, receive, send)
