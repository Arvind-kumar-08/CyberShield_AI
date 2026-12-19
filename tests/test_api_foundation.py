"""Health and lifecycle unit tests; no DB, Redis, or billable provider calls."""
import unittest
from contextlib import asynccontextmanager, ExitStack
from unittest.mock import Mock, patch
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from app.main import app
from app.services.rag.rag_resources import RAGResources


class TestAPIFoundation(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.events = []

        @asynccontextmanager
        async def fake_rag(application):
            self.events.append("rag_start")
            application.state.rag_resources = RAGResources(
                embedder=Mock(),
                reranker=Mock(),
                reranker_model="test",
                generation_config=Mock(),
                providers={"test": Mock()},
            )
            application.state.rag_options = object()
            application.state.rag_scope = {
                UUID("a987a976-de85-4c1c-9de8-4267ee750001"): ("a" * 64, 139),
            }
            try:
                yield
            finally:
                application.state.rag_resources = None
                application.state.rag_options = None
                application.state.rag_scope = None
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
        self.verify_snapshot = self.stack.enter_context(
            patch("app.api.routes.health.verify_snapshot")
        )

    def test_root_and_liveness(self):
        with TestClient(app) as client:
            self.assertEqual(client.get("/").json()["status"], "running")
            self.assertEqual(client.get("/health/live").json(), {"status": "alive"})

    def test_readiness_healthy(self):
        with TestClient(app) as client:
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "ready")
            self.assertEqual(response.json()["checks"], {
                name: {"status": "healthy"} for name in (
                    "database", "redis", "rag_resources", "knowledge_corpus"
                )
            })
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.verify_snapshot.assert_called_once()
            self.assertEqual(
                self.verify_snapshot.call_args.args[1], app.state.rag_scope
            )
            owner = app.state.rag_resources
            self.assertEqual(owner.embedder.mock_calls, [])
            self.assertEqual(owner.reranker.mock_calls, [])
            self.assertEqual(owner.providers["test"].mock_calls, [])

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
                self.assertEqual(response.json()["checks"]["knowledge_corpus"]["status"], "unhealthy")
                self.verify_snapshot.assert_not_called()

    def test_readiness_missing_rag_owner(self):
        with TestClient(app) as client:
            app.state.rag_resources = None
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["checks"]["rag_resources"]["status"], "unhealthy")

    def test_readiness_missing_rag_options(self):
        with TestClient(app) as client:
            app.state.rag_options = None
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["checks"]["rag_resources"]["status"], "unhealthy")

    def test_readiness_closing_rag_owner(self):
        with TestClient(app) as client:
            client.portal.call(app.state.rag_resources.stop_accepting)
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["checks"]["rag_resources"]["status"], "unhealthy")

    def test_readiness_busy_rag_owner_still_healthy(self):
        with TestClient(app) as client:
            owner = app.state.rag_resources

            async def acquire():
                # Hold the same lock used by the production lease.
                await owner._lock.acquire()

            async def release():
                owner._lock.release()

            client.portal.call(acquire)
            try:
                response = client.get("/health/ready")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "ready")
            finally:
                client.portal.call(release)

    def test_readiness_empty_scope(self):
        with TestClient(app) as client:
            app.state.rag_scope = {}
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["checks"]["knowledge_corpus"]["status"], "unhealthy")
            self.verify_snapshot.assert_not_called()

    def test_readiness_snapshot_mismatch(self):
        self.verify_snapshot.side_effect = RuntimeError("internal detail")
        with TestClient(app) as client:
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["checks"]["knowledge_corpus"]["status"], "unhealthy")
            self.assertNotIn("internal detail", response.text)
            self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_readiness_snapshot_database_error(self):
        self.verify_snapshot.side_effect = SQLAlchemyError("internal detail")
        with TestClient(app) as client:
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["checks"]["knowledge_corpus"]["status"], "unhealthy")

    def test_liveness_does_not_check_dependencies(self):
        with TestClient(app) as client:
            with patch("app.api.routes.health.verify_database", side_effect=RuntimeError), patch(
                "app.api.routes.health.verify_redis", side_effect=RedisError
            ):
                self.assertEqual(client.get("/health/live").json(), {"status": "alive"})
            self.verify_snapshot.assert_not_called()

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
