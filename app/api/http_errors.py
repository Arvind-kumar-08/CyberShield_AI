"""Central HTTP exception mapping. Never echo exception text or request input."""

import logging
from http import HTTPStatus
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from app.api.rag_mapper import InvalidRAGResult, RAGExecutionFailed
from app.schemas.error import ErrorResponse


logger = logging.getLogger(__name__)

ERRORS = {
    400: ("bad_request", "Invalid request."),
    401: ("unauthorized", "Authentication is required."),
    403: ("forbidden", "Access is forbidden."),
    404: ("not_found", "Resource not found."),
    405: ("method_not_allowed", "HTTP method not allowed."),
    409: ("conflict", "Request conflicts with the current resource state."),
    413: ("payload_too_large", "Request payload is too large."),
    415: ("unsupported_media_type", "Unsupported media type."),
    422: ("validation_error", "Invalid request. Check the submitted fields."),
    429: ("rate_limited", "Too many requests. Please retry later."),
    500: ("internal_server_error", "Unable to process the request."),
    502: ("bad_gateway", "An upstream service is unavailable."),
    503: ("service_unavailable", "Service is temporarily unavailable. Please try again later."),
    504: ("gateway_timeout", "An upstream service timed out."),
}


def error_response(
    request: Request,
    status_code: int,
    headers: dict[str, str] | None = None,
) -> Response:
    # Generate a fallback ID if this handler is ever used independently.
    request_id = getattr(request.state, "http_request_id", None) or str(uuid4())
    response_headers = {
        "Cache-Control": "no-store",
        "X-Request-ID": request_id,
    }
    # Preserve protocol-significant headers but never forward arbitrary
    # exception headers or the exception's detail string.
    for name, value in (headers or {}).items():
        if name.lower() in {"allow", "retry-after", "www-authenticate", "location"}:
            response_headers[name] = value

    if status_code < 200 or status_code in (204, 205, 304):
        return Response(status_code=status_code, headers=response_headers)

    code, detail = ERRORS.get(status_code, ("http_error", "Request could not be completed."))
    if status_code not in ERRORS:
        try:
            detail = HTTPStatus(status_code).phrase
        except ValueError:
            pass
    payload = ErrorResponse(error_code=code, detail=detail, request_id=request_id)
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(mode="json"),
        headers=response_headers,
    )


async def validation_error(request: Request, exc: RequestValidationError) -> Response:
    # Pydantic's errors may contain raw input, custom messages and unknown keys.
    # Do not expose or log any of those values.
    return error_response(request, 422)


async def http_error(request: Request, exc: HTTPException) -> Response:
    return error_response(request, exc.status_code, exc.headers)


async def unavailable_error(request: Request, exc: Exception) -> Response:
    logger.warning(
        "rag_unavailable http_request_id=%s error_type=%s",
        getattr(request.state, "http_request_id", "unknown"),
        type(exc).__name__,
    )
    return error_response(request, 503)


async def invalid_result(request: Request, exc: InvalidRAGResult) -> Response:
    logger.error(
        "rag_contract_error http_request_id=%s",
        getattr(request.state, "http_request_id", "unknown"),
    )
    return error_response(request, 500)


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(RAGExecutionFailed, unavailable_error)
    app.add_exception_handler(TimeoutError, unavailable_error)
    app.add_exception_handler(InvalidRAGResult, invalid_result)
