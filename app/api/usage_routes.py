"""Protected dashboard usage API, registered on the existing admin router."""
from typing import Annotated
from fastapi import Depends, Query, Request, Response

from app.api.monitoring_router import ERRORS, TimeParam, _call, _window
from app.api.analytics_routes import _collect, _dense_response
from app.schemas.monitoring_usage import TokenUsageAnalytics
from app.services.observability.monitoring_analytics import AnalyticsRangeTooDense, choose_buckets
from app.services.observability.monitoring_usage import build_usage


def register_usage_routes(router, admin_dependency, client_factory):
    @router.get("/token-usage", response_model=TokenUsageAnalytics, responses=ERRORS)
    def token_usage(
        request: Request, response: Response, admin=Depends(admin_dependency),
        start: TimeParam = None, end: TimeParam = None,
        bucket_minutes: Annotated[int | None, Query(ge=5, le=1440,
            description="One of 5, 15, 60, 360, 1440; default auto")] = None,
    ):
        response.headers["Cache-Control"] = "no-store"
        window = _window(start,end)
        bucket = _call(choose_buckets,window,bucket_minutes)
        try:
            rows = _collect(client_factory(),window)
        except AnalyticsRangeTooDense:
            return _dense_response(request)
        return _call(build_usage,window,rows,bucket)
