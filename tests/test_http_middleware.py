"""Exercise the HTTP boundary without PostgreSQL, Redis or provider calls."""

import unittest
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.api.http_middleware import configure_http
from app.api.rag_mapper import InvalidRAGResult, RAGExecutionFailed
from app.schemas.rag import AskRequest


class Output(BaseModel):
    value: int


class TestHTTPMiddleware(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        configure_http(self.app)

        @self.app.post("/echo")
        async def echo(payload: AskRequest, request: Request):
            return {"http_request_id": request.state.http_request_id}

        @self.app.get("/busy")
        async def busy():
            raise HTTPException(503, detail="SECRET", headers={"Retry-After": "5"})

        @self.app.get("/failed")
        async def failed():
            raise RAGExecutionFailed("SECRET")

        @self.app.get("/invalid")
        async def invalid():
            raise InvalidRAGResult("SECRET")

        @self.app.get("/timeout")
        async def timeout():
            raise TimeoutError("SECRET")

        @self.app.get("/unexpected")
        async def unexpected():
            raise RuntimeError("SECRET")

        @self.app.get("/bad-response", response_model=Output)
        async def bad_response():
            return {"value": "SECRET"}

        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.json()["error_code"], code)
        self.assertEqual(set(response.json()), {"error_code", "detail", "request_id"})
        self.assertEqual(response.json()["request_id"], response.headers["X-Request-ID"])
        UUID(response.headers["X-Request-ID"])
        self.assertGreaterEqual(float(response.headers["X-Process-Time-Ms"]), 0)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("SECRET", response.text)

    def test_success_headers_and_state(self):
        response = self.client.post("/echo", json={"query": "What is phishing?"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["http_request_id"], response.headers["X-Request-ID"])
        UUID(response.headers["X-Request-ID"])
        self.assertGreaterEqual(float(response.headers["X-Process-Time-Ms"]), 0)

    def test_correlation_ids_are_unique_and_server_owned(self):
        first = self.client.post("/echo", json={"query": "Phishing?"},
                                 headers={"X-Request-ID": "client-supplied"})
        second = self.client.post("/echo", json={"query": "Phishing?"},
                                  headers={"X-Request-ID": "client-supplied"})
        self.assertNotEqual(first.headers["X-Request-ID"], "client-supplied")
        self.assertNotEqual(first.headers["X-Request-ID"], second.headers["X-Request-ID"])

    def test_validation_hides_raw_input(self):
        response = self.client.post("/echo", json={"query": "SECRET" * 100})
        self.assert_error(response, 422, "validation_error")

    def test_extra_field_name_and_value_are_hidden(self):
        response = self.client.post("/echo", json={"query": "Phishing?", "SECRET": "SECRET"})
        self.assert_error(response, 422, "validation_error")

    def test_malformed_json_is_sanitized(self):
        response = self.client.post("/echo", content='{"query": "SECRET"',
                                    headers={"Content-Type": "application/json"})
        self.assert_error(response, 422, "validation_error")

    def test_not_found(self):
        self.assert_error(self.client.get("/no-route-SECRET"), 404, "not_found")

    def test_method_not_allowed_preserves_allow(self):
        response = self.client.get("/echo")
        self.assert_error(response, 405, "method_not_allowed")
        self.assertIn("POST", response.headers["Allow"])

    def test_busy_preserves_retry_after(self):
        response = self.client.get("/busy")
        self.assert_error(response, 503, "service_unavailable")
        self.assertEqual(response.headers["Retry-After"], "5")

    def test_generation_failure(self):
        self.assert_error(self.client.get("/failed"), 503, "service_unavailable")

    def test_timeout(self):
        self.assert_error(self.client.get("/timeout"), 503, "service_unavailable")

    def test_invalid_rag_output(self):
        self.assert_error(self.client.get("/invalid"), 500, "internal_server_error")

    def test_unexpected_error(self):
        self.assert_error(self.client.get("/unexpected"), 500, "internal_server_error")

    def test_response_validation_error(self):
        self.assert_error(self.client.get("/bad-response"), 500, "internal_server_error")

    def test_access_logs_do_not_echo_input_or_raw_path(self):
        with self.assertLogs("app.api.http_middleware", level="INFO") as captured:
            self.client.post("/echo?secret=SECRET", json={"query": "SECRET"})
            self.client.get("/no-route-SECRET?secret=SECRET")
        joined = "\n".join(captured.output)
        self.assertIn("duration_ms=", joined)
        self.assertIn("status=200", joined)
        self.assertIn("status=404", joined)
        self.assertNotIn("SECRET", joined)


if __name__ == "__main__":
    unittest.main()
