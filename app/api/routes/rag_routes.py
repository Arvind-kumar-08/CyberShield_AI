"""Local HTTP endpoint for the CyberShield RAG service."""

import logging

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.api.dependencies import RAGServiceDep
from app.api.auth_dependencies import CurrentUserDep
from app.api.rag_mapper import (
    InvalidRAGResult,
    RAGExecutionFailed,
    to_ask_response,
)
from app.schemas.error import ErrorResponse
from app.schemas.rag import AskRequest, AskResponse
from app.services.rag.rag_schemas import RAGRequest
from app.services.observability.http_instrumentation import observe_rag_run, observe_public_answer
from app.services.guardrails.integration import GuardrailRejected
from app.api.guardrail_errors import guardrail_error_response


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/rag", tags=["RAG"])


@router.post(
    "/ask",
    response_model=AskResponse,
    status_code=status.HTTP_200_OK,
    summary="Ask a cybersecurity question",
    responses={403: {"model": ErrorResponse, "description": "Request or answer blocked by safety policy"}, 429: {"model": ErrorResponse, "description": "Rate limit exceeded"}, 
        401: {"model": ErrorResponse, "description": "Authentication required"},
        422: {"model": ErrorResponse, "description": "Invalid request"},
        503: {"model": ErrorResponse, "description": "RAG service temporarily unavailable"},
        500: {"model": ErrorResponse, "description": "Unexpected server error"},
    },
)
async def ask(
    payload: AskRequest,
    user: CurrentUserDep,
    service: RAGServiceDep,
    request: Request,
    response: Response,
) -> AskResponse:
    """Return a grounded answer or a safe abstention.

    The request-scoped service dependency owns the resource lease and cleanup.
    Provider configuration, caching and corpus selection are server-owned.
    """
    # Do not persist a potentially sensitive answer in an HTTP proxy cache.
    # This is independent of application-level Redis caching.
    response.headers["Cache-Control"] = "no-store"

    try:
        try:
            result = await observe_rag_run(request, user, service, RAGRequest(query=payload.query))
        except GuardrailRejected as exc:
            return guardrail_error_response(request, exc)
        public_response = to_ask_response(result)
        observe_public_answer(request, payload.query, public_response)

        logger.info(
            "rag_completed http_request_id=%s rag_request_id=%s status=%s",
            getattr(request.state, "http_request_id", "unknown"),
            public_response.request_id,
            public_response.status,
        )

        return public_response

    except HTTPException:
        raise

    except (RAGExecutionFailed, TimeoutError) as exc:
        logger.warning(
            "RAG execution unavailable",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service is temporarily unavailable. Please try again later.",
            headers={"Cache-Control": "no-store"},
        ) from None

    except InvalidRAGResult:
        logger.error("RAG internal result failed public contract validation")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to process the request.",
            headers={"Cache-Control": "no-store"},
        ) from None

    except Exception as exc:
        # Do not include query text, provider errors or credentials in logs
        # or return them to the caller. Central handling follows in Phase 34.6.
        logger.error(
            "Unexpected RAG execution failure",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to process the request.",
            headers={"Cache-Control": "no-store"},
        ) from None
