"""Contract tests using the existing HTTP middleware and a fake auth service."""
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
from app.schemas.auth import LoginRequest, RegisterRequest, PublicUser, LoginResponse
from app.services.auth.auth_service import AuthService, DuplicateEmail, InvalidCredentials


PASSWORD = "Synthetic test passphrase only!"


class AuthSchemaTests(unittest.TestCase):
    def test_normalize_email_and_name(self):
        request = RegisterRequest(email="  SAMPLE@EXAMPLE.COM  ",
                                  full_name="  Example Name  ", password=PASSWORD)
        self.assertEqual(request.email, "sample@example.com")
        self.assertEqual(request.full_name, "Example Name")

    def test_invalid_email(self):
        with self.assertRaises(ValidationError):
            LoginRequest(email="invalid-email", password=PASSWORD)

    def test_register_password_minimum(self):
        with self.assertRaises(ValidationError):
            RegisterRequest(email="sample@example.com", full_name="Example", password="short")

    def test_login_allows_legacy_length(self):
        self.assertEqual(LoginRequest(email="sample@example.com", password="old").password.get_secret_value(), "old")

    def test_forbid_role_assignment(self):
        with self.assertRaises(ValidationError):
            RegisterRequest(email="sample@example.com", full_name="Example",
                            password=PASSWORD, role="admin")

    def test_no_password_in_repr(self):
        self.assertNotIn(PASSWORD, repr(LoginRequest(email="sample@example.com", password=PASSWORD)))


class AuthEndpointTests(unittest.TestCase):
    def setUp(self):
        self.service = Mock(spec=AuthService)
        self.user = PublicUser(id=uuid4(), email="sample@example.com", full_name="Example",
                               role="user", is_active=True)
        now = datetime.now(timezone.utc)
        self.service.register.return_value = self.user
        self.service.login.return_value = LoginResponse(
            user=self.user, access_token="synthetic-access", refresh_token="synthetic-refresh",
            access_expires_at=now+timedelta(minutes=15), session_expires_at=now+timedelta(days=30),
        )
        app = FastAPI()
        configure_http(app)
        app.include_router(auth.router, prefix="/api/v1")
        app.dependency_overrides[auth_deps.get_auth_service] = lambda: self.service
        self.app = app
        self.client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.login_body = {"email": "sample@example.com", "password": PASSWORD}
        self.register_body = {**self.login_body, "full_name": "Example"}

    def assert_error(self, response, code, error_code):
        self.assertEqual(response.status_code, code)
        self.assertEqual(response.json()["error_code"], error_code)
        self.assertEqual(response.json()["request_id"], response.headers["x-request-id"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn(PASSWORD, response.text)

    def test_register_success(self):
        response = self.client.post("/api/v1/auth/register", json=self.register_body)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["role"], "user")
        self.assertNotIn("password_hash", response.json())
        self.assertNotIn("access_token", response.json())
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_login_success(self):
        response = self.client.post("/api/v1/auth/login", json=self.login_body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["token_type"], "bearer")
        self.assertEqual(response.json()["refresh_token"], "synthetic-refresh")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("password_hash", response.json()["user"])

    def test_duplicate_registration(self):
        self.service.register.side_effect = DuplicateEmail("private details")
        response = self.client.post("/api/v1/auth/register", json=self.register_body)
        self.assert_error(response, 409, "conflict")
        self.assertNotIn("private details", response.text)

    def test_invalid_login(self):
        self.service.login.side_effect = InvalidCredentials("private details")
        response = self.client.post("/api/v1/auth/login", json=self.login_body)
        self.assert_error(response, 401, "unauthorized")
        self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.assertNotIn("private details", response.text)

    def test_invalid_body_does_not_call_service(self):
        response = self.client.post("/api/v1/auth/register", json={**self.register_body, "role": "admin"})
        self.assert_error(response, 422, "validation_error")
        self.service.register.assert_not_called()

    def test_busy_limit(self):
        self.assertTrue(auth_deps._AUTH_SLOTS.acquire(blocking=False))
        self.addCleanup(auth_deps._AUTH_SLOTS.release)
        self.assertTrue(auth_deps._AUTH_SLOTS.acquire(blocking=False))
        self.addCleanup(auth_deps._AUTH_SLOTS.release)
        response = self.client.post("/api/v1/auth/login", json=self.login_body)
        self.assert_error(response, 503, "service_unavailable")
        self.assertEqual(response.headers["retry-after"], "1")
        self.service.login.assert_not_called()

    def test_unexpected_error_sanitized_and_slot_released(self):
        self.service.login.side_effect = RuntimeError(PASSWORD)
        self.assert_error(self.client.post("/api/v1/auth/login", json=self.login_body),
                          500, "internal_server_error")
        self.service.login.side_effect = None
        self.assertEqual(self.client.post("/api/v1/auth/login", json=self.login_body).status_code, 200)

    def test_production_guard(self):
        self.app.dependency_overrides.clear()
        with patch.object(auth_deps, "settings", Mock(APP_ENV="production")):
            self.assert_error(self.client.post("/api/v1/auth/login", json=self.login_body),
                              503, "service_unavailable")


if __name__ == "__main__":
    unittest.main()
