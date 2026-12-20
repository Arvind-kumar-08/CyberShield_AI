"""HTTP-level route and dependency tests without external service calls."""

import unittest
from contextlib import asynccontextmanager
from enum import Enum
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from sqlalchemy.exc import OperationalError

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.router import api_router
from app.api.auth_dependencies import get_auth_service
from app.api.dependencies import get_rag_service
from app.schemas.auth import PublicUser
from app.services.auth.auth_service import AuthService, InvalidCredentials
from app.api.http_middleware import configure_http
from app.api.rag_mapper import ABSTENTION_MESSAGE
from app.services.rag.rag_resources import RAGResourceBusy


PATH = "/api/v1/rag/ask"


class Status(str, Enum):
    SUCCESS = "success"
    ABSTAINED = "abstained"
    FAILED = "failed"


def internal_result(status=Status.SUCCESS):
    success = status == Status.SUCCESS
    source = SimpleNamespace(
        citation_id="S1",
        document_title="Cyber Safety Guide",
        section_title="Privacy",
        page_numbers=[35, 36],
        source_url="https://example.org/guide.pdf",
        chunk_key="secret-chunk-key",
        retrieval_rank=1,
        content="private context",
    )
    return SimpleNamespace(
        request_id="test-request-id",
        status=status,
        answer="Use privacy controls [S1]." if success else "Private provider text",
        sources=[source] if success else [],
        generation=SimpleNamespace(
            cited_ids=["S1"] if success else [],
            error_code="private-provider-error",
            provider="groq",
        ),
        diagnostics={"token_usage": 123},
    )


class TestRAGEndpoint(unittest.TestCase):
    def setUp(self):
        # Mount the actual API router and execute the real request dependency,
        # but replace its resource factory with a deterministic fake.
        self.app = FastAPI()
        configure_http(self.app)
        self.app.include_router(api_router)
        self.app.state.rag_resources = object()
        self.app.state.rag_options = object()
        self.app.state.rag_scope = {"snapshot": ("hash", 1)}
        self.events = []
        self.timeline = []
        self.user = PublicUser(id=uuid4(), email="test@example.com",
                               full_name="Synthetic", role="user", is_active=True)
        self.auth_service = Mock(spec=AuthService)

        def authenticate(token):
            self.timeline.append("authenticated")
            return self.user

        self.auth_service.authenticate.side_effect = authenticate
        self.app.dependency_overrides[get_auth_service] = lambda: self.auth_service
        self.service = SimpleNamespace(run=AsyncMock(return_value=internal_result()))
        self.acquire_error = None

        @asynccontextmanager
        async def fake_open(*args, **kwargs):
            if self.acquire_error is not None:
                raise self.acquire_error
            self.timeline.append("lease")
            self.events.append("open")
            try:
                yield self.service
            finally:
                self.events.append("close")

        self.factory_patch = patch(
            "app.api.dependencies.open_rag_service", fake_open
        )
        self.factory_patch.start()
        self.addCleanup(self.factory_patch.stop)
        self.client = TestClient(self.app, headers={"Authorization": "Bearer synthetic-token"})
        self.addCleanup(self.client.close)

    def test_successful_question(self):
        result = self.client.post(PATH, json={"query": "What is phishing?"})
        self.assertEqual(result.status_code, 200, result.text)
        body = result.json()
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["request_id"], "test-request-id")
        self.assertEqual(body["sources"][0]["citation_id"], "S1")
        self.assertEqual(set(body), {"request_id", "status", "answer", "sources"})
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        self.assertEqual(self.events, ["open", "close"])
        self.service.run.assert_awaited_once()
        self.auth_service.authenticate.assert_called_once_with("synthetic-token")
        self.assertEqual(self.timeline, ["authenticated", "lease"])

    def test_normalized_query_forwarded(self):
        result = self.client.post(PATH, json={"query": "  What is phishing?  "})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.service.run.await_args.args[0].query, "What is phishing?")

    def test_abstention(self):
        self.service.run.return_value = internal_result(Status.ABSTAINED)
        response = self.client.post(PATH, json={"query": "What is the weather?"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "abstained")
        self.assertEqual(response.json()["answer"], ABSTENTION_MESSAGE)
        self.assertEqual(response.json()["sources"], [])
        self.assertEqual(self.events, ["open", "close"])

    def test_invalid_body_never_acquires_resources(self):
        for body in ({}, {"query": "  "}, {"query": "x" * 501}, {"query": 123}):
            with self.subTest(body=body):
                result = self.client.post(PATH, json=body)
                self.assertEqual(result.status_code, 422)
        self.service.run.assert_not_awaited()
        self.assertEqual(self.events, [])

    def test_client_pipeline_settings_rejected(self):
        for key in ("enable_reranking", "model", "cache_answers", "top_k"):
            with self.subTest(key=key):
                result = self.client.post(PATH, json={"query": "Phishing?", key: False})
                self.assertEqual(result.status_code, 422)
        self.service.run.assert_not_awaited()
        self.assertEqual(self.events, [])

    def test_malformed_json(self):
        result = self.client.post(PATH, content="{", headers={"Content-Type": "application/json"})
        self.assertEqual(result.status_code, 422)
        self.assertEqual(self.events, [])

    def test_failed_result_returns_503(self):
        self.service.run.return_value = internal_result(Status.FAILED)
        result = self.client.post(PATH, json={"query": "Phishing?"})
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("private-provider-error", result.text)
        self.assertNotIn("Private provider text", result.text)
        self.assertEqual(self.events, ["open", "close"])

    def test_busy_resource_returns_503_retry_after(self):
        self.acquire_error = RAGResourceBusy("internal detail")
        result = self.client.post(PATH, json={"query": "Phishing?"})
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.headers["Retry-After"], "5")
        self.assertNotIn("internal detail", result.text)
        self.service.run.assert_not_awaited()

    def test_missing_application_resources(self):
        self.app.state.rag_resources = None
        result = self.client.post(PATH, json={"query": "Phishing?"})
        self.assertEqual(result.status_code, 503)
        self.service.run.assert_not_awaited()
        self.assertEqual(self.events, [])

    def test_timeout_returns_503_and_closes_lease(self):
        self.service.run.side_effect = TimeoutError("provider secret")
        result = self.client.post(PATH, json={"query": "Phishing?"})
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("provider secret", result.text)
        self.assertEqual(self.events, ["open", "close"])

    def test_invalid_citations_return_500(self):
        self.service.run.return_value.generation.cited_ids = ["S99"]
        result = self.client.post(PATH, json={"query": "Phishing?"})
        self.assertEqual(result.status_code, 500)
        self.assertNotIn("S99", result.text)
        self.assertEqual(self.events, ["open", "close"])

    def test_unexpected_exception_returns_safe_500(self):
        self.service.run.side_effect = RuntimeError("private provider detail")
        result = self.client.post(PATH, json={"query": "Phishing?"})
        self.assertEqual(result.status_code, 500)
        self.assertEqual(result.json(), {
            "detail": "Unable to process the request.",
            "error_code": "internal_server_error",
            "request_id": result.headers["X-Request-ID"],
        })
        self.assertEqual(self.events, ["open", "close"])

    def test_get_not_allowed(self):
        result = self.client.get(PATH)
        self.assertEqual(result.status_code, 405)
        self.service.run.assert_not_awaited()

    def test_openapi_contract(self):
        operation = self.client.get("/openapi.json").json()["paths"][PATH]["post"]
        body_schema = operation["requestBody"]["content"]["application/json"]["schema"]
        self.assertTrue(body_schema["$ref"].endswith("/AskRequest"))
        self.assertIn({"CyberShieldAccessToken": []}, operation["security"])
        for code in ("200", "401", "422", "503", "500"):
            self.assertIn(code, operation["responses"])
        self.assertEqual(self.events, [])


    def assert_denied_without_lease(self, response, status_code, error_code):
        self.assertEqual(response.status_code, status_code)
        self.assertEqual(response.json()["error_code"], error_code)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json()["request_id"], response.headers["X-Request-ID"])
        self.assertEqual(self.events, [])
        self.service.run.assert_not_awaited()

    def test_missing_bearer_never_leases(self):
        self.client.headers.pop("Authorization")
        response = self.client.post(PATH, json={"query": "Phishing?"})
        self.assert_denied_without_lease(response, 401, "unauthorized")
        self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")
        self.auth_service.authenticate.assert_not_called()

    def test_route_retains_auth_when_resource_dependency_overridden(self):
        factory = Mock(return_value=self.service)
        self.app.dependency_overrides[get_rag_service] = lambda: factory()
        self.client.headers.pop("Authorization")
        response = self.client.post(PATH, json={"query": "Phishing?"})
        self.assert_denied_without_lease(response, 401, "unauthorized")
        factory.assert_not_called()

    def test_invalid_or_revoked_bearer_never_leases(self):
        self.auth_service.authenticate.side_effect = InvalidCredentials("private token")
        response = self.client.post(PATH, json={"query": "Phishing?"})
        self.assert_denied_without_lease(response, 401, "unauthorized")
        self.assertNotIn("private token", response.text)

    def test_wrong_scheme_never_leases(self):
        response = self.client.post(PATH, json={"query": "Phishing?"},
                                    headers={"Authorization": "Basic synthetic-token"})
        self.assert_denied_without_lease(response, 401, "unauthorized")
        self.auth_service.authenticate.assert_not_called()

    def test_auth_db_failure_never_leases(self):
        self.auth_service.authenticate.side_effect = OperationalError("private detail", {}, Exception("down"))
        response = self.client.post(PATH, json={"query": "Phishing?"})
        self.assert_denied_without_lease(response, 503, "service_unavailable")
        self.assertNotIn("private detail", response.text)

    def test_admin_can_ask(self):
        self.user = self.user.model_copy(update={"role": "admin"})
        response = self.client.post(PATH, json={"query": "Phishing?"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.timeline, ["authenticated", "lease"])
        self.auth_service.authenticate.assert_called_once()

    def test_client_supplied_identity_rejected(self):
        response = self.client.post(PATH, json={"query": "Phishing?", "user_id": str(uuid4())})
        self.assert_denied_without_lease(response, 422, "validation_error")


if __name__ == "__main__":
    unittest.main()
