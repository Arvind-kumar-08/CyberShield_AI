"""Pure ASGI request correlation, safe access logs and final error boundary."""

import logging
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.http_errors import error_response, register_exception_handlers


logger = logging.getLogger(__name__)
KNOWN_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "CONNECT", "TRACE"}


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Never intercept lifespan or WebSocket messages.
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        # Never trust a client-supplied request identifier as our correlation ID.
        request_id = str(uuid4())
        scope.setdefault("state", {})["http_request_id"] = request_id
        status_code = 0
        response_started = False

        async def send_with_context(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                # Time until response headers, not necessarily total time to
                # transmit a stream or finish request-scoped cleanup.
                headers["X-Process-Time-Ms"] = f"{(perf_counter() - started) * 1000:.3f}"
            await send(message)

        try:
            await self.app(scope, receive, send_with_context)
        except Exception as exc:
            logger.error(
                "unhandled_http_error http_request_id=%s error_type=%s response_started=%s",
                request_id, type(exc).__name__, response_started,
            )
            if response_started:
                # ASGI cannot send a second response after headers were sent.
                raise
            await error_response(Request(scope), 500)(scope, receive, send_with_context)
        finally:
            # Use route templates rather than raw user-controlled URLs.
            route = scope.get("route")
            route_template = getattr(route, "path", None) or "<unmatched>"
            method = scope.get("method", "")
            if method not in KNOWN_METHODS:
                method = "OTHER"
            logger.info(
                "http_request http_request_id=%s method=%s route=%s status=%s duration_ms=%.3f",
                request_id, method, route_template, status_code or "not_sent",
                (perf_counter() - started) * 1000,
            )


def configure_http(app: FastAPI) -> None:
    """Register once, before the application starts serving requests."""
    register_exception_handlers(app)
    from app.api.request_limits import RequestBodyLimitMiddleware
    app.add_middleware(RequestBodyLimitMiddleware)
    app.add_middleware(RequestContextMiddleware)
    from app.api.web_security import configure_web_security
    configure_web_security(app)
