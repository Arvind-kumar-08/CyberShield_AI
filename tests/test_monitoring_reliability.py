"""Reliability aggregation and protected HTTP contract tests."""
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
from app.services.observability.telemetry_schemas import RAGMetrics, CacheObservation, GenerationAttemptMetric
from app.services.observability.loki_client import QueryWindow, ns, MonitoringUnavailable
from app.services.observability import monitoring_analytics as a
from app.services.observability.monitoring_reliability import build_cache, build_errors, cache_layer

NOW=datetime.now(timezone.utc)
WIN=QueryWindow.resolve(NOW-timedelta(hours=1),NOW,now=NOW)
USER=uuid4()


def event(*,status=200,rag_status="success",state=None,**fields):
    rag=None
    if rag_status is not None:
        defaults=dict(rag_request_id=uuid4(),status=rag_status,pipeline_ms=1000.0,
                      retrieval_ms=200.0,context_ms=1.0,generation_ms=799.0,
                      retrieved_chunks=5,context_passages=5,cited_sources=1,
                      retrieval_strategy="dense",reranking_attempted=False,reranking_applied=False,
                      generation_fallback_used=False,generation_attempts=(),
                      embedding_cache={"state":"disabled"},retrieval_cache={"state":"disabled"},
                      answer_cache={"state":"disabled"})
        defaults.update(fields)
        rag=RAGMetrics(**defaults)
    return RequestEvent(timestamp=NOW,event="rag_http_completed",http_request_id=uuid4(),
                        started_at=NOW,user_id=USER,http_status=status,duration_ms=1010.0,
                        pipeline_state=state or ("returned" if rag else "not_started"),
                        rag=rag,generation_usage=rag.generation_usage() if rag else None)


def rows(*events):
    return [(ns(WIN.end)-1000*(i+1),e) for i,e in enumerate(events)]


def attempt(status,category=None):
    return GenerationAttemptMetric(provider="groq",model="openai/gpt-oss-120b",status=status,error_category=category)


class CacheTests(TestCase):
    def test_empty(self):
        c=build_cache(WIN,[])
        self.assertEqual(c.returned_requests,0)
        self.assertIsNone(c.answer.hit_rate_percent)
        self.assertIsNone(c.embedding.lookup_latency.mean_ms)
        self.assertEqual(sum(c.retrieval.state_counts.values()),0)

    def test_states_and_operation_rate(self):
        caches=[CacheObservation(state="disabled"),CacheObservation(state="unknown"),
                CacheObservation(state="not_used",hits=0,misses=0),
                CacheObservation(state="hit",hits=2,misses=0),
                CacheObservation(state="miss",hits=0,misses=1),
                CacheObservation(state="mixed",hits=2,misses=3)]
        c=cache_layer(caches)
        self.assertEqual(c.state_counts,{s:1 for s in c.state_counts})
        self.assertEqual((c.hits,c.misses,c.hit_rate_percent),(4,4,50))
        self.assertEqual(c.observed_requests_missing_read_errors,4)

    def test_error_counters_missing_not_zero(self):
        c=cache_layer([CacheObservation(state="miss",hits=0,misses=1,read_errors=1,
                                         write_errors=0,invalid_entries=2),
                       CacheObservation(state="hit",hits=1,misses=0)])
        self.assertEqual((c.known_read_errors,c.known_write_errors,c.known_invalid_entries),(1,0,2))
        self.assertEqual(c.observed_requests_missing_write_errors,1)

    def test_latency_only_reported(self):
        c=cache_layer([CacheObservation(state="hit",hits=1,misses=0,lookup_ms=0.0),
                       CacheObservation(state="miss",hits=0,misses=1,lookup_ms=10.0),
                       CacheObservation(state="miss",hits=0,misses=1)])
        self.assertEqual(c.lookup_latency.sample_count,2)
        self.assertEqual(c.lookup_latency.mean_ms,5)
        self.assertEqual(c.lookup_latency.p95_ms,10)

    def test_layers_independent_and_no_returned(self):
        c=build_cache(WIN,rows(event(embedding_cache={"state":"not_used","hits":0,"misses":0},
                                      retrieval_cache={"state":"hit","hits":1,"misses":0},
                                      answer_cache={"state":"hit","hits":1,"misses":0}),
                               event(rag_status=None,status=503,state="failed_without_result")))
        self.assertEqual(c.requests_without_returned_metrics,1)
        self.assertEqual(c.embedding.state_counts["not_used"],1)
        self.assertIsNone(c.embedding.hit_rate_percent)
        self.assertEqual(c.retrieval.hit_rate_percent,100)
        self.assertEqual(c.answer.hits,1)

    def test_bucket_reconciliation(self):
        data=[(ns(WIN.start),event(answer_cache={"state":"miss","hits":0,"misses":1})),
              (ns(WIN.start+timedelta(minutes=15)),event(answer_cache={"state":"hit","hits":1,"misses":0}))]
        c=build_cache(WIN,data,15)
        self.assertEqual([b.returned_requests for b in c.buckets],[1,1,0,0])
        self.assertEqual(sum(b.answer_hits for b in c.buckets),c.answer.hits)
        self.assertEqual(sum(b.answer_misses for b in c.buckets),c.answer.misses)

    def test_outside_window(self):
        with self.assertRaises(MonitoringUnavailable):
            build_cache(WIN,[(ns(WIN.end),event())])


class ErrorTests(TestCase):
    def test_empty(self):
        e=build_errors(WIN,[])
        self.assertIsNone(e.counts.http_error_rate_percent)
        self.assertEqual(e.recent_incidents,[])
        self.assertEqual(e.generation_failure_categories,{})

    def test_http_counts_and_dedup_request_failure(self):
        e=build_errors(WIN,rows(event(status=503,rag_status="failed",error_category="timeout"),
                                event(status=401,rag_status=None),
                                event(status=200,rag_status="abstained"),
                                event(status=None,rag_status=None,state="unknown"),
                                event(status=200,rag_status="failed")))
        c=e.counts
        self.assertEqual((c.http_4xx,c.http_5xx,c.rag_failed),(1,1,2))
        self.assertEqual(c.requests_with_failures,3)
        self.assertEqual(c.unknown_http_status_requests,1)
        self.assertEqual(c.http_error_rate_percent,50)
        self.assertEqual(e.rag_failure_categories,{"timeout":1,"unknown":1})

    def test_recovered_attempt_not_request_failure(self):
        e=build_errors(WIN,rows(event(generation_attempts=(attempt("failed","rate_limit"),
                                                               attempt("skipped","blocked"),attempt("success")))))
        self.assertEqual(e.counts.requests_with_failures,0)
        self.assertEqual(e.counts.generation_failed_routes,1)
        self.assertEqual(e.counts.generation_skipped_routes,1)
        self.assertEqual(e.generation_failure_categories,{"rate_limit":1})
        self.assertEqual(e.generation_skipped_categories,{"blocked":1})
        self.assertEqual(len(e.recent_incidents),1)

    def test_unknown_failed_attempt_category(self):
        e=build_errors(WIN,rows(event(generation_attempts=(attempt("failed"),))))
        self.assertEqual(e.generation_failure_categories,{"unknown":1})

    def test_reranking_fallback_separate(self):
        e=build_errors(WIN,rows(event(reranking_attempted=True,reranking_fallback="timeout")))
        self.assertEqual(e.reranking_fallback_categories,{"timeout":1})
        self.assertEqual(e.counts.reranking_fallback_requests,1)
        self.assertEqual(e.counts.requests_with_failures,0)

    def test_failed_without_result_no_fabricated_reason(self):
        e=build_errors(WIN,rows(event(status=503,rag_status=None,state="failed_without_result")))
        self.assertEqual(e.counts.failed_without_result,1)
        self.assertEqual(e.rag_failure_categories,{})
        self.assertIsNone(e.recent_incidents[0].rag_error_category)

    def test_recent_incidents_limit_and_order(self):
        data=rows(*[event(status=500,rag_status=None) for _ in range(25)])
        e=build_errors(WIN,list(reversed(data)))
        self.assertEqual(len(e.recent_incidents),20)
        self.assertEqual(e.recent_incidents[0].http_request_id,data[0][1].http_request_id)
        self.assertEqual(e.counts.requests_with_failures,25)

    def test_trend_reconciles(self):
        e=build_errors(WIN,rows(event(status=429,rag_status=None),
                                event(status=503,rag_status="failed")))
        self.assertEqual(sum(x.requests_with_failures for x in e.buckets),2)
        self.assertEqual(sum(x.http_4xx for x in e.buckets),1)
        self.assertEqual(sum(x.http_5xx for x in e.buckets),1)


class ReliabilityHTTPTests(TestCase):
    def setUp(self):
        self.upstream=Mock()
        self.upstream._events.return_value=rows(event())
        def auth(authorization:str|None=Header(default=None)):
            if authorization is None:
                raise HTTPException(401)
            if authorization!="Bearer admin":
                raise HTTPException(403)
            return SimpleNamespace(id=USER)
        app=FastAPI()
        configure_http(app)
        app.include_router(create_monitoring_router(auth,lambda:False,lambda:self.upstream),prefix="/api/v1")
        self.client=TestClient(app)
        self.addCleanup(self.client.close)
        self.base="/api/v1/admin/monitoring/"
        self.admin={"Authorization":"Bearer admin"}

    def test_both_protected(self):
        for path in ("cache","errors"):
            self.assertEqual(self.client.get(self.base+path).status_code,401)
            self.assertEqual(self.client.get(self.base+path,headers={"Authorization":"Bearer user"}).status_code,403)
        self.upstream._events.assert_not_called()

    def test_success_no_payload(self):
        for path in ("cache","errors"):
            r=self.client.get(self.base+path,headers=self.admin,params={"bucket_minutes":15})
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.headers["cache-control"],"no-store")
            self.assertEqual(len(r.json()["buckets"]),4)
            self.assertNotIn("user_id",r.text)
        self.upstream.get_payload.assert_not_called()

    def test_invalid_bucket_before_scan(self):
        for path in ("cache","errors"):
            self.assertEqual(self.client.get(self.base+path,headers=self.admin,params={"bucket_minutes":17}).status_code,422)
        self.upstream._events.assert_not_called()

    def test_dense_range_no_partial_response(self):
        with patch.object(a,"SCAN_LIMIT",1),patch.object(a,"PAGE_SIZE",1):
            data=rows(event(),event())
            self.upstream._events.side_effect=lambda window,limit,before_ns:[x for x in data if x[0]<before_ns][:limit]
            for path in ("cache","errors"):
                r=self.client.get(self.base+path,headers=self.admin)
                self.assertEqual(r.status_code,422)
                self.assertEqual(r.json()["error_code"],"analytics_range_too_dense")
                self.assertNotIn("coverage",r.json())

    def test_upstream_failure_sanitized(self):
        self.upstream._events.side_effect=MonitoringUnavailable("PRIVATE")
        for path in ("cache","errors"):
            r=self.client.get(self.base+path,headers=self.admin)
            self.assertEqual(r.status_code,503)
            self.assertNotIn("PRIVATE",r.text)
