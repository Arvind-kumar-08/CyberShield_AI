"""HTTP contracts and authorization dependency tests without live services."""
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.api import auth_dependencies as auth_deps
from app.api.routes import auth
from app.api.http_middleware import configure_http
from app.schemas.auth import PublicUser
from app.services.auth.auth_service import AuthService, InvalidCredentials


class AuthAccessEndpointTests(unittest.TestCase):
    def setUp(self):
        self.service = Mock(spec=AuthService)
        self.user = PublicUser(id=uuid4(), email="sample@example.com",
                               full_name="Example", role="user", is_active=True)
        self.service.authenticate.return_value = self.user
        self.app = FastAPI()
        configure_http(self.app)
        self.app.include_router(auth.router, prefix="/api/v1")
        self.app.dependency_overrides[auth_deps.get_auth_service] = lambda: self.service
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.headers = {"Authorization": "Bearer synthetic-token"}

    def get(self, route="me", headers=None):
        return self.client.get("/api/v1/auth/" + route,
                               headers=self.headers if headers is None else headers)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.json()["error_code"], code)
        self.assertEqual(response.json()["request_id"], response.headers["x-request-id"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("synthetic-token", response.text)

    def test_me_success_sanitized(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), self.user.model_dump(mode="json"))
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.service.authenticate.assert_called_once_with("synthetic-token")

    def test_no_bearer(self):
        for route in ("me", "admin-check"):
            response = self.get(route, headers={})
            self.assert_error(response, 401, "unauthorized")
            self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.service.authenticate.assert_not_called()

    def test_wrong_or_duplicate_header(self):
        for headers in (
            {"Authorization": "Basic synthetic-token"},
            {"Authorization": "Bearer a b"},
            [("Authorization", "Bearer synthetic-token"), ("Authorization", "Bearer other")],
        ):
            self.assert_error(self.get(headers=headers), 401, "unauthorized")
        self.service.authenticate.assert_not_called()

    def test_invalid_credentials(self):
        self.service.authenticate.side_effect = InvalidCredentials("synthetic-token")
        for route in ("me", "admin-check"):
            self.assert_error(self.get(route), 401, "unauthorized")

    def test_regular_user_forbidden(self):
        response = self.get("admin-check")
        self.assert_error(response, 403, "forbidden")
        self.assertNotIn("www-authenticate", response.headers)

    def test_admin_allowed(self):
        self.service.authenticate.return_value = self.user.model_copy(update={"role": "admin"})
        response = self.get("admin-check")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["role"], "admin")
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_role_header_cannot_override_database_role(self):
        response = self.get("admin-check", headers={**self.headers, "X-Role": "admin"})
        self.assert_error(response, 403, "forbidden")

    def test_role_rechecked_each_request(self):
        self.service.authenticate.side_effect = [
            self.user.model_copy(update={"role": "admin"}), self.user,
        ]
        self.assertEqual(self.get("admin-check").status_code, 200)
        self.assert_error(self.get("admin-check"), 403, "forbidden")
        self.assertEqual(self.service.authenticate.call_count, 2)

    def test_db_error_fails_closed(self):
        self.service.authenticate.side_effect = OperationalError("synthetic-token", {}, Exception("down"))
        self.assert_error(self.get(), 503, "service_unavailable")

    def test_busy(self):
        for _ in range(2):
            self.assertTrue(auth_deps._AUTH_SLOTS.acquire(blocking=False))
            self.addCleanup(auth_deps._AUTH_SLOTS.release)
        self.assert_error(self.get(), 503, "service_unavailable")
        self.service.authenticate.assert_not_called()

    def test_production_guard(self):
        self.app.dependency_overrides.clear()
        with patch.object(auth_deps, "settings", Mock(APP_ENV="production")):
            self.assert_error(self.get(), 503, "service_unavailable")

    def test_openapi_security(self):
        schema = self.client.get("/openapi.json").json()
        for route in ("me", "admin-check"):
            operation = schema["paths"]["/api/v1/auth/" + route]["get"]
            self.assertIn({"CyberShieldAccessToken": []}, operation["security"])
            self.assertNotIn("requestBody", operation)


if __name__ == "__main__":
    unittest.main()
