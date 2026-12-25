"""No external model, Redis, or Loki calls."""
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.api.monitoring_router import create_monitoring_router
from app.schemas.monitoring import RequestEvent, RequestSummary
from app.services.guardrails.integration import GuardrailRejected
from app.services.observability.guardrail_metrics import project_guardrails, build_guardrail_analytics
from app.services.observability.http_instrumentation import observe_rag_run, _RequestObservation, _STATE
from app.services.observability.loki_client import QueryWindow, ns

NOW = datetime.now(timezone.utc)
WIN = QueryWindow.resolve(NOW-timedelta(hours=1), NOW)
USER = uuid4()


def decision(stage, status="allowed"):
    return {"status": status, "reason": f"{stage}_policy" + ("_passed" if status == "allowed" else ""),
            "attempted": True, "latency_ms": 500.0, "model": "openai/gpt-oss-20b",
            "policy_version": f"cybershield-{stage}-v1"}


def blocked():
    return {"input": decision("input", "blocked"), "output": {"status": "not_run"}}


def event(guards=None):
    return RequestEvent(event="rag_http_completed", timestamp=NOW-timedelta(seconds=2),
        http_request_id=uuid4(), started_at=NOW-timedelta(seconds=3),
        http_status=403 if guards else 401, user_id=USER if guards else None,
        duration_ms=1000.0, pipeline_state="failed_without_result" if guards else "not_started",
        guardrails=guards)


class ProjectionTests(TestCase):
    def test_allowlist_and_no_payload(self):
        raw = blocked()
        raw["input"]["query"] = "private text"
        raw["input"]["reason"] = "private text"
        result = project_guardrails(raw,"rag_input_blocked","input")
        self.assertNotIn("private text",result.model_dump_json())
        self.assertEqual(result.output.status,"not_run")

    def test_old_event_and_list_projection(self):
        legacy=event().model_dump()
        del legacy["guardrails"]
        self.assertIsNone(RequestEvent.model_validate(legacy).guardrails)
        e=event(project_guardrails(blocked(),"rag_input_blocked","input"))
        self.assertEqual(RequestSummary.from_event(e).guardrails.error_code,"rag_input_blocked")

    def test_rejected_without_rag_and_unknown_usage(self):
        e=event(project_guardrails(blocked(),"rag_input_blocked","input"))
        report=build_guardrail_analytics(WIN,[(ns(e.timestamp),e),(ns(e.timestamp)-1,event())])
        self.assertEqual(report.observed_requests,1)
        self.assertEqual(report.unobserved_requests,1)
        self.assertEqual(report.rejected_requests,1)
        self.assertEqual(report.input.attempted_checks_without_token_usage,1)
        self.assertEqual(report.output.attempted_checks,0)
        self.assertIsNone(report.output.stage_latency.mean_ms)

    def test_empty_window(self):
        report=build_guardrail_analytics(WIN,[])
        self.assertEqual(report.observed_requests,0)
        self.assertFalse(report.token_usage_available)


class HookTests(IsolatedAsyncioTestCase):
    async def test_rejection_preserved(self):
        obs=_RequestObservation(payload_enabled=True)
        req=SimpleNamespace(state=SimpleNamespace(**{_STATE:obs}))
        error=GuardrailRejected("rag_input_blocked","input",blocked())
        class Service:
            async def run(self, payload):
                raise error
        with self.assertRaises(GuardrailRejected) as raised:
            await observe_rag_run(req,SimpleNamespace(id=USER),Service(),None)
        self.assertIs(raised.exception,error)
        self.assertEqual(obs.guardrails.input.status,"blocked")
        self.assertIsNone(obs.rag)
        self.assertIsNone(obs.payload)

    async def test_returned_guardrails_even_if_rag_projection_fails(self):
        obs=_RequestObservation(payload_enabled=False)
        req=SimpleNamespace(state=SimpleNamespace(**{_STATE:obs}))
        result={"diagnostics":{"guardrails":{"input":decision("input"),"output":decision("output")}}}
        class Service:
            async def run(self, payload):
                return result
        self.assertIs(await observe_rag_run(req,SimpleNamespace(id=USER),Service(),None),result)
        self.assertEqual(obs.guardrails.output.status,"allowed")


class EndpointTests(TestCase):
    def test_rbac_and_analytics(self):
        e=event(project_guardrails(blocked(),"rag_input_blocked","input"))
        class Client:
            def _events(self,window,*,limit,before_ns):
                return [(ns(e.timestamp),e)]
        def admin(authorization: str | None=Header(None)):
            if authorization != "Bearer admin":
                raise HTTPException(403)
            return SimpleNamespace(id=USER)
        app=FastAPI()
        app.include_router(create_monitoring_router(admin,lambda:False,Client),prefix="/api/v1")
        with TestClient(app) as client:
            path="/api/v1/admin/monitoring/guardrails"
            self.assertEqual(client.get(path).status_code,403)
            r=client.get(path,headers={"Authorization":"Bearer admin"})
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["rejection_codes"],{"rag_input_blocked":1})
            self.assertEqual(r.headers["cache-control"],"no-store")


class HTTPDeliveryTests(TestCase):
    def test_rejected_request_written_to_event_stream(self):
        from pathlib import Path
        import tempfile
        import json
        from unittest.mock import patch
        from contextlib import asynccontextmanager
        from fastapi import Request
        from app.api.http_middleware import configure_http
        from app.api.guardrail_errors import guardrail_error_response
        from app.services.observability.http_instrumentation import observed_lifespan, RAGObservationMiddleware
        from app.services.observability.logging_config import ObservabilityLoggingConfig

        @asynccontextmanager
        async def original(app):
            yield

        class Service:
            async def run(self, payload):
                raise GuardrailRejected("rag_input_blocked","input",blocked())

        app=FastAPI(lifespan=observed_lifespan(original, app_env="local"))
        configure_http(app)
        app.add_middleware(RAGObservationMiddleware)

        @app.post("/api/v1/rag/ask")
        async def ask(request: Request):
            try:
                return await observe_rag_run(request,SimpleNamespace(id=USER),Service(),None)
            except GuardrailRejected as exc:
                return guardrail_error_response(request,exc)

        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            config=ObservabilityLoggingConfig(enabled=True,payload_enabled=True,app_env="local",log_dir=path)
            with patch.object(ObservabilityLoggingConfig,"from_env",return_value=config):
                with TestClient(app) as client:
                    result=client.post("/api/v1/rag/ask",json={"query":"private input"})
            self.assertEqual(result.status_code,403)
            e=RequestEvent.model_validate_json((path/"events.jsonl").read_text().strip())
            self.assertEqual(str(e.http_request_id),result.headers["X-Request-ID"])
            self.assertEqual(e.guardrails.error_code,"rag_input_blocked")
            self.assertIsNone(e.rag)
            self.assertNotIn("private input",(path/"events.jsonl").read_text())
            self.assertFalse((path/"payloads.jsonl").exists() and (path/"payloads.jsonl").stat().st_size)


class CacheAnalyticsTests(TestCase):
    def test_cache_hits_are_still_guarded(self):
        from app.services.observability.telemetry_schemas import RAGMetrics
        rag=RAGMetrics(
            rag_request_id=uuid4(),status="success",pipeline_ms=1200.0,retrieval_ms=100.0,
            generation_ms=500.0,context_ms=1.0,retrieved_chunks=5,context_passages=5,cited_sources=1,
            retrieval_strategy="dense_reranked",reranking_attempted=False,reranking_applied=False,
            generation_fallback_used=False,generation_attempts=(),
            embedding_cache={"state":"disabled"},retrieval_cache={"state":"hit","hits":1,"misses":0},
            answer_cache={"state":"hit","hits":1,"misses":0})
        e=RequestEvent(event="rag_http_completed", timestamp=NOW-timedelta(seconds=2),
            http_request_id=uuid4(),started_at=NOW-timedelta(seconds=3),http_status=200,user_id=USER,
            duration_ms=1400.0,pipeline_state="returned",rag=rag,generation_usage=rag.generation_usage(),
            guardrails=project_guardrails({"input":decision("input"),"output":decision("output")}))
        report=build_guardrail_analytics(WIN,[(ns(e.timestamp),e)])
        self.assertEqual(report.answer_cache_hits_observed,1)
        self.assertEqual(report.answer_cache_hits_output_allowed,1)
        self.assertEqual(report.output.attempted_checks_without_token_usage,1)
        self.assertEqual(e.generation_usage.attempted_routes,0)
