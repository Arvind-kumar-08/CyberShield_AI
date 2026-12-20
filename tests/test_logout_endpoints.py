"""HTTP contract tests; no live services or real credentials."""
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.http_middleware import configure_http
from app.api.routes import auth
from app.api import auth_dependencies as auth_deps
from app.services.auth.auth_service import AuthService, InvalidCredentials


class LogoutEndpointsTests(unittest.TestCase):
    def setUp(self):
        self.service = Mock(spec=AuthService)
        app = FastAPI()
        configure_http(app)
        app.include_router(auth.router, prefix="/api/v1")
        app.dependency_overrides[auth_deps.get_auth_service] = lambda: self.service
        self.app = app
        self.client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.headers = {"Authorization": "Bearer synthetic-token"}

    def post(self, endpoint="logout", headers=None):
        return self.client.post("/api/v1/auth/" + endpoint,
                                headers=self.headers if headers is None else headers)

    def assert_error(self, response, code, error_code):
        self.assertEqual(response.status_code, code)
        self.assertEqual(response.json()["error_code"], error_code)
        self.assertEqual(response.json()["request_id"], response.headers["x-request-id"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("synthetic-token", response.text)

    def test_logout_success(self):
        response = self.post()
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.service.logout.assert_called_once_with("synthetic-token", all_sessions=False)

    def test_logout_all_success(self):
        response = self.post("logout-all")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.service.logout.assert_called_once_with("synthetic-token", all_sessions=True)

    def test_missing_token(self):
        response = self.post(headers={})
        self.assert_error(response, 401, "unauthorized")
        self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.service.logout.assert_not_called()

    def test_invalid_header(self):
        for value in ("Basic synthetic-token", "Bearer", "Bearer a b", "Bearer " + "x" * 2049):
            with self.subTest(scheme=value[:5]):
                self.assert_error(self.post(headers={"Authorization": value}), 401, "unauthorized")
        self.service.logout.assert_not_called()

    def test_duplicate_header_rejected(self):
        response = self.post(headers=[("Authorization", "Bearer synthetic-token"),
                                      ("Authorization", "Bearer other-token")])
        self.assert_error(response, 401, "unauthorized")
        self.service.logout.assert_not_called()

    def test_service_rejection(self):
        self.service.logout.side_effect = InvalidCredentials("synthetic-token")
        for endpoint in ("logout", "logout-all"):
            self.assert_error(self.post(endpoint), 401, "unauthorized")

    def test_busy(self):
        for _ in range(2):
            self.assertTrue(auth_deps._AUTH_SLOTS.acquire(blocking=False))
            self.addCleanup(auth_deps._AUTH_SLOTS.release)
        self.assert_error(self.post(), 503, "service_unavailable")
        self.service.logout.assert_not_called()

    def test_unexpected_failure(self):
        self.service.logout.side_effect = RuntimeError("synthetic-token")
        self.assert_error(self.post(), 500, "internal_server_error")
        self.service.logout.side_effect = None
        self.assertEqual(self.post().status_code, 204)

    def test_production_guard(self):
        self.app.dependency_overrides.clear()
        with patch.object(auth_deps, "settings", Mock(APP_ENV="production")):
            self.assert_error(self.post(), 503, "service_unavailable")

    def test_openapi_has_bearer_security(self):
        schema = self.client.get("/openapi.json").json()
        for endpoint in ("logout", "logout-all"):
            operation = schema["paths"]["/api/v1/auth/" + endpoint]["post"]
            self.assertIn({"CyberShieldAccessToken": []}, operation["security"])
            self.assertNotIn("requestBody", operation)


if __name__ == "__main__":
    unittest.main()
