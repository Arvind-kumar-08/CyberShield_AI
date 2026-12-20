"""Attach protected cache and error analytics endpoints."""
from typing import Annotated
from fastapi import Depends, Query, Request, Response

from app.api.monitoring_router import ERRORS, TimeParam, _call, _window
from app.api.analytics_routes import _collect, _dense_response
from app.schemas.monitoring_reliability import CacheAnalytics, ErrorAnalytics
from app.services.observability.monitoring_analytics import AnalyticsRangeTooDense, choose_buckets
from app.services.observability.monitoring_reliability import build_cache, build_errors

BucketParam = Annotated[int | None, Query(ge=5,le=1440,
    description="One of 5, 15, 60, 360, 1440; default auto")]


def register_reliability_routes(router, admin_dependency, client_factory):
    def aggregate(request,response,start,end,bucket_minutes,builder):
        response.headers["Cache-Control"]="no-store"
        window=_window(start,end)
        bucket=_call(choose_buckets,window,bucket_minutes)
        try:
            rows=_collect(client_factory(),window)
        except AnalyticsRangeTooDense:
            return _dense_response(request)
        return _call(builder,window,rows,bucket)

    @router.get("/cache",response_model=CacheAnalytics,responses=ERRORS)
    def cache(request:Request,response:Response,admin=Depends(admin_dependency),
              start:TimeParam=None,end:TimeParam=None,bucket_minutes:BucketParam=None):
        return aggregate(request,response,start,end,bucket_minutes,build_cache)

    @router.get("/errors",response_model=ErrorAnalytics,responses=ERRORS)
    def errors(request:Request,response:Response,admin=Depends(admin_dependency),
               start:TimeParam=None,end:TimeParam=None,bucket_minutes:BucketParam=None):
        return aggregate(request,response,start,end,bucket_minutes,build_errors)
