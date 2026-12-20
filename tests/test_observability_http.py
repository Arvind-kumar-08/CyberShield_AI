"""Real ASGI middleware, fake authentication/service, no DB/provider calls."""
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app.api.http_middleware import configure_http
from app.schemas.rag import AskRequest, AskResponse, PublicCitation
from app.services.observability.http_instrumentation import (
    ObservationRuntime, RAGObservationMiddleware, observed_lifespan,
    observe_rag_run, observe_public_answer,
)
from app.services.observability.logging_config import ObservabilityLoggingConfig
from app.services.observability.telemetry_schemas import HTTPRequestMetric


class FakeService:
    embedding_cache = retrieval_cache = answer_cache = None

    async def run(self, request):
        if request.query == "timeout":
            raise TimeoutError("private error details")
        return {
            "request_id": str(uuid4()), "status": "success",
            "answer": "Use strong passwords. Contact alice@example.com for help.",
            "diagnostics": {
                "total_latency_ms": 15.0, "retrieval_latency_ms": 5.0,
                "context_latency_ms": 1.0, "generation_latency_ms": 9.0,
                "retrieved_chunk_count": 5, "context_passage_count": 5,
                "cited_source_count": 1, "retrieval_strategy": "dense",
                "retrieval_diagnostics": {
                    "embedding_latency_ms": 3.0, "retrieval_latency_ms": 2.0,
                    "reranking_attempted": False, "reranking_applied": False,
                },
            },
            "generation": {
                "provider": "groq", "model": "openai/gpt-oss-120b",
                "diagnostics": {"fallback_used": False, "attempts": [{
                    "provider": "groq", "model": "openai/gpt-oss-120b", "status": "success",
                    "latency_ms": 9.0, "usage": {"input_tokens": 20, "output_tokens": 10},
                }]},
            },
        }


class TestHTTPObservation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.config = ObservabilityLoggingConfig(enabled=True, payload_enabled=True,
                                                app_env="local", log_dir=self.path)
        self.user_id = uuid4()

    def app(self):
        @asynccontextmanager
        async def original(app):
            app.state.ready = True
            yield
            app.state.ready = False
        app = FastAPI(lifespan=observed_lifespan(original, app_env="local"))
        configure_http(app)
        app.add_middleware(RAGObservationMiddleware)

        @app.post("/api/v1/rag/ask", response_model=AskResponse)
        async def ask(payload: AskRequest, request: Request):
            if request.headers.get("authorization") != "Bearer fixture":
                raise HTTPException(401, detail="private error")
            result = await observe_rag_run(request, SimpleNamespace(id=self.user_id),
                                           FakeService(), payload)
            if payload.query == "mapper error":
                raise HTTPException(503, detail="private error")
            public = AskResponse(
                request_id=result["request_id"], status="success", answer=result["answer"],
                sources=[PublicCitation(citation_id="S1")],
            )
            observe_public_answer(request, payload.query, public)
            return public

        @app.post("/api/v1/auth/login")
        async def login():
            return {"token": "never log this"}

        return app

    def read(self, name):
        p = self.path / name
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def request(self, query, token=True):
        with patch.object(ObservabilityLoggingConfig, "from_env", return_value=self.config):
            with TestClient(self.app()) as client:
                return client.post("/api/v1/rag/ask", json={"query": query},
                                   headers={"Authorization": "Bearer fixture"} if token else {})

    def test_success_correlated_and_payload_sanitized(self):
        response = self.request("How to stay safe?")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.read("events.jsonl")), 1)
        event = self.read("events.jsonl")[0]
        payload = self.read("payloads.jsonl")[0]
        self.assertEqual(event["http_request_id"], response.headers["X-Request-ID"])
        self.assertEqual(event["rag"]["rag_request_id"], response.json()["request_id"])
        self.assertEqual(event["user_id"], str(self.user_id))
        self.assertEqual(event["pipeline_state"], "returned")
        self.assertEqual(event["generation_usage"]["known_input_tokens"], 20)
        self.assertEqual(event["generation_usage"]["attempts_missing_total"], 1)
        self.assertEqual(payload["http_request_id"], event["http_request_id"])
        self.assertNotIn("alice@example.com", payload["answer"])
        self.assertNotIn("alice@example.com", json.dumps(event))

    def test_unauthenticated_no_payload(self):
        response = self.request("private text", token=False)
        self.assertEqual(response.status_code, 401)
        event = self.read("events.jsonl")[0]
        self.assertEqual(event["http_status"], 401)
        self.assertEqual(event["pipeline_state"], "not_started")
        self.assertIsNone(event["user_id"])
        self.assertEqual(self.read("payloads.jsonl"), [])
        self.assertNotIn("private text", json.dumps(event))

    def test_validation_no_payload(self):
        response = self.request("")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.read("events.jsonl")[0]["http_status"], 422)
        self.assertEqual(self.read("payloads.jsonl"), [])

    def test_pipeline_timeout(self):
        response = self.request("timeout")
        self.assertGreaterEqual(response.status_code, 500)
        event = self.read("events.jsonl")[0]
        self.assertEqual(event["http_status"], response.status_code)
        self.assertEqual(event["pipeline_state"], "failed_without_result")
        self.assertIsNone(event["rag"])
        self.assertEqual(self.read("payloads.jsonl"), [])

    def test_mapping_failure_keeps_metrics_not_payload(self):
        response = self.request("mapper error")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.read("events.jsonl")[0]["pipeline_state"], "returned")
        self.assertEqual(self.read("payloads.jsonl"), [])

    def test_disabled(self):
        self.config = replace(self.config, enabled=False, payload_enabled=False)
        self.assertEqual(self.request("safe").status_code, 200)
        self.assertEqual(self.read("events.jsonl"), [])

    def test_payload_disabled(self):
        self.config = replace(self.config, payload_enabled=False)
        self.assertEqual(self.request("safe").status_code, 200)
        self.assertEqual(len(self.read("events.jsonl")), 1)
        self.assertEqual(self.read("payloads.jsonl"), [])

    def test_non_rag_ignored(self):
        with patch.object(ObservabilityLoggingConfig, "from_env", return_value=self.config):
            with TestClient(self.app()) as client:
                self.assertEqual(client.post("/api/v1/auth/login").status_code, 200)
        self.assertEqual(self.read("events.jsonl"), [])
        self.assertEqual(self.read("payloads.jsonl"), [])

    def test_invalid_config_degrades(self):
        with patch.object(ObservabilityLoggingConfig, "from_env", side_effect=ValueError("secret")):
            with TestClient(self.app()) as client:
                response = client.post("/api/v1/rag/ask", json={"query":"safe"},
                                       headers={"Authorization":"Bearer fixture"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.read("events.jsonl"), [])

    def test_projection_error_preserves_response(self):
        with patch("app.services.observability.http_instrumentation.capture_rag_metrics",
                   side_effect=ValueError("private diagnostics")):
            response = self.request("safe")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.read("events.jsonl")[0]["pipeline_state"], "unknown")
        self.assertEqual(self.read("payloads.jsonl"), [])

    def test_sink_failure_preserves_response(self):
        self.config = replace(self.config, log_dir=self.path / "blocked")
        self.config.log_dir.write_text("not a directory")
        self.assertEqual(self.request("safe").status_code, 200)
        self.assertEqual(self.read("events.jsonl"), [])


class TestQueue(unittest.IsolatedAsyncioTestCase):
    async def test_full_queue_drops_and_shutdown_drains(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = ObservationRuntime(ObservabilityLoggingConfig(enabled=True, log_dir=Path(tmp)), capacity=1)
            await runtime.start()
            metric = HTTPRequestMetric(http_request_id=uuid4(), started_at=datetime.now(timezone.utc),
                                       duration_ms=1.0, http_status=401, pipeline_state="not_started")
            self.assertTrue(runtime.submit(metric))
            self.assertFalse(runtime.submit(metric))
            self.assertEqual(runtime.queue_dropped, 1)
            await runtime.close()
            self.assertEqual(runtime.sink.stats.event_writes, 1)

    async def test_worker_error_does_not_prevent_next_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = ObservationRuntime(ObservabilityLoggingConfig(enabled=True, log_dir=Path(tmp)))
            await runtime.start()
            metric = HTTPRequestMetric(http_request_id=uuid4(), started_at=datetime.now(timezone.utc),
                                       duration_ms=1.0, http_status=401, pipeline_state="not_started")
            with patch.object(runtime, "_write", side_effect=[RuntimeError("private"), None]) as write:
                runtime.submit(metric)
                runtime.submit(metric)
                await runtime.close()
                self.assertEqual(write.call_count, 2)
            self.assertEqual(runtime.worker_errors, 1)


if __name__ == "__main__":
    unittest.main()
