"""CORS and response protection, outside existing HTTP request middleware."""
import logging
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI
from starlette.datastructures import MutableHeaders
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.web_security_config import WebSecuritySettings

logger = logging.getLogger(__name__)
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
ALLOW_HEADERS = ("Authorization", "Content-Type", "Accept")
EXPOSE_HEADERS = ("X-Request-ID", "X-Process-Time-Ms", "Retry-After")
API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
DOCS_CSP = "frame-ancestors 'none'; base-uri 'none'"


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, *, config: WebSecuritySettings, docs_paths: tuple[str, ...]):
        self.app = app
        self.config = config
        self.docs_paths = frozenset(docs_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = perf_counter()

        async def secure_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"

                # Preserve existing policy if an endpoint deliberately sets one.
                if "content-security-policy" not in headers:
                    is_docs = (scope.get("path") in self.docs_paths
                               and headers.get("content-type", "").lower().startswith("text/html"))
                    headers["Content-Security-Policy"] = DOCS_CSP if is_docs else API_CSP

                # Never infer HTTPS from arbitrary forwarding headers.
                if self.config.hsts_enabled and scope.get("scheme") == "https":
                    headers["Strict-Transport-Security"] = f"max-age={self.config.hsts_max_age}"
                # Ensure origin-dependent responses cannot be mixed by a cache.
                vary_values = ", ".join(headers.getlist("vary"))
                vary_tokens = {v.strip().lower() for v in vary_values.split(",")}
                if "origin" not in vary_tokens and "*" not in vary_tokens:
                    headers["Vary"] = f"{vary_values}, Origin" if vary_values else "Origin"

                # CORSMiddleware handles preflights outside RequestContextMiddleware.
                # Provide the same response correlation/timing fields there.
                if "x-request-id" not in headers:
                    request_id = str(uuid4())
                    scope.setdefault("state", {})["http_request_id"] = request_id
                    headers["X-Request-ID"] = request_id
                    headers["X-Process-Time-Ms"] = f"{(perf_counter() - started)*1000:.3f}"
                    headers["Cache-Control"] = "no-store"
                    logger.info("browser_boundary_response http_request_id=%s status=%s",
                                request_id, message["status"])
            await send(message)

        await self.app(scope, receive, secure_send)


def configure_web_security(app: FastAPI) -> None:
    """Call AFTER existing RequestContextMiddleware registration."""
    config = WebSecuritySettings()  # invalid policy fails at startup/import
    docs_paths = tuple(path for path in (
        app.docs_url, app.redoc_url, app.swagger_ui_oauth2_redirect_url
    ) if path)
    app.add_middleware(
        CORSMiddleware, allow_origins=config.origins, allow_methods=METHODS,
        allow_headers=ALLOW_HEADERS, allow_credentials=False,
        expose_headers=EXPOSE_HEADERS, max_age=config.preflight_max_age,
    )
    app.add_middleware(SecurityHeadersMiddleware, config=config, docs_paths=docs_paths)
