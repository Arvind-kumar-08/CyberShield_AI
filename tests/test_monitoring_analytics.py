"""Bounded scans, statistics and admin HTTP contracts; no live Loki/DB calls."""
from datetime import datetime, timezone, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4
from types import SimpleNamespace

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from app.api.http_middleware import configure_http
from app.api.monitoring_router import create_monitoring_router
from app.schemas.monitoring import RequestEvent
from app.services.observability.telemetry_schemas import RAGMetrics
from app.services.observability.loki_client import QueryWindow, ns, MonitoringUnavailable, InvalidWindow
from app.services.observability import monitoring_analytics as a

NOW = datetime.now(timezone.utc)
WIN = QueryWindow.resolve(NOW-timedelta(hours=1),NOW,now=NOW)
USER = uuid4()


def event(status=200, rag_status="success", duration=1000.0, pipeline_ms=900.0, *, user=USER, state=None):
    rag = None
    if rag_status is not None:
        cache={"state":"disabled"}
        rag=RAGMetrics(
            rag_request_id=uuid4(), status=rag_status, pipeline_ms=pipeline_ms,
            retrieval_ms=300.0, context_ms=1.0, generation_ms=599.0,
            retrieved_chunks=5, context_passages=5, cited_sources=2,
            retrieval_strategy="dense",reranking_attempted=False,reranking_applied=False,
            generation_fallback_used=False,generation_attempts=(),
            embedding_cache=cache,retrieval_cache=cache,answer_cache=cache,
        )
    return RequestEvent(
        timestamp=NOW, event="rag_http_completed", http_request_id=uuid4(), started_at=NOW,
        user_id=user,http_status=status,duration_ms=duration,
        pipeline_state=state or ("returned" if rag else "not_started"),
        rag=rag,generation_usage=rag.generation_usage() if rag else None,
    )


def rows(*events):
    return [(ns(WIN.end)-1000*(i+1), e) for i,e in enumerate(events)]


class StatisticsTests(TestCase):
    def test_empty_latency_is_unknown_not_zero(self):
        s=a.latency_stats([None,None])
        self.assertEqual(s.sample_count,0)
        self.assertIsNone(s.mean_ms)
        self.assertIsNone(s.p99_ms)

    def test_nearest_rank_and_zero(self):
        s=a.latency_stats([0,10,20,30,40,None])
        self.assertEqual(s.sample_count,5)
        self.assertEqual(s.mean_ms,20)
        self.assertEqual(s.p50_ms,20)
        self.assertEqual(s.p95_ms,40)
        self.assertEqual(s.p99_ms,40)
        self.assertEqual(s.min_ms,0)

    def test_one_sample(self):
        s=a.latency_stats([3.14159])
        self.assertEqual(s.mean_ms,3.142)
        self.assertEqual(s.p99_ms,3.142)

    def test_http_rag_counts_and_denominators(self):
        data=rows(event(),event(rag_status="abstained"),
                  event(status=503,rag_status="failed"),event(status=401,rag_status=None,user=None),
                  event(status=None,rag_status=None,user=None,state="unknown"))
        o=a.build_overview(WIN,data)
        self.assertEqual(o.http.total,5)
        self.assertEqual(o.http.status_known,4)
        self.assertEqual(o.http.unknown_status,1)
        self.assertEqual(o.http.success_rate_percent,50)
        self.assertEqual(o.http.server_error_5xx,1)
        self.assertEqual(o.http.client_error_4xx,1)
        self.assertEqual(o.rag.returned,3)
        self.assertEqual(o.rag.abstained,1)
        self.assertEqual(o.rag.returned_success_rate_percent,33.3333)
        self.assertEqual(o.rag.not_started,1)
        self.assertEqual(o.rag.unknown,1)
        self.assertEqual(o.distinct_known_users,1)
        self.assertEqual(o.requests_with_unknown_user,2)
        self.assertEqual(o.pipeline_latency.sample_count,3)

    def test_empty_overview(self):
        o=a.build_overview(WIN,[])
        self.assertEqual(o.http.total,0)
        self.assertIsNone(o.http.success_rate_percent)
        self.assertIsNone(o.rag.returned_success_rate_percent)
        self.assertIsNone(o.http_latency.p99_ms)
        self.assertEqual(o.requests_per_minute,0)

    def test_failed_without_result_separate(self):
        o=a.build_overview(WIN,rows(event(status=503,rag_status=None,state="failed_without_result")))
        self.assertEqual(o.rag.failed_without_result,1)
        self.assertEqual(o.rag.failed,0)

    def test_buckets_include_empty_and_nonempty(self):
        b=a.build_latency(WIN,rows(event()),15)
        self.assertEqual(len(b.buckets),4)
        self.assertEqual(b.buckets[0].http.sample_count,0)
        self.assertIsNone(b.buckets[0].http.mean_ms)
        self.assertEqual(b.buckets[-1].observed_request_count,1)
        self.assertEqual(b.buckets[-1].pipeline.p50_ms,900)
        self.assertIsNone(b.embedding.mean_ms)
        self.assertEqual(b.retrieval.mean_ms,300)

    def test_bucket_boundary_and_partial_last(self):
        w=QueryWindow(WIN.start,WIN.start+timedelta(minutes=16))
        b=a.build_latency(w,[(ns(w.start),event()),(ns(w.start+timedelta(minutes=15)),event())],15)
        self.assertEqual([x.observed_request_count for x in b.buckets],[1,1])
        self.assertEqual(b.buckets[-1].end,w.end)

    def test_bucket_range_limits(self):
        w=QueryWindow(NOW-timedelta(days=7),NOW)
        with self.assertRaises(InvalidWindow):
            a.choose_buckets(w,5)
        self.assertEqual(a.choose_buckets(w,None),360)
        with self.assertRaises(InvalidWindow):
            a.choose_buckets(WIN,7)


class ScanTests(TestCase):
    def setUp(self):
        self.client=Mock()
        self.mock_events=self.client._events

    def scan(self, data, cap=4, page=2):
        def read(window,*,limit,before_ns):
            return [r for r in data if r[0]<before_ns][:limit]
        self.mock_events.side_effect=read
        with patch.object(a,"SCAN_LIMIT",cap),patch.object(a,"PAGE_SIZE",page):
            return a.scan_events(self.client,WIN)

    def test_empty_scan(self):
        self.assertEqual(self.scan([]),[])

    def test_exact_limit_allowed(self):
        data=rows(*[event() for _ in range(4)])
        self.assertEqual(self.scan(data),data)
        self.assertEqual(self.mock_events.call_count,2)

    def test_limit_plus_one_rejected(self):
        with self.assertRaises(a.AnalyticsRangeTooDense):
            self.scan(rows(*[event() for _ in range(5)]))

    def test_boundary_tie_preserved(self):
        data=rows(*[event() for _ in range(4)])
        data[2]=(data[1][0],data[2][1])
        self.assertEqual(self.scan(data),data)

    def test_whole_page_tied_reports_dense(self):
        data=[(ns(WIN.end)-1000,event()) for _ in range(4)]
        with self.assertRaises(a.AnalyticsRangeTooDense):
            self.scan(data)

    def test_duplicate_across_pages_fails(self):
        e=event()
        with self.assertRaises(MonitoringUnavailable):
            self.scan(rows(e,event(),e))

    def test_upstream_error(self):
        self.mock_events.side_effect=MonitoringUnavailable("PRIVATE")
        with self.assertRaises(MonitoringUnavailable):
            a.scan_events(self.client,WIN)

    def test_page_budget(self):
        with patch.object(a,"MAX_PAGES",1):
            with self.assertRaises(a.AnalyticsRangeTooDense):
                self.scan(rows(*[event() for _ in range(4)]))

    def test_wrong_order_fails(self):
        self.mock_events.return_value=list(reversed(rows(event(),event())))
        with self.assertRaises(MonitoringUnavailable):
            a.scan_events(self.client,WIN)

    def test_not_event_stream_query(self):
        # The existing _events method is the only query interface used.
        self.scan(rows(event()))
        self.client._fetch.assert_not_called()
        self.client.get_payload.assert_not_called()


class AnalyticsHTTPTests(TestCase):
    def setUp(self):
        self.upstream=Mock()
        self.upstream._events.return_value=rows(event())
        self.base="/api/v1/admin/monitoring"
        self.admin={"Authorization":"Bearer admin"}
        def fake_admin(authorization: str|None=Header(default=None)):
            if authorization is None:
                raise HTTPException(401,headers={"WWW-Authenticate":"Bearer"})
            if authorization != "Bearer admin":
                raise HTTPException(403)
            return SimpleNamespace(id=USER)
        app=FastAPI()
        configure_http(app)
        app.include_router(create_monitoring_router(fake_admin,lambda:False,lambda:self.upstream),prefix="/api/v1")
        self.client=TestClient(app)
        self.addCleanup(self.client.close)

    def test_authorization_before_query(self):
        for path in ("/overview","/latency"):
            self.assertEqual(self.client.get(self.base+path).status_code,401)
            self.assertEqual(self.client.get(self.base+path,headers={"Authorization":"Bearer user"}).status_code,403)
        self.upstream._events.assert_not_called()

    def test_overview(self):
        r=self.client.get(self.base+"/overview",headers=self.admin)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()["http"]["total"],1)
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.assertTrue(r.json()["coverage"]["telemetry_best_effort"])

    def test_latency_bucket_query(self):
        r=self.client.get(self.base+"/latency",headers=self.admin,params={"bucket_minutes":15})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()["bucket_minutes"],15)
        self.assertEqual(r.json()["pipeline"]["sample_count"],1)

    def test_invalid_bucket_before_scan(self):
        r=self.client.get(self.base+"/latency",headers=self.admin,params={"bucket_minutes":17})
        self.assertEqual(r.status_code,422,r.text)
        self.upstream._events.assert_not_called()

    def test_limit_error_explicit_and_no_partial_metrics(self):
        with patch.object(a,"SCAN_LIMIT",1),patch.object(a,"PAGE_SIZE",1):
            data=rows(event(),event())
            self.upstream._events.side_effect=lambda window,limit,before_ns: [row for row in data if row[0]<before_ns][:limit]
            r=self.client.get(self.base+"/overview",headers=self.admin)
        self.assertEqual(r.status_code,422,r.text)
        self.assertEqual(r.json()["error_code"],"analytics_range_too_dense")
        self.assertEqual(r.json()["request_id"],r.headers["x-request-id"])
        self.assertNotIn("coverage",r.json())

    def test_upstream_failure_no_leak(self):
        self.upstream._events.side_effect=MonitoringUnavailable("SECRET")
        r=self.client.get(self.base+"/overview",headers=self.admin)
        self.assertEqual(r.status_code,503)
        self.assertNotIn("SECRET",r.text)
