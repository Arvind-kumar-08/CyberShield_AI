"""Usage analytics unit/API tests; mock Loki and admin authentication."""
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.api.http_middleware import configure_http
from app.api.monitoring_router import create_monitoring_router
from app.schemas.monitoring import RequestEvent
from app.services.observability.telemetry_schemas import RAGMetrics, GenerationAttemptMetric
from app.services.observability.loki_client import QueryWindow, ns, MonitoringUnavailable
from app.services.observability import monitoring_analytics as a
from app.services.observability.monitoring_usage import build_usage, route_usage

NOW = datetime.now(timezone.utc)
WIN = QueryWindow.resolve(NOW-timedelta(hours=1),NOW,now=NOW)
USER = uuid4()
PRIMARY = "openai/gpt-oss-120b"
SECONDARY = "openai/gpt-oss-20b"


def attempt(provider="groq",model=PRIMARY,status="success",**fields):
    return GenerationAttemptMetric(provider=provider,model=model,status=status,**fields)


def event(*attempts, rag_status="success", cache_hit=False, **fields):
    rag = None
    if rag_status is not None:
        defaults = dict(
            rag_request_id=uuid4(),status=rag_status,pipeline_ms=1000.0,retrieval_ms=200.0,
            context_ms=1.0,generation_ms=799.0,retrieved_chunks=5,context_passages=5,
            cited_sources=1,retrieval_strategy="dense",reranking_attempted=False,
            reranking_applied=False,generation_fallback_used=False,
            generation_attempts=attempts,embedding_cache={"state":"disabled"},
            retrieval_cache={"state":"disabled"},answer_cache=(
                {"state":"hit","hits":1,"misses":0} if cache_hit else {"state":"disabled"}
            ),
        )
        defaults.update(fields)
        rag = RAGMetrics(**defaults)
    return RequestEvent(
        timestamp=NOW,event="rag_http_completed",http_request_id=uuid4(),started_at=NOW,
        user_id=USER,http_status=200 if rag else 401,duration_ms=1010.0,
        pipeline_state="returned" if rag else "not_started",
        rag=rag,generation_usage=rag.generation_usage() if rag else None,
    )


def rows(*events):
    return [(ns(WIN.end)-1000*(i+1),e) for i,e in enumerate(events)]


class UsageTests(TestCase):
    def test_empty(self):
        u=build_usage(WIN,[])
        self.assertEqual(u.generation.attempted_routes,0)
        self.assertIsNone(u.generation.success_rate_percent)
        self.assertIsNone(u.fallback.reported_fallback_rate_percent)
        self.assertEqual(u.models,[])
        self.assertIsNone(u.generation.attempt_latency.mean_ms)
        self.assertFalse(u.embedding_token_usage_available)

    def test_known_sums_do_not_infer_total(self):
        u=route_usage([attempt(input_tokens=100,output_tokens=40),
                      attempt(status="failed",input_tokens=20,total_tokens=25)])
        self.assertEqual((u.known_input_tokens,u.known_output_tokens,u.known_reported_total_tokens),(120,40,25))
        self.assertEqual((u.attempts_missing_input,u.attempts_missing_output,u.attempts_missing_total),(0,1,1))

    def test_zero_known_not_missing(self):
        u=route_usage([attempt(input_tokens=0,output_tokens=0,total_tokens=0,latency_ms=0.0)])
        self.assertEqual(u.attempts_missing_total,0)
        self.assertEqual(u.attempt_latency.min_ms,0)
        self.assertEqual(u.known_reported_total_tokens,0)

    def test_skipped_no_tokens_or_latency(self):
        u=route_usage([attempt(status="skipped",latency_ms=0.0)])
        self.assertEqual(u.skipped_routes,1)
        self.assertEqual(u.attempted_routes,0)
        self.assertEqual(u.attempts_missing_total,0)
        self.assertEqual(u.attempt_latency.sample_count,0)
        self.assertIsNone(u.success_rate_percent)

    def test_failures_in_latency_and_usage(self):
        u=route_usage([attempt(status="failed",latency_ms=1500.0,input_tokens=10),
                       attempt(latency_ms=100.0,input_tokens=90)])
        self.assertEqual(u.failed_routes,1)
        self.assertEqual(u.success_rate_percent,50)
        self.assertEqual(u.known_input_tokens,100)
        self.assertEqual(u.attempt_latency.p95_ms,1500)

    def test_provider_and_models_reconcile(self):
        u=build_usage(WIN,rows(event(
            attempt(status="failed",input_tokens=10),
            attempt(model=SECONDARY,status="skipped"),
            attempt(provider="gemini",model="gemini-3.5-flash-lite",input_tokens=20,output_tokens=5),
            generation_fallback_used=True)))
        self.assertEqual(len(u.models),3)
        self.assertEqual(len(u.providers),2)
        self.assertEqual(sum(p.usage.attempted_routes for p in u.providers),2)
        self.assertEqual(sum(m.usage.known_input_tokens for m in u.models),30)
        self.assertEqual(sum(m.usage.skipped_routes for m in u.models),1)
        self.assertEqual(u.fallback.fallback_answered,1)

    def test_unknown_model_kept_as_null(self):
        u=build_usage(WIN,rows(event(attempt(model=None),attempt())))
        self.assertEqual([m.model for m in u.models],[None,PRIMARY])

    def test_cached_answer_attribution_not_actual_route(self):
        u=build_usage(WIN,rows(event(cache_hit=True,answer_provider="groq",
                                    answer_model=PRIMARY,generation_fallback_used=True)))
        self.assertEqual(u.answer_cache_hit_requests,1)
        self.assertEqual(u.models,[])
        self.assertEqual(u.generation.attempted_routes,0)
        self.assertEqual(u.fallback.requests_reporting_fallback,0)
        self.assertEqual(u.fallback.no_attempt_requests_reporting_fallback,1)

    def test_returned_and_missing_distinction(self):
        u=build_usage(WIN,rows(event(rag_status=None),event(),event(attempt())))
        self.assertEqual(u.returned_requests,2)
        self.assertEqual(u.requests_without_returned_metrics,1)
        self.assertEqual(u.requests_with_generation_attempts,1)
        self.assertEqual(u.requests_without_generation_attempts,1)

    def test_fallback_outcomes(self):
        u=build_usage(WIN,rows(
            event(attempt(),generation_fallback_used=True),
            event(attempt(),rag_status="abstained",generation_fallback_used=True),
            event(attempt(status="failed"),rag_status="failed",generation_fallback_used=True),
            event(attempt()),event(attempt(status="skipped"),generation_fallback_used=True),
        ))
        f=u.fallback
        self.assertEqual(f.requests_with_attempts,4)
        self.assertEqual(f.requests_reporting_fallback,3)
        self.assertEqual(f.reported_fallback_rate_percent,75)
        self.assertEqual((f.fallback_answered,f.fallback_abstained,f.fallback_failed),(1,1,1))
        self.assertEqual(f.fallback_answer_rate_percent,33.3333)
        self.assertEqual(f.no_attempt_requests_reporting_fallback,1)

    def test_abstained_can_be_successful_route(self):
        u=build_usage(WIN,rows(event(attempt(),rag_status="abstained")))
        self.assertEqual(u.generation.successful_routes,1)
        self.assertEqual(u.generation.success_rate_percent,100)

    def test_reranker_separate_and_unknown(self):
        u=build_usage(WIN,rows(
            event(attempt(input_tokens=5),reranking_attempted=True,reranking_applied=True,
                  reranker_input_tokens=100,reranker_output_tokens=20),
            event(reranking_attempted=True,reranker_output_tokens=0),
            event(reranker_input_tokens=0,reranker_output_tokens=0),
        ))
        self.assertEqual(u.reranking.attempted_requests,2)
        self.assertEqual(u.reranking.applied_requests,1)
        self.assertEqual(u.reranking.known_input_tokens,100)
        self.assertEqual(u.reranking.attempts_missing_input,1)
        self.assertEqual(u.reranking.attempts_missing_output,0)
        self.assertEqual(u.generation.known_input_tokens,5)

    def test_buckets_reconcile_and_include_empty(self):
        data=[(ns(WIN.start),event(attempt(input_tokens=5))),
              (ns(WIN.start+timedelta(minutes=15)),event(attempt(input_tokens=7,total_tokens=9))),
              (ns(WIN.end)-1,event(rag_status=None))]
        u=build_usage(WIN,data,15)
        self.assertEqual([b.returned_requests for b in u.buckets],[1,1,0,0])
        self.assertEqual([b.generation_known_input_tokens for b in u.buckets],[5,7,0,0])
        self.assertEqual(sum(b.generation_attempts_missing_total for b in u.buckets),1)
        self.assertEqual(sum(b.generation_known_reported_total_tokens for b in u.buckets),9)

    def test_exclusive_boundary(self):
        with self.assertRaises(MonitoringUnavailable):
            build_usage(WIN,[(ns(WIN.end),event())])


class UsageHTTPTests(TestCase):
    def setUp(self):
        self.upstream=Mock()
        self.upstream._events.return_value=rows(event(attempt(input_tokens=30)))
        self.path="/api/v1/admin/monitoring/token-usage"
        self.admin={"Authorization":"Bearer admin"}
        def fake_admin(authorization: str|None=Header(default=None)):
            if authorization is None:
                raise HTTPException(401)
            if authorization != "Bearer admin":
                raise HTTPException(403)
            return SimpleNamespace(id=USER)
        app=FastAPI()
        configure_http(app)
        app.include_router(create_monitoring_router(fake_admin,lambda:False,lambda:self.upstream),prefix="/api/v1")
        self.client=TestClient(app)
        self.addCleanup(self.client.close)

    def test_auth_before_storage(self):
        self.assertEqual(self.client.get(self.path).status_code,401)
        self.assertEqual(self.client.get(self.path,headers={"Authorization":"Bearer user"}).status_code,403)
        self.upstream._events.assert_not_called()

    def test_success_and_no_payload(self):
        r=self.client.get(self.path,headers=self.admin,params={"bucket_minutes":15})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()["generation"]["known_input_tokens"],30)
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.assertEqual(len(r.json()["buckets"]),4)
        self.upstream.get_payload.assert_not_called()
        self.assertNotIn("user_id",r.text)

    def test_invalid_bucket(self):
        self.assertEqual(self.client.get(self.path,headers=self.admin,params={"bucket_minutes":17}).status_code,422)
        self.upstream._events.assert_not_called()

    def test_dense_rejected(self):
        with patch.object(a,"SCAN_LIMIT",1),patch.object(a,"PAGE_SIZE",1):
            data=rows(event(),event())
            self.upstream._events.side_effect=lambda window,limit,before_ns: [x for x in data if x[0]<before_ns][:limit]
            r=self.client.get(self.path,headers=self.admin)
        self.assertEqual(r.status_code,422)
        self.assertEqual(r.json()["error_code"],"analytics_range_too_dense")
        self.assertNotIn("generation",r.json())

    def test_upstream_error(self):
        self.upstream._events.side_effect=MonitoringUnavailable("PRIVATE")
        r=self.client.get(self.path,headers=self.admin)
        self.assertEqual(r.status_code,503)
        self.assertNotIn("PRIVATE",r.text)
