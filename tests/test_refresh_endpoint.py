"""Refresh request and HTTP contract tests (no live services)."""
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.http_middleware import configure_http
from app.api.routes import auth
from app.api import auth_dependencies as auth_deps
from app.schemas.auth import LoginResponse, PublicUser, RefreshRequest
from app.services.auth.auth_service import AuthService, InvalidCredentials


class RefreshSchemaTests(unittest.TestCase):
    def test_secret_not_in_repr(self):
        self.assertNotIn("synthetic-secret", repr(RefreshRequest(refresh_token="synthetic-secret")))

    def test_extra_fields_forbidden(self):
        with self.assertRaises(ValidationError):
            RefreshRequest(refresh_token="synthetic", user_id=str(uuid4()))

    def test_empty_and_oversize_rejected(self):
        for value in ("", "x" * 513, 123):
            with self.subTest(length=type(value).__name__), self.assertRaises(ValidationError):
                RefreshRequest(refresh_token=value)


class RefreshEndpointTests(unittest.TestCase):
    def setUp(self):
        self.service = Mock(spec=AuthService)
        now = datetime.now(timezone.utc)
        self.service.refresh.return_value = LoginResponse(
            user=PublicUser(id=uuid4(), email="sample@example.com", full_name="Example",
                            role="user", is_active=True),
            access_token="new-access", refresh_token="new-refresh",
            access_expires_at=now+timedelta(minutes=15),
            session_expires_at=now+timedelta(days=1),
        )
        self.app = FastAPI()
        configure_http(self.app)
        self.app.include_router(auth.router, prefix="/api/v1")
        self.app.dependency_overrides[auth_deps.get_auth_service] = lambda: self.service
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)

    def post(self, body=None):
        return self.client.post("/api/v1/auth/refresh", json=(
            {"refresh_token": "old-secret"} if body is None else body
        ))

    def assert_error(self, response, status_code, error_code):
        self.assertEqual(response.status_code, status_code)
        self.assertEqual(response.json()["error_code"], error_code)
        self.assertEqual(response.json()["request_id"], response.headers["x-request-id"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("old-secret", response.text)

    def test_success(self):
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["refresh_token"], "new-refresh")
        self.assertEqual(response.json()["access_token"], "new-access")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.service.refresh.call_args.args[0].refresh_token.get_secret_value(), "old-secret")

    def test_invalid_or_replayed_credential(self):
        self.service.refresh.side_effect = InvalidCredentials("old-secret")
        response = self.post()
        self.assert_error(response, 401, "unauthorized")
        self.assertEqual(response.headers["www-authenticate"], "Bearer")

    def test_invalid_payload(self):
        self.assert_error(self.post({"refresh_token": ""}), 422, "validation_error")
        self.service.refresh.assert_not_called()

    def test_busy(self):
        for _ in range(2):
            self.assertTrue(auth_deps._AUTH_SLOTS.acquire(blocking=False))
            self.addCleanup(auth_deps._AUTH_SLOTS.release)
        response = self.post()
        self.assert_error(response, 503, "service_unavailable")
        self.assertEqual(response.headers["retry-after"], "1")
        self.service.refresh.assert_not_called()

    def test_failure_is_sanitized_and_slot_released(self):
        self.service.refresh.side_effect = RuntimeError("old-secret")
        self.assert_error(self.post(), 500, "internal_server_error")
        self.service.refresh.side_effect = None
        self.assertEqual(self.post().status_code, 200)

    def test_production_guard(self):
        self.app.dependency_overrides.clear()
        with patch.object(auth_deps, "settings", Mock(APP_ENV="production")):
            self.assert_error(self.post(), 503, "service_unavailable")


if __name__ == "__main__":
    unittest.main()
