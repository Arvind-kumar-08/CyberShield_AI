"""No live DB or Loki needed. Actual schemas and HTTP middleware, fake upstream and auth."""
import json
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, MagicMock
from urllib.error import URLError
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.api.http_middleware import configure_http
from app.api.monitoring_router import create_monitoring_router
from app.schemas.monitoring import RequestEvent, RequestPayload
from app.services.observability.loki_client import (
    LokiClient, InvalidWindow, MonitoringNotFound, MonitoringUnavailable,
    QueryWindow, LogRow, ns, _query, MAX_REPLY_BYTES,
)

NOW = datetime.now(timezone.utc)
WINDOW = QueryWindow.resolve(NOW-timedelta(hours=1), NOW, now=NOW)
USER = uuid4()


def event(*, success=False, request_id=None, status=401):
    base = dict(schema_version=1, event="rag_http_completed", timestamp=NOW,
                http_request_id=request_id or uuid4(), started_at=NOW-timedelta(seconds=1),
                route="/api/v1/rag/ask", user_id=USER if success else None,
                http_status=200 if success else status, duration_ms=1000.0,
                pipeline_state="returned" if success else "not_started", rag=None)
    if success:
        cache = {"state": "disabled"}
        base["rag"] = dict(
            rag_request_id=uuid4(), status="success", pipeline_ms=980.0, retrieval_ms=400.0,
            context_ms=1.0, generation_ms=579.0, retrieved_chunks=5, context_passages=5,
            cited_sources=2, retrieval_strategy="dense", reranking_attempted=False,
            reranking_applied=False, answer_provider="groq", answer_model="openai/gpt-oss-120b",
            generation_fallback_used=False, generation_attempts=[dict(
                provider="groq", model="openai/gpt-oss-120b", status="success",
                input_tokens=20, output_tokens=5, total_tokens=25)],
            embedding_cache=cache, retrieval_cache=cache, answer_cache=cache,
        )
        from app.services.observability.telemetry_schemas import RAGMetrics
        base["generation_usage"] = RAGMetrics.model_validate(base["rag"]).generation_usage()
    return RequestEvent.model_validate(base)


def payload(e, **kwargs):
    data = dict(schema_version=1,event="rag_payload", timestamp=NOW, http_request_id=e.http_request_id,
                rag_request_id=e.rag.rag_request_id, query="PRIVATE QUESTION", answer="PRIVATE ANSWER",
                query_redacted=False, answer_redacted=False, query_truncated=False, answer_truncated=False)
    data.update(kwargs)
    return RequestPayload.model_validate(data)


def row(e, offset=1):
    return LogRow(ns(NOW)-offset, e.model_dump_json(exclude_none=True))


class WindowTests(TestCase):
    def test_default(self):
        self.assertEqual(QueryWindow.resolve(now=NOW).end - QueryWindow.resolve(now=NOW).start, timedelta(hours=1))
    def test_bad_windows(self):
        for start,end in ((NOW.replace(tzinfo=None),NOW),(NOW,NOW),(NOW-timedelta(days=8),NOW),
                          (NOW, NOW+timedelta(seconds=1)),(NOW-timedelta(days=30),NOW-timedelta(days=29))):
            with self.subTest(start=start,end=end), self.assertRaises(InvalidWindow):
                QueryWindow.resolve(start,end,now=NOW)
    def test_query_fixed_fields(self):
        q = _query("event", user_id=USER, http_status=200, rag_status="success")
        self.assertIn('f_user="' + str(USER) + '"', q)
        self.assertIn('f_status="200"', q)
        self.assertIn('f_rag="rag.status"', q)
    def test_injection_rejected(self):
        for args in (dict(kind="event",user_id='"} |~ ".*'),dict(kind="payload"),
                     dict(kind="event",rag_status='.*'),dict(kind="smoke")):
            with self.assertRaises(ValueError):
                _query(**args)


class LokiTests(TestCase):
    def setUp(self):
        self.c=LokiClient()
        self.c._fetch=Mock()
    def test_list_metadata(self):
        self.c._fetch.return_value=[row(event(success=True))]
        page=self.c.list_requests(WINDOW)
        self.assertEqual(page.items[0].generation_usage.known_output_tokens,5)
        self.assertNotIn("query",page.items[0].model_dump())
        self.assertFalse(page.has_more)
    def test_pagination(self):
        self.c._fetch.return_value=[row(event(),1),row(event(),2),row(event(),3)]
        page=self.c.list_requests(WINDOW,limit=2)
        self.assertEqual(len(page.items),2)
        self.assertEqual(page.next_before_ns,str(ns(NOW)-2))
        self.assertTrue(page.has_more)
    def test_boundary_tie_not_silently_lost(self):
        self.c._fetch.return_value=[row(event(),1),row(event(),2),row(event(),2)]
        page=self.c.list_requests(WINDOW,limit=2)
        self.assertEqual(len(page.items),1)
        self.assertEqual(page.next_before_ns,str(ns(NOW)-1))
    def test_tie_blocks_if_page_has_no_safe_boundary(self):
        self.c._fetch.return_value=[row(event(),2),row(event(),2),row(event(),2)]
        page=self.c.list_requests(WINDOW,limit=2)
        self.assertTrue(page.pagination_blocked)
        self.assertIsNone(page.next_before_ns)
    def test_bad_cursor(self):
        with self.assertRaises(InvalidWindow):
            self.c.list_requests(WINDOW,before_ns=ns(WINDOW.start))
        self.c._fetch.assert_not_called()
    def test_missing_event(self):
        self.c._fetch.return_value=[]
        with self.assertRaises(MonitoringNotFound):
            self.c.get_request(WINDOW,uuid4())
    def test_duplicate_event_fails_closed(self):
        e=event()
        self.c._fetch.return_value=[row(e),row(e)]
        with self.assertRaises(MonitoringUnavailable):
            self.c.get_request(WINDOW,e.http_request_id)
    def test_filter_mismatch_fails_closed(self):
        self.c._fetch.return_value=[row(event())]
        with self.assertRaises(MonitoringUnavailable):
            self.c.list_requests(WINDOW,http_status=200)
    def test_unexpected_content_not_exposed(self):
        data=event().model_dump(mode="json")
        data["query"]="SECRET"
        self.c._fetch.return_value=[LogRow(ns(NOW)-1,json.dumps(data))]
        with self.assertRaises(MonitoringUnavailable) as caught:
            self.c.list_requests(WINDOW)
        self.assertNotIn("SECRET",str(caught.exception))
    def test_payload_correlation(self):
        e=event(success=True)
        self.c._fetch.side_effect=[[row(e)],[row(payload(e))]]
        out=self.c.get_payload(WINDOW,e.http_request_id)
        self.assertEqual(out.query,"PRIVATE QUESTION")
    def test_wrong_payload_correlation(self):
        e=event(success=True)
        self.c._fetch.side_effect=[[row(e)],[row(payload(e,rag_request_id=uuid4()))]]
        with self.assertRaises(MonitoringUnavailable):
            self.c.get_payload(WINDOW,e.http_request_id)
    def test_no_payload_for_rejected_request(self):
        e=event()
        self.c._fetch.return_value=[row(e)]
        with self.assertRaises(MonitoringNotFound):
            self.c.get_payload(WINDOW,e.http_request_id)
        self.assertEqual(self.c._fetch.call_count,1)
    def test_payload_missing(self):
        e=event(success=True)
        self.c._fetch.side_effect=[[row(e)],[]]
        with self.assertRaises(MonitoringNotFound):
            self.c.get_payload(WINDOW,e.http_request_id)


class WireTests(TestCase):
    def setUp(self):
        self.c=LokiClient()
        self.c._opener=MagicMock()
    def mock_response(self, data):
        response=self.c._opener.open.return_value.__enter__.return_value
        response.read.return_value=json.dumps(data).encode()
    def body(self, stream=None, values=None):
        return {"status":"success","data":{"resultType":"streams","result":[
            {"stream":stream or {"service":"cybershield-api","environment":"local","log_type":"event"},
             "values":values if values is not None else [[str(ns(NOW)-1),event().model_dump_json()]]}]}}
    def fetch(self):
        return self.c._fetch(query=_query("event"),kind="event",start_ns=ns(WINDOW.start),
                             end_ns=ns(WINDOW.end),limit=2)
    def test_wire_query(self):
        self.mock_response(self.body())
        self.assertEqual(len(self.fetch()),1)
        self.assertTrue(self.c._opener.open.call_args.args[0].startswith("http://127.0.0.1:3100/"))
    def test_wrong_stream(self):
        self.mock_response(self.body(stream={"service":"wrong"}))
        with self.assertRaises(MonitoringUnavailable):
            self.fetch()
    def test_out_of_range_timestamp(self):
        self.mock_response(self.body(values=[[str(ns(NOW)), "{}"]]))
        with self.assertRaises(MonitoringUnavailable):
            self.fetch()
    def test_response_size_bound(self):
        self.c._opener.open.return_value.__enter__.return_value.read.return_value=b" "* (MAX_REPLY_BYTES+1)
        with self.assertRaises(MonitoringUnavailable):
            self.fetch()
    def test_transport_error_sanitized(self):
        self.c._opener.open.side_effect=URLError("SECRET")
        with self.assertRaises(MonitoringUnavailable) as caught:
            self.fetch()
        self.assertNotIn("SECRET",str(caught.exception))


class APITests(TestCase):
    def setUp(self):
        self.service=LokiClient()
        self.service._fetch=Mock()
        self.enabled=False
        self.e=event(success=True)
        self.base="/api/v1/admin/monitoring/requests"
        self.admin={"Authorization":"Bearer admin"}
        def fake_admin(authorization: str | None = Header(default=None)):
            if authorization is None:
                raise HTTPException(401,headers={"WWW-Authenticate":"Bearer"})
            if authorization != "Bearer admin":
                raise HTTPException(403)
            return SimpleNamespace(id=USER)
        app=FastAPI()
        configure_http(app)
        app.include_router(create_monitoring_router(fake_admin,lambda:self.enabled,lambda:self.service),prefix="/api/v1")
        self.client=TestClient(app)
        self.addCleanup(self.client.close)
    def test_denied_before_query(self):
        for path in (self.base,self.base+"/"+str(self.e.http_request_id),self.base+"/"+str(self.e.http_request_id)+"/payload"):
            self.assertEqual(self.client.get(path).status_code,401)
            self.assertEqual(self.client.get(path,headers={"Authorization":"Bearer user"}).status_code,403)
        self.service._fetch.assert_not_called()
    def test_list(self):
        self.service._fetch.return_value=[row(self.e)]
        r=self.client.get(self.base,headers=self.admin)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.assertEqual(r.json()["items"][0]["http_request_id"],str(self.e.http_request_id))
    def test_detail(self):
        self.service._fetch.return_value=[row(self.e)]
        r=self.client.get(self.base+"/"+str(self.e.http_request_id),headers=self.admin)
        self.assertEqual(r.status_code,200,r.text)
        self.assertNotIn("PRIVATE",r.text)
    def test_payload_disabled(self):
        r=self.client.get(self.base+"/"+str(self.e.http_request_id)+"/payload",headers=self.admin)
        self.assertEqual(r.status_code,403)
        self.service._fetch.assert_not_called()
    def test_payload_enabled(self):
        self.enabled=True
        self.service._fetch.side_effect=[[row(self.e)],[row(payload(self.e))]]
        with self.assertLogs("app.api.monitoring_router",level="INFO") as logs:
            r=self.client.get(self.base+"/"+str(self.e.http_request_id)+"/payload",headers=self.admin)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()["answer"],"PRIVATE ANSWER")
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.assertNotIn("PRIVATE"," ".join(logs.output))
    def test_invalid_filters(self):
        for params in ({"limit":101},{"before_ns":"2"},{"rag_status":"invalid"},{"user_id":"invalid"},
                       {"start":"2026-12-20T00:00:00"}):
            r=self.client.get(self.base,params=params,headers=self.admin)
            self.assertEqual(r.status_code,422)
        self.service._fetch.assert_not_called()
    def test_unavailable(self):
        self.service._fetch.side_effect=MonitoringUnavailable("SECRET")
        r=self.client.get(self.base,headers=self.admin)
        self.assertEqual(r.status_code,503)
        self.assertNotIn("SECRET",r.text)
    def test_missing_record(self):
        self.service._fetch.return_value=[]
        r=self.client.get(self.base+"/"+str(self.e.http_request_id),headers=self.admin)
        self.assertEqual(r.status_code,404)

class ProducerCompatibilityTests(TestCase):
    def test_existing_writer_event_and_payload_round_trip(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.services.observability.logging_config import ObservabilityLoggingConfig
        from app.services.observability.structured_logger import ObservabilityLogger
        from app.services.observability.telemetry_schemas import HTTPRequestMetric
        e=event(success=True)
        metric=HTTPRequestMetric.model_validate(e.model_dump(exclude={"timestamp","event","generation_usage"}))
        with TemporaryDirectory() as d:
            sink=ObservabilityLogger(ObservabilityLoggingConfig(enabled=True,payload_enabled=True,app_env="local",log_dir=Path(d)))
            try:
                self.assertTrue(sink.write_http_metric(metric))
                self.assertTrue(sink.write_rag_payload(http_request_id=e.http_request_id,rag_request_id=e.rag.rag_request_id,
                                                      query="Test question",answer="Test answer"))
            finally:
                sink.close()
            parsed_event=RequestEvent.model_validate_json((Path(d)/"events.jsonl").read_text())
            parsed_payload=RequestPayload.model_validate_json((Path(d)/"payloads.jsonl").read_text())
            self.assertEqual(parsed_event.http_request_id,parsed_payload.http_request_id)
            self.assertEqual(parsed_event.rag.rag_request_id,parsed_payload.rag_request_id)
            self.assertEqual(parsed_event.generation_usage.known_reported_total_tokens,25)
