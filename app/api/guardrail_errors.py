"""RAG-specific HTTP response adapter independent of older error registries."""
from uuid import uuid4

from starlette.requests import Request
from starlette.responses import JSONResponse

from app.schemas.error import ErrorResponse
from app.services.guardrails.integration import ERRORS, GuardrailRejected


def guardrail_error_response(request: Request, exc: GuardrailRejected) -> JSONResponse:
    # Never serialize exception diagnostics or question/candidate text.
    code = exc.code if exc.code in ERRORS else "rag_guardrail_unavailable"
    status, detail = ERRORS[code]
    request_id = str(getattr(request.state, "http_request_id", None) or uuid4())
    body = ErrorResponse(error_code=code, detail=detail, request_id=request_id)
    return JSONResponse(
        status_code=status,
        content=body.model_dump(mode="json"),
        headers={"Cache-Control": "no-store", "X-Request-ID": request_id},
    )
