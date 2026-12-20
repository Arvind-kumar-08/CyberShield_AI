"""Attach overview and latency routes to the existing protected monitoring router."""
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from app.api.monitoring_router import ERRORS, TimeParam, _call, _window
from app.schemas.error import ErrorResponse
from app.schemas.monitoring_analytics import DashboardOverview, LatencyAnalytics
from app.services.observability.loki_client import MonitoringUnavailable
from app.services.observability.monitoring_analytics import (
    AnalyticsRangeTooDense, build_latency, build_overview, choose_buckets, scan_events,
)


def _dense_response(request):
    request_id = getattr(request.state, "http_request_id", None) or str(uuid4())
    body = ErrorResponse(error_code="analytics_range_too_dense",
                         detail="Too many events to calculate complete statistics. Select a shorter time range.",
                         request_id=request_id)
    return JSONResponse(status_code=422, content=body.model_dump(mode="json"),
                        headers={"Cache-Control":"no-store", "X-Request-ID":request_id})


def _collect(client, window):
    # _call would erase our explicit range-too-dense error, so keep that
    # business exception separate while preserving standard upstream mapping.
    try:
        return scan_events(client, window)
    except AnalyticsRangeTooDense:
        raise
    except MonitoringUnavailable:
        raise HTTPException(503, detail="Monitoring storage is temporarily unavailable.") from None


def register_analytics_routes(router, admin_dependency, client_factory):
    @router.get("/overview", response_model=DashboardOverview, responses=ERRORS)
    def overview(
        request: Request, response: Response, admin=Depends(admin_dependency),
        start: TimeParam = None, end: TimeParam = None,
    ):
        response.headers["Cache-Control"] = "no-store"
        window = _window(start, end)
        try:
            rows = _collect(client_factory(),window)
        except AnalyticsRangeTooDense:
            return _dense_response(request)
        return build_overview(window, rows)

    @router.get("/latency", response_model=LatencyAnalytics, responses=ERRORS)
    def latency(
        request: Request, response: Response, admin=Depends(admin_dependency),
        start: TimeParam = None, end: TimeParam = None,
        bucket_minutes: Annotated[int | None, Query(ge=5, le=1440, description="One of 5, 15, 60, 360, 1440; default auto")] = None,
    ):
        response.headers["Cache-Control"] = "no-store"
        window = _window(start,end)
        bucket = _call(choose_buckets,window,bucket_minutes)
        try:
            rows = _collect(client_factory(),window)
        except AnalyticsRangeTooDense:
            return _dense_response(request)
        return _call(build_latency,window,rows,bucket)
