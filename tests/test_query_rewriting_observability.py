"""Offline projection, storage contract, aggregation, and HTTP RBAC regression tests."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4
import json

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.api.monitoring_router import create_monitoring_router
from app.schemas.monitoring import RequestEvent, RequestSummary
from app.services.observability.logging_config import ObservabilityLoggingConfig
from app.services.observability.structured_logger import ObservabilityLogger
from app.services.observability.metrics import capture_rag_metrics
from app.services.observability.telemetry_schemas import HTTPRequestMetric
from app.services.observability.monitoring_usage import build_usage
from app.services.observability.loki_client import QueryWindow, ns

NOW=datetime.now(timezone.utc)
WIN=QueryWindow.resolve(NOW-timedelta(hours=1),NOW,now=NOW)
USER=uuid4()

def raw(status="rewritten",attempted=True,reason="validated_format",usage=None,**extra):
    return dict(status=status,attempted=attempted,reason=reason,latency_ms=1000.0 if attempted else 0.5,
                model="openai/gpt-oss-20b" if attempted else None,prompt_version="rewrite-v1",
                usage=usage or {}, **extra)

def response(rewrite=None):
    return dict(request_id=str(uuid4()),status="success",query="SECRET QUERY",
        diagnostics=dict(query_rewriting=rewrite,total_latency_ms=2500.0,
            retrieval_latency_ms=700.0,context_latency_ms=1.0,generation_latency_ms=799.0,
            retrieved_chunk_count=5,context_passage_count=5,cited_source_count=1,
            retrieval_strategy="dense",retrieval_diagnostics=dict(reranking_attempted=False,
                reranking_applied=False)),
        generation=dict(provider="groq",model="openai/gpt-oss-120b",diagnostics=dict(
            fallback_used=False,attempts=[dict(provider="groq",model="openai/gpt-oss-120b",
            status="success",usage=dict(input_tokens=30,output_tokens=10,total_tokens=40))])))

def metric(rewrite=None):
    return capture_rag_metrics(response(rewrite),SimpleNamespace(
        embedding_cache=None,retrieval_cache=None,answer_cache=None))

def envelope(rewrite=None):
    return HTTPRequestMetric(http_request_id=uuid4(),started_at=NOW,user_id=USER,
        http_status=200,duration_ms=2600.0,pipeline_state="returned",rag=metric(rewrite))

def event(rewrite=None):
    e=envelope(rewrite)
    return RequestEvent(**e.model_dump(),timestamp=NOW,event="rag_http_completed",
        generation_usage=e.rag.generation_usage())

def rows(*events):
    return [(ns(WIN.end)-1000*(i+1),e) for i,e in enumerate(events)]

class RewriteObservationTests(TestCase):
    def test_projection_and_no_query_content(self):
        m=metric(raw(usage={"input_tokens":249,"output_tokens":258,"total_tokens":507},
            original_query="SECRET ORIGINAL",retrieval_query="SECRET RETRIEVAL"))
        self.assertEqual(m.query_rewriting.total_tokens,507)
        self.assertNotIn("SECRET",m.model_dump_json())
        self.assertEqual(m.generation_usage().known_input_tokens,30)

    def test_unrecognized_reason_is_not_logged(self):
        self.assertEqual(metric(raw(reason="SECRET")).query_rewriting.reason,"other")

    def test_invalid_optional_metric_preserves_request(self):
        for r in (raw(status="rewritten",attempted=False),raw(usage={"input_tokens":-1}),
                  raw(status="invalid"),{"status":"rewritten"}):
            m=metric(r)
            self.assertIsNone(m.query_rewriting)
            self.assertEqual(m.status,"success")

    def test_old_events_validate(self):
        data=event().model_dump(mode="json")
        data["rag"].pop("query_rewriting")
        old=RequestEvent.model_validate(data)
        self.assertIsNone(old.rag.query_rewriting)
        self.assertIsNone(RequestSummary.from_event(old).query_rewriting)

    def test_actual_log_sink_and_summary(self):
        e=envelope(raw(usage={"input_tokens":0,"total_tokens":123}))
        with TemporaryDirectory() as tmp:
            with ObservabilityLogger(ObservabilityLoggingConfig(enabled=True,log_dir=Path(tmp))) as logger:
                self.assertTrue(logger.write_http_metric(e))
            line=(Path(tmp)/"events.jsonl").read_text()
            parsed=RequestEvent.model_validate_json(line)
            self.assertEqual(RequestSummary.from_event(parsed).query_rewriting.total_tokens,123)
            self.assertNotIn("SECRET",line)

    def test_mixed_statuses_and_missing_usage(self):
        data=rows(event(),event(raw("disabled",False,"mode_off")),
                  event(raw("skipped",False,"well_formed_question")),
                  event(raw(usage={"input_tokens":249,"output_tokens":258,"total_tokens":507})),
                  event(raw("kept",True,"model_kept",{"input_tokens":0,"output_tokens":116})),
                  event(raw("fallback",True,"timeout")),
                  event(raw("fallback",False,"chain_unavailable")))
        u=build_usage(WIN,data,15)
        q=u.query_rewriting
        self.assertEqual((q.observed_requests,q.unknown_requests,q.enabled_requests),(6,1,5))
        self.assertEqual((q.disabled_requests,q.skipped_requests,q.attempted_requests),(1,1,3))
        self.assertEqual((q.rewritten_requests,q.kept_requests,q.fallback_requests,q.fallback_without_attempt),(1,1,2,1))
        self.assertEqual((q.skip_rate_percent,q.attempted_success_rate_percent,q.fallback_rate_percent),(20,66.6667,40))
        self.assertEqual((q.known_input_tokens,q.known_output_tokens,q.known_reported_total_tokens),(249,374,507))
        self.assertEqual((q.attempts_missing_input,q.attempts_missing_output,q.attempts_missing_total),(1,1,2))
        self.assertEqual((q.stage_latency.sample_count,q.attempted_stage_latency.sample_count),(5,3))
        self.assertEqual(u.generation.known_input_tokens,210)
        self.assertEqual(sum(b.query_rewriting.known_reported_total_tokens for b in u.buckets),507)
        self.assertEqual(sum(b.query_rewriting.unknown_requests for b in u.buckets),1)

    def test_empty_has_unknown_rates(self):
        q=build_usage(WIN,[]).query_rewriting
        self.assertEqual(q.observed_requests,0)
        self.assertIsNone(q.skip_rate_percent)
        self.assertIsNone(q.attempted_success_rate_percent)
        self.assertIsNone(q.fallback_rate_percent)
        self.assertIsNone(q.stage_latency.mean_ms)

    def test_cached_generation_does_not_erase_rewrite(self):
        r=metric(raw(usage={"total_tokens":507}))
        r=type(r).model_validate({**r.model_dump(),"generation_attempts":[],
                                  "answer_cache":{"state":"hit","hits":1,"misses":0}})
        e=event()
        e=RequestEvent.model_validate({**e.model_dump(),"rag":r.model_dump(),
                                      "generation_usage":r.generation_usage().model_dump()})
        u=build_usage(WIN,rows(e))
        self.assertEqual(u.generation.attempted_routes,0)
        self.assertEqual(u.query_rewriting.known_reported_total_tokens,507)

    def test_admin_endpoint_and_no_payload(self):
        upstream=Mock()
        upstream._events.return_value=rows(event(raw(usage={"total_tokens":507})))
        def admin(authorization: str|None=Header(default=None)):
            if authorization is None:
                raise HTTPException(401)
            if authorization!="Bearer admin":
                raise HTTPException(403)
            return SimpleNamespace(id=USER)
        app=FastAPI()
        app.include_router(create_monitoring_router(admin,lambda:False,lambda:upstream),prefix="/api/v1")
        path="/api/v1/admin/monitoring/token-usage"
        params={"start":WIN.start.isoformat(),"end":WIN.end.isoformat()}
        with TestClient(app) as client:
            self.assertEqual(client.get(path,params=params).status_code,401)
            self.assertEqual(client.get(path,params=params,headers={"Authorization":"Bearer user"}).status_code,403)
            upstream._events.assert_not_called()
            r=client.get(path,params=params,headers={"Authorization":"Bearer admin"})
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["query_rewriting"]["known_reported_total_tokens"],507)
            self.assertEqual(r.headers["cache-control"],"no-store")
            upstream.get_payload.assert_not_called()
