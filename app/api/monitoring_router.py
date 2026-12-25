"""Admin monitoring HTTP interface; uses the application's RBAC dependency."""
from datetime import datetime
import logging
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.schemas.error import ErrorResponse
from app.schemas.monitoring import RequestEvent, RequestPage, RequestPayload
from app.services.observability.loki_client import (
    InvalidWindow, LokiClient, MonitoringNotFound, MonitoringUnavailable, QueryWindow,
)

logger = logging.getLogger(__name__)
ERRORS = {code: {"model": ErrorResponse} for code in (401, 403, 404, 422, 503, 500)}
TimeParam = Annotated[datetime | None, Query(description="Timezone-aware ISO 8601 timestamp")]
CursorParam = Annotated[str | None, Query(pattern=r"^[0-9]{1,20}$")]


def _window(start, end, default_hours=1):
    try:
        return QueryWindow.resolve(start, end, default_hours=default_hours)
    except (InvalidWindow, OverflowError):
        raise HTTPException(422, detail="Use a valid timezone-aware monitoring range of at most 7 days.") from None


def _call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except InvalidWindow:
        raise HTTPException(422, detail="Invalid monitoring range or cursor.") from None
    except MonitoringNotFound:
        raise HTTPException(404, detail="Monitoring record not found in the selected range.") from None
    except MonitoringUnavailable:
        raise HTTPException(503, detail="Monitoring storage is temporarily unavailable.") from None


def create_monitoring_router(admin_dependency, payload_access_enabled, client_factory=LokiClient):
    router = APIRouter(prefix="/admin/monitoring", tags=["Admin Monitoring"])

    @router.get("/requests", response_model=RequestPage, responses=ERRORS)
    def list_requests(
        response: Response,
        admin=Depends(admin_dependency),
        start: TimeParam = None,
        end: TimeParam = None,
        before_ns: CursorParam = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        http_status: Annotated[int | None, Query(ge=100, le=599)] = None,
        rag_status: Literal["success", "abstained", "failed"] | None = None,
        user_id: UUID | None = None,
    ):
        response.headers["Cache-Control"] = "no-store"
        if before_ns is not None and (start is None or end is None):
            raise HTTPException(422, detail="Pagination requires the original start and end.")
        window = _window(start, end)
        return _call(client_factory().list_requests, window, limit=limit,
                     before_ns=int(before_ns) if before_ns is not None else None,
                     http_status=http_status, rag_status=rag_status, user_id=user_id)

    @router.get("/requests/{request_id}", response_model=RequestEvent, responses=ERRORS)
    def get_request(
        request_id: UUID, response: Response, admin=Depends(admin_dependency),
        start: TimeParam = None, end: TimeParam = None,
    ):
        response.headers["Cache-Control"] = "no-store"
        return _call(client_factory().get_request, _window(start, end, default_hours=24), request_id)

    @router.get("/requests/{request_id}/payload", response_model=RequestPayload, responses=ERRORS)
    def get_payload(
        request_id: UUID, response: Response, admin=Depends(admin_dependency),
        start: TimeParam = None, end: TimeParam = None,
    ):
        response.headers["Cache-Control"] = "no-store"
        if not payload_access_enabled():
            raise HTTPException(403, detail="Administrative payload inspection is disabled.")
        payload = _call(client_factory().get_payload, _window(start, end, default_hours=24), request_id)
        # Audit only IDs in the application console, never returned payload text.
        logger.info("admin_payload_read admin_id=%s target_http_request_id=%s", admin.id, request_id)
        return payload

    from app.api.analytics_routes import register_analytics_routes
    register_analytics_routes(router, admin_dependency, client_factory)
    from app.api.usage_routes import register_usage_routes
    register_usage_routes(router, admin_dependency, client_factory)
    from app.api.reliability_routes import register_reliability_routes
    register_reliability_routes(router, admin_dependency, client_factory)

    from app.api.guardrail_monitoring_routes import register_guardrail_routes
    register_guardrail_routes(router, admin_dependency, client_factory)

    return router
