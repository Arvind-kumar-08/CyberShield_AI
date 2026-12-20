"""Persist real structured logs and exercise actual Loki parser + admin router.
Only the network transport and authentication are replaced by local fixtures.
"""
import io
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from app.api.http_middleware import configure_http
from app.api.monitoring_router import create_monitoring_router
from app.services.observability.loki_client import LokiClient, ns
from app.services.observability.logging_config import ObservabilityLoggingConfig
from app.services.observability.structured_logger import ObservabilityLogger
from app.services.observability.telemetry_schemas import HTTPRequestMetric, RAGMetrics

PATH="/api/v1/admin/monitoring"
SUFFIXES=("/requests","/overview","/latency","/token-usage","/cache","/errors")


class FileTransport:
    """Fixture Loki stream responses from real JSONL files, not a LogQL engine."""
    def __init__(self,path):
        self.path=path
        self.queries=[]
        self.unavailable=False

    def open(self,url,timeout):
        self.queries.append(url)
        if self.unavailable:
            raise OSError("private error")
        parsed=urlsplit(url)
        assert parsed.netloc=="127.0.0.1:3100"
        params=parse_qs(parsed.query)
        q=params["query"][0]
        kind="payload" if 'log_type="payload"' in q else "event"
        fname="payloads.jsonl" if kind=="payload" else "events.jsonl"
        file=self.path/fname
        values=[]
        for line in file.read_text().splitlines() if file.exists() else []:
            event=json.loads(line)
            stamp=ns(datetime.fromisoformat(event["timestamp"]))
            if not int(params["start"][0])<=stamp<int(params["end"][0]):
                continue
            if "f_request=" in q and str(event["http_request_id"]) not in q:
                continue
            values.append([str(stamp),line])
        values.sort(key=lambda r:int(r[0]),reverse=True)
        values=values[:int(params["limit"][0])]
        return io.BytesIO(json.dumps({"status":"success","data":{"resultType":"streams","result":[
            {"stream":{"service":"cybershield-api","environment":"local","log_type":kind},"values":values}
        ]}}).encode())


class IntegrationTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        now=datetime.now(timezone.utc)-timedelta(seconds=10)
        self.user=uuid4()
        self.http_id=uuid4()
        self.rag_id=uuid4()
        rag=RAGMetrics(
            rag_request_id=self.rag_id,status="success",pipeline_ms=1000.0,
            retrieval_ms=200.0,context_ms=1.0,generation_ms=799.0,
            retrieved_chunks=5,context_passages=5,cited_sources=2,retrieval_strategy="dense",
            reranking_attempted=True,reranking_applied=True,reranker_input_tokens=50,
            reranker_output_tokens=5,generation_fallback_used=True,
            generation_attempts=[
                {"provider":"groq","model":"openai/gpt-oss-120b","status":"failed","error_category":"rate_limit"},
                {"provider":"groq","model":"openai/gpt-oss-20b","status":"success",
                 "input_tokens":20,"output_tokens":10,"total_tokens":30,"latency_ms":100.0}
            ],
            embedding_cache={"state":"hit","hits":1,"misses":0},
            retrieval_cache={"state":"miss","hits":0,"misses":1},
            answer_cache={"state":"miss","hits":0,"misses":1},
        )
        with patch.object(ObservabilityLogger, "_timestamp", side_effect=[
            (now+timedelta(seconds=i)).isoformat() for i in (1,2,3)
        ]), ObservabilityLogger(ObservabilityLoggingConfig(enabled=True,payload_enabled=True,
                                                            app_env="local",log_dir=self.path)) as sink:
            self.assertTrue(sink.write_http_metric(HTTPRequestMetric(
                http_request_id=self.http_id,started_at=now,user_id=self.user,http_status=200,
                duration_ms=1010.0,pipeline_state="returned",rag=rag)))
            self.assertTrue(sink.write_rag_payload(http_request_id=self.http_id,rag_request_id=self.rag_id,
                                                   query="Synthetic question",answer="Synthetic answer"))
            self.assertTrue(sink.write_http_metric(HTTPRequestMetric(
                http_request_id=uuid4(),started_at=now,http_status=422,duration_ms=1.0,pipeline_state="not_started")))
        self.params={"start":(now-timedelta(minutes=1)).isoformat(),"end":(now+timedelta(seconds=5)).isoformat()}
        self.transport=FileTransport(self.path)
        loki=LokiClient()
        loki._opener=self.transport
        self.payload_enabled=False
        def auth(authorization:str|None=Header(default=None)):
            if not authorization: raise HTTPException(401)
            if authorization!="Bearer admin": raise HTTPException(403)
            return SimpleNamespace(id=self.user)
        app=FastAPI()
        configure_http(app)
        app.include_router(create_monitoring_router(auth,lambda:self.payload_enabled,lambda:loki),prefix="/api/v1")
        self.client=TestClient(app)
        self.addCleanup(self.client.close)

    def get(self,suffix,token="admin",**params):
        return self.client.get(PATH+suffix,params={**self.params,**params},
                               headers={"Authorization":"Bearer "+token} if token else {})

    def ok(self,suffix,**params):
        r=self.get(suffix,**params)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.headers["cache-control"],"no-store")
        return r.json()

    def test_cross_endpoint_reconciliation(self):
        results={s:self.ok(s) for s in SUFFIXES}
        self.assertEqual(len(results["/requests"]["items"]),2)
        for s in SUFFIXES[1:]:
            self.assertEqual(results[s]["coverage"]["observed_request_count"],2)
        self.assertEqual(results["/overview"]["rag"]["success"],1)
        self.assertEqual(results["/latency"]["pipeline"]["sample_count"],1)
        usage=results["/token-usage"]
        self.assertEqual(usage["generation"]["attempted_routes"],2)
        self.assertEqual(usage["generation"]["known_reported_total_tokens"],30)
        self.assertEqual(usage["generation"]["attempts_missing_total"],1)
        self.assertEqual(usage["fallback"]["fallback_answered"],1)
        self.assertEqual(results["/cache"]["embedding"]["hit_rate_percent"],100)
        self.assertEqual(results["/errors"]["counts"]["requests_with_failures"],1)
        self.assertEqual(results["/errors"]["counts"]["generation_failed_routes"],1)
        self.assertNotIn("Synthetic answer",json.dumps(results))
        self.assertTrue(all('log_type%3D%22payload%22' not in q for q in self.transport.queries))

    def test_detail_and_payload_are_correlated_and_opt_in(self):
        path="/requests/"+str(self.http_id)
        self.assertEqual(self.ok(path)["rag"]["rag_request_id"],str(self.rag_id))
        self.assertEqual(self.get(path+"/payload").status_code,403)
        self.payload_enabled=True
        p=self.ok(path+"/payload")
        self.assertEqual(p["http_request_id"],str(self.http_id))
        self.assertEqual(p["rag_request_id"],str(self.rag_id))
        self.assertEqual(p["answer"],"Synthetic answer")

    def test_all_routes_protected_before_network(self):
        for suffix in (*SUFFIXES,"/requests/"+str(self.http_id),"/requests/"+str(self.http_id)+"/payload"):
            self.assertEqual(self.get(suffix,token=None).status_code,401)
            self.assertEqual(self.get(suffix,token="user").status_code,403)
        self.assertEqual(self.transport.queries,[])

    def test_corrupt_event_does_not_return_partial_statistics(self):
        with (self.path/"events.jsonl").open("a") as file:
            data={"timestamp":self.params["start"],"http_request_id":str(uuid4())}
            file.write(json.dumps(data)+"\n")
        for suffix in SUFFIXES:
            self.assertEqual(self.get(suffix).status_code,503)

    def test_upstream_unavailable_sanitized(self):
        self.transport.unavailable=True
        for suffix in SUFFIXES:
            r=self.get(suffix)
            self.assertEqual(r.status_code,503)
            self.assertNotIn("private error",r.text)
