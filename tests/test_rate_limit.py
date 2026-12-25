"""Unit and HTTP contract tests; no real Redis, DB, or model providers."""
import asyncio
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.http_middleware import configure_http
from app.api.rate_limits import enforce_auth_limit, enforce_rag_limit, LimiterUnavailable
from app.core.rate_limit_config import RateLimitSettings
from app.services.security.rate_limiter import consume, peer_identity, rate_key, RateDecision


class CounterTests(unittest.TestCase):
    def test_eval_arguments_and_round_up(self):
        client = Mock()
        client.eval.return_value = [0, 0, 1001]
        self.assertEqual(consume(client, "rag", "user", limit=10, window_seconds=60),
                         RateDecision(False, 0, 2))
        _, n, key, cap, window = client.eval.call_args.args
        self.assertEqual((n, key, cap, window), (1, rate_key("rag", "user"), 10, 60000))

    def test_allowed_response(self):
        client = Mock()
        client.eval.return_value = [1, 4, 5000]
        self.assertTrue(consume(client, "rag", "user", limit=5, window_seconds=5).allowed)

    def test_expiring_now(self):
        client = Mock()
        client.eval.return_value = [0, 0, 0]
        self.assertEqual(consume(client, "rag", "user", limit=5, window_seconds=5).retry_after_seconds, 1)

    def test_invalid_responses(self):
        client = Mock()
        for reply in (None, [1, 0], [2, 0, 9], [0, 1, 9], [1, 5, 9], [1, 0, -1], [True, 0, 1]):
            with self.subTest(reply=reply):
                client.eval.return_value = reply
                with self.assertRaises(ValueError):
                    consume(client, "rag", "user", limit=5, window_seconds=5)

    def test_bad_config(self):
        with self.assertRaises(ValidationError):
            RateLimitSettings(_env_file=None, rag_requests=0)
        with self.assertRaises(ValueError):
            consume(Mock(), "rag", "user", limit=0, window_seconds=5)

    def test_key_scope(self):
        self.assertNotIn("192.0.2.1", rate_key("login", "192.0.2.1"))
        self.assertNotEqual(rate_key("login", "same"), rate_key("register", "same"))
        self.assertNotEqual(rate_key("rag", "first"), rate_key("rag", "second"))

    def test_peer_canonicalization(self):
        self.assertEqual(peer_identity("::ffff:192.0.2.1"), "192.0.2.1")
        self.assertEqual(peer_identity("2001:db8:1:2::1"), peer_identity("2001:db8:1:2::99"))
        self.assertEqual(peer_identity(None), "unknown-peer")
        self.assertEqual(peer_identity("invalid"), "unknown-peer")


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        configure_http(self.app)
        self.user_id = uuid4()
        self.expensive_work = Mock()

        @self.app.post("/synthetic-login")
        def login(request: Request):
            enforce_auth_limit(request, "login")
            self.expensive_work()
            return {"ok": True}

        @self.app.post("/synthetic-rag")
        async def rag(request: Request):
            await enforce_rag_limit(request, self.user_id)
            self.expensive_work()
            return {"ok": True}

        self.config = patch("app.api.rate_limits.get_rate_limit_settings",
                            return_value=RateLimitSettings(_env_file=None, enabled=True, login_requests=10, login_window_seconds=60, rag_requests=10, rag_window_seconds=60))
        self.config_mock = self.config.start()
        self.addCleanup(self.config.stop)
        self.backend = patch("app.api.rate_limits._redis_decision")
        self.backend_mock = self.backend.start()
        self.addCleanup(self.backend.stop)
        self.client = TestClient(self.app, client=("192.0.2.1", 5000))
        self.addCleanup(self.client.close)

    def test_429_contract_and_no_expensive_work(self):
        self.backend_mock.return_value = RateDecision(False, 0, 24)
        for endpoint in ("/synthetic-login", "/synthetic-rag"):
            response = self.client.post(endpoint)
            self.assertEqual(response.status_code, 429, response.text)
            self.assertEqual(response.json()["error_code"], "rate_limited")
            self.assertEqual(response.headers["Retry-After"], "24")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.json()["request_id"], response.headers["X-Request-ID"])
        self.expensive_work.assert_not_called()

    def test_auth_ignores_forwarded_header(self):
        self.backend_mock.return_value = RateDecision(True, 9, 60)
        self.assertEqual(self.client.post("/synthetic-login", headers={"X-Forwarded-For": "1.2.3.4"}).status_code, 200)
        self.backend_mock.assert_called_once_with("login", "192.0.2.1", limit=10, window_seconds=60)
        self.expensive_work.assert_called_once()

    def test_rag_identity(self):
        self.backend_mock.return_value = RateDecision(True, 9, 60)
        self.assertEqual(self.client.post("/synthetic-rag").status_code, 200)
        self.backend_mock.assert_called_once_with("rag", str(self.user_id), limit=10, window_seconds=60)

    def test_outage_fails_closed(self):
        self.backend_mock.side_effect = LimiterUnavailable("private details")
        response = self.client.post("/synthetic-rag")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error_code"], "service_unavailable")
        self.assertNotIn("private details", response.text)
        self.assertEqual(response.headers["Retry-After"], "5")
        self.expensive_work.assert_not_called()

    def test_disabled_bypasses_redis(self):
        self.config_mock.return_value = RateLimitSettings(_env_file=None, enabled=False)
        self.assertEqual(self.client.post("/synthetic-login").status_code, 200)
        self.backend_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
