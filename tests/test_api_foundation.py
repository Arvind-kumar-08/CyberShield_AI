"""Health and lifecycle unit tests; no DB, Redis, or billable provider calls."""
import unittest
from contextlib import asynccontextmanager, ExitStack
from unittest.mock import patch

from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from app.main import app


class TestAPIFoundation(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.events = []

        @asynccontextmanager
        async def fake_rag(application):
            self.events.append("rag_start")
            application.state.rag_resources = object()
            try:
                yield
            finally:
                application.state.rag_resources = None
                self.events.append("rag_stop")

        for name in ("verify_database", "verify_redis"):
            self.stack.enter_context(patch("app.core.lifespan." + name))
        self.stack.enter_context(patch(
            "app.core.lifespan.open_application_rag", fake_rag
        ))
        self.stack.enter_context(patch(
            "app.core.lifespan.close_redis",
            side_effect=lambda: self.events.append("redis_stop"),
        ))
        self.stack.enter_context(patch(
            "app.core.lifespan.engine.dispose",
            side_effect=lambda: self.events.append("db_stop"),
        ))
        self.stack.enter_context(patch("app.api.routes.health.verify_database"))
        self.stack.enter_context(patch("app.api.routes.health.verify_redis"))

    def test_root_and_liveness(self):
        with TestClient(app) as client:
            self.assertEqual(client.get("/").json()["status"], "running")
            self.assertEqual(client.get("/health/live").json(), {"status": "alive"})

    def test_readiness_healthy(self):
        with TestClient(app) as client:
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "ready")

    def test_readiness_redis_degraded(self):
        with patch("app.api.routes.health.verify_redis", side_effect=RedisError):
            with TestClient(app) as client:
                response = client.get("/health/ready")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "degraded")

    def test_readiness_database_unavailable(self):
        with patch("app.api.routes.health.verify_database", side_effect=RuntimeError):
            with TestClient(app) as client:
                response = client.get("/health/ready")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["status"], "not_ready")

    def test_shutdown_order(self):
        with TestClient(app):
            self.assertIsNotNone(app.state.rag_resources)
            self.assertEqual(self.events, ["rag_start"])
        self.assertIsNone(app.state.rag_resources)
        self.assertEqual(self.events, ["rag_start", "rag_stop", "redis_stop", "db_stop"])

    def test_failed_startup_still_closes_pools(self):
        with patch("app.core.lifespan.verify_database", side_effect=RuntimeError("DB down")):
            with self.assertRaisesRegex(RuntimeError, "DB down"):
                with TestClient(app):
                    self.fail("invalid startup succeeded")
        self.assertEqual(self.events, ["redis_stop", "db_stop"])


if __name__ == "__main__":
    unittest.main()
