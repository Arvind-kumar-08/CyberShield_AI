"""Admin-only safety analytics using the existing bounded Loki scan."""
from fastapi import Depends, Request, Response

from app.api.monitoring_router import ERRORS, TimeParam, _window
from app.api.analytics_routes import _collect, _dense_response
from app.services.observability.guardrail_metrics import GuardrailAnalytics, build_guardrail_analytics
from app.services.observability.monitoring_analytics import AnalyticsRangeTooDense


def register_guardrail_routes(router, admin_dependency, client_factory):
    @router.get("/guardrails", response_model=GuardrailAnalytics, responses=ERRORS)
    def guardrails(
        request: Request, response: Response, admin=Depends(admin_dependency),
        start: TimeParam = None, end: TimeParam = None,
    ):
        response.headers["Cache-Control"] = "no-store"
        window = _window(start, end)
        try:
            rows = _collect(client_factory(), window)
        except AnalyticsRangeTooDense:
            return _dense_response(request)
        return build_guardrail_analytics(window, rows)
