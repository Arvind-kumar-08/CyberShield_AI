"""Pure ASGI body boundary, inside the existing HTTP correlation middleware.

Buffer only small ordinary request bodies. The exact PDF upload endpoint
keeps its existing authentication-first streaming parser and byte cap.
"""
import asyncio
import logging

from pydantic import ValidationError
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.http_errors import error_response
from app.core.request_limit_config import get_request_limit_settings

logger = logging.getLogger(__name__)
UPLOAD_PATH = "/api/v1/admin/documents/upload"


class BodyRejected(Exception):
    def __init__(self, status: int, reason: str):
        self.status = status
        self.reason = reason
        super().__init__(reason)


def _declared_length(scope: Scope) -> int | None:
    headers = scope.get("headers", ())
    lengths = [v for k, v in headers if k.lower() == b"content-length"]
    transfer = [v for k, v in headers if k.lower() == b"transfer-encoding"]
    encoding = [v for k, v in headers if k.lower() == b"content-encoding"]
    # HTTP server still owns wire framing. These checks apply only to ASGI
    # headers as delivered, not a replacement for server/proxy validation.
    if len(lengths) > 1 or (lengths and transfer):
        raise BodyRejected(400, "ambiguous_body_length")
    if transfer and (len(transfer) != 1 or transfer[0].strip().lower() != b"chunked"):
        raise BodyRejected(400, "invalid_transfer_encoding")
    if encoding and (len(encoding) != 1 or encoding[0].strip().lower() != b"identity"):
        raise BodyRejected(415, "unsupported_content_encoding")
    if not lengths:
        return None
    value = lengths[0].strip()
    if not value or not value.isdigit():
        raise BodyRejected(400, "invalid_content_length")
    # Avoid converting an untrusted arbitrarily large digit string.
    significant = value.lstrip(b"0") or b"0"
    if len(significant) > 12:
        raise BodyRejected(413, "declared_body_too_large")
    return int(significant)


async def _read_body(receive: Receive, *, limit: int, declared: int | None,
                     timeout: float) -> bytes | None:
    buffer = bytearray()
    try:
        # One deadline for the complete body, not a fresh deadline per chunk.
        async with asyncio.timeout(timeout):
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return None
                if message["type"] != "http.request":
                    raise BodyRejected(400, "invalid_body_event")
                chunk = message.get("body", b"")
                if len(chunk) > limit - len(buffer):
                    raise BodyRejected(413, "streamed_body_too_large")
                buffer.extend(chunk)
                if declared is not None and len(buffer) > declared:
                    raise BodyRejected(400, "body_length_mismatch")
                if not message.get("more_body", False):
                    break
    except TimeoutError:
        raise BodyRejected(408, "body_read_timeout") from None
    if declared is not None and len(buffer) != declared:
        raise BodyRejected(400, "body_length_mismatch")
    return bytes(buffer)


class RequestBodyLimitMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def _reject(self, scope: Scope, receive: Receive, send: Send,
                      rejection: BodyRejected) -> None:
        logger.info(
            "request_body_rejected http_request_id=%s status=%d reason=%s",
            scope.get("state", {}).get("http_request_id", "unknown"),
            rejection.status, rejection.reason,
        )
        # Use the existing status-based contract without requiring
        # KnownAPIError or registering an additional error handler.
        await error_response(Request(scope), rejection.status)(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Exact local route and method. No prefix or Content-Type based bypass.
        # The upload route has its own streaming size and metadata checks.
        is_upload = scope.get("method") == "POST" and scope.get("path") == UPLOAD_PATH
        try:
            declared = _declared_length(scope)
            if not is_upload:
                try:
                    config = get_request_limit_settings()
                except ValidationError:
                    raise BodyRejected(503, "request_limit_configuration_invalid") from None
                if declared is not None and declared > config.max_body_bytes:
                    raise BodyRejected(413, "declared_body_too_large")
                body = await _read_body(
                    receive, limit=config.max_body_bytes, declared=declared,
                    timeout=config.body_timeout_seconds,
                )
        except BodyRejected as exc:
            await self._reject(scope, receive, send, exc)
            return

        if is_upload:
            # Crucially, no receive call before the original upload auth.
            await self.app(scope, receive, send)
            return

        if body is None:
            # Peer disconnected before body completion; no application work.
            return

        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            # Forward later disconnect notifications; do not replay forever.
            return await receive()

        await self.app(scope, replay, send)
