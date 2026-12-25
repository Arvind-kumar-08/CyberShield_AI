"""HTTP + lifespan + real request-service composition, with fake I/O.

No DB/Redis connections or provider inference. The actual resource lease,
service factory, dependency, mapper and middleware all execute.
"""
import asyncio
import unittest
from contextlib import ExitStack, asynccontextmanager
from enum import Enum
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from redis.exceptions import RedisError

from app.main import app
from app.api.auth_dependencies import get_auth_service
from app.schemas.auth import PublicUser
from app.services.auth.auth_service import AuthService, InvalidCredentials
from app.services.rag.rag_resources import RAGResources


PATH = "/api/v1/rag/ask"
QUESTION = {"query": "How can students protect their privacy?"}
SCOPE = {UUID("a987a976-de85-4c1c-9de8-4267ee750001"): ("a" * 64, 139)}


class Status(str, Enum):
    SUCCESS = "success"
    ABSTAINED = "abstained"
    FAILED = "failed"


def result(status=Status.SUCCESS):
    success = status == Status.SUCCESS
    return SimpleNamespace(
        request_id=str(uuid4()),
        status=status,
        answer="Restrict who can view posts [S1]." if success else "internal text",
        sources=[SimpleNamespace(
            citation_id="S1", document_title="Cyber Safety Guide",
            section_title="Privacy", page_numbers=[35, 36],
            source_url="https://example.org/guide.pdf",
        )] if success else [],
        generation=SimpleNamespace(cited_ids=["S1"] if success else []),
    )


class TestRAGAPIIntegration(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.events = []
        self.adapters = []
        self.auth_service = Mock(spec=AuthService)
        self.auth_service.authenticate.return_value = PublicUser(
            id=uuid4(), email="test@example.com", full_name="Synthetic", role="user", is_active=True,
        )
        self.stack.enter_context(patch.dict(app.dependency_overrides, {
            get_auth_service: lambda: self.auth_service,
        }))

        self.owner = RAGResources(
            embedder=Mock(name="embedder"),
            reranker=Mock(name="reranker"),
            reranker_model="test-reranker",
            generation_config=Mock(name="generation_config"),
            providers={"test": Mock(name="provider")},
            guardrails=Mock(name="guardrails"),
        )
        config = SimpleNamespace(
            enable_reranking=True, reranker_model="test-reranker",
        )
        settings = SimpleNamespace(APP_ENV="development")

        def replace(name, **kwargs):
            return self.stack.enter_context(patch(name, **kwargs))

        replace("app.core.config.settings", new=settings)
        replace("app.core.lifespan.settings", new=settings)
        replace("app.core.lifespan.verify_database")
        replace("app.core.lifespan.verify_redis")
        replace("app.core.lifespan.load_scope", return_value=SCOPE)
        self.startup_snapshot = replace("app.core.lifespan.verify_snapshot")
        replace("app.core.lifespan.build_retrieval_config", return_value=config)
        replace("app.services.rag.rag_service.build_retrieval_config", return_value=config)
        replace("app.core.lifespan.close_redis",
                side_effect=lambda: self.events.append("redis_close"))
        self.dispose = replace("app.core.lifespan.engine.dispose",
                               side_effect=lambda: self.events.append("db_close"))
        replace("app.api.routes.health.verify_database")
        self.redis_health = replace("app.api.routes.health.verify_redis")
        replace("app.api.routes.health.verify_snapshot")

        @asynccontextmanager
        async def fake_owner(retrieval_config):
            self.events.append("owner_open")
            try:
                yield self.owner
            finally:
                await self.owner.stop_accepting()
                self.events.append("owner_close")

        replace("app.core.lifespan.open_rag_resources", new=fake_owner)

        # Only composition collaborators are mocked. In particular, do NOT
        # patch open_rag_service, RAGService.run or RAGResources.lease here.
        def make_adapter(name):
            def create(*args, **kwargs):
                self.events.append(name + "_open")
                adapter = Mock(name=name)

                async def close():
                    # The slot must remain occupied until adapters finish.
                    self.assertTrue(self.owner._lock.locked())
                    self.events.append(name + "_close")

                adapter.close = AsyncMock(side_effect=close)
                self.adapters.append(adapter)
                return adapter
            return create

        prefix = "app.services.retrieval.retrieval_adapters."
        self.embedding = replace(prefix + "AsyncEmbeddingAdapter",
                                 side_effect=make_adapter("embedding"))
        self.dense = replace(prefix + "AsyncDenseSearchAdapter",
                             side_effect=make_adapter("dense"))
        self.reranking = replace(prefix + "AsyncRerankingAdapter",
                                 side_effect=make_adapter("reranking"))
        replace("app.services.retrieval.retrieval_orchestrator.RetrievalOrchestrator")
        replace("app.services.generation.context_builder.ContextBuilder")
        replace("app.services.generation.llm_orchestrator.LLMOrchestrator")

        self.run = AsyncMock(side_effect=lambda request: result())
        self.pipeline = replace(
            "app.services.rag.rag_pipeline.RAGPipeline",
            side_effect=lambda **kwargs: SimpleNamespace(run=self.run),
        )

    def assert_error(self, response, status_code, error_code):
        self.assertEqual(response.status_code, status_code, response.text)
        self.assertEqual(response.json()["error_code"], error_code)
        self.assertEqual(response.json()["request_id"], response.headers["X-Request-ID"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertGreaterEqual(float(response.headers["X-Process-Time-Ms"]), 0)

    def assert_drained(self):
        self.assertFalse(self.owner._lock.locked())
        for adapter in self.adapters:
            adapter.close.assert_awaited_once()

    def test_lifecycle_success_and_request_isolation(self):
        with TestClient(app, headers={"Authorization": "Bearer synthetic-token"}) as client:
            self.startup_snapshot.assert_called_once()
            self.assertIs(app.state.rag_resources, self.owner)
            self.assertEqual(app.state.rag_scope, SCOPE)
            first = client.post(PATH, json=QUESTION)
            second = client.post(PATH, json=QUESTION)
            for response in (first, second):
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "success")
                self.assertEqual(response.json()["sources"][0]["citation_id"], "S1")
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertNotEqual(first.headers["X-Request-ID"], second.headers["X-Request-ID"])
            self.assertNotEqual(first.json()["request_id"], second.json()["request_id"])
            self.assertEqual(self.pipeline.call_count, 2)
            self.assertEqual(self.auth_service.authenticate.call_count, 2)
            self.assertEqual(len(self.adapters), 6)
            self.assert_drained()
            self.dispose.assert_not_called()
            self.owner.embedder.close.assert_not_called()
            self.assertEqual(self.events, ["owner_open"] + [
                "embedding_open", "dense_open", "reranking_open",
                "reranking_close", "dense_close", "embedding_close",
            ] * 2)
        self.assertIsNone(app.state.rag_resources)
        self.assertFalse(self.owner.is_accepting)
        self.assertEqual(self.events[-3:], ["owner_close", "redis_close", "db_close"])

    def test_validation_never_opens_a_service(self):
        with TestClient(app, headers={"Authorization": "Bearer synthetic-token"}) as client:
            for payload in ({}, {"query": ""}, {"query": 123}, {"query": "x" * 501}):
                self.assert_error(client.post(PATH, json=payload), 422, "validation_error")
            self.embedding.assert_not_called()
            self.pipeline.assert_not_called()
            self.run.assert_not_awaited()
            self.assert_drained()

    def test_abstention_drains_adapters(self):
        self.run.side_effect = None
        self.run.return_value = result(Status.ABSTAINED)
        with TestClient(app, headers={"Authorization": "Bearer synthetic-token"}) as client:
            response = client.post(PATH, json=QUESTION)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "abstained")
            self.assertEqual(response.json()["sources"], [])
            self.assertNotIn("internal text", response.text)
            self.assert_drained()

    def test_failed_generation_recovers_on_next_request(self):
        self.run.side_effect = [result(Status.FAILED), result()]
        with TestClient(app, headers={"Authorization": "Bearer synthetic-token"}) as client:
            self.assert_error(client.post(PATH, json=QUESTION), 503, "service_unavailable")
            self.assert_drained()
            self.assertEqual(client.post(PATH, json=QUESTION).status_code, 200)
            self.assert_drained()

    def test_timeout_releases_slot(self):
        self.run.side_effect = [TimeoutError("private detail"), result()]
        with TestClient(app, headers={"Authorization": "Bearer synthetic-token"}) as client:
            response = client.post(PATH, json=QUESTION)
            self.assert_error(response, 503, "service_unavailable")
            self.assertNotIn("private detail", response.text)
            self.assert_drained()
            self.assertEqual(client.post(PATH, json=QUESTION).status_code, 200)
            self.assert_drained()

    def test_partial_construction_failure_releases_slot(self):
        create_dense = self.dense.side_effect
        self.dense.side_effect = RuntimeError("private initialization detail")
        with TestClient(app, headers={"Authorization": "Bearer synthetic-token"}) as client:
            response = client.post(PATH, json=QUESTION)
            self.assert_error(response, 500, "internal_server_error")
            self.assertNotIn("private initialization detail", response.text)
            self.assertEqual(self.events, ["owner_open", "embedding_open", "embedding_close"])
            self.assert_drained()
            self.dense.side_effect = create_dense
            self.assertEqual(client.post(PATH, json=QUESTION).status_code, 200)
            self.assert_drained()

    def test_invalid_citations_release_slot(self):
        bad = result()
        bad.generation.cited_ids = ["S99"]
        self.run.side_effect = [bad, result()]
        with TestClient(app, headers={"Authorization": "Bearer synthetic-token"}) as client:
            self.assert_error(client.post(PATH, json=QUESTION), 500, "internal_server_error")
            self.assert_drained()
            self.assertEqual(client.post(PATH, json=QUESTION).status_code, 200)
            self.assert_drained()

    def test_redis_degraded_does_not_disable_uncached_rag(self):
        self.redis_health.side_effect = RedisError("offline")
        with TestClient(app, headers={"Authorization": "Bearer synthetic-token"}) as client:
            self.assertEqual(client.get("/health/ready").json()["status"], "degraded")
            self.assertEqual(client.post(PATH, json=QUESTION).status_code, 200)
            self.assert_drained()

    def test_real_lease_contention_and_recovery(self):
        original_lease = RAGResources.lease

        @asynccontextmanager
        async def short_lease(owner, timeout_seconds=30.0):
            # Use real lock and timeout logic; only shorten the test duration.
            async with original_lease(owner, timeout_seconds=0.05):
                yield owner

        async def exercise():
            entered = asyncio.Event()
            release = asyncio.Event()

            async def blocked_run(request):
                entered.set()
                await release.wait()
                return result()

            self.run.side_effect = blocked_run
            async with AsyncClient(transport=ASGITransport(app=app),
                                   base_url="http://testserver",
                                   headers={"Authorization": "Bearer synthetic-token"}) as http:
                first = asyncio.create_task(http.post(PATH, json=QUESTION))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=5)
                    # Health checks bypass the single inference slot.
                    ready = await asyncio.wait_for(http.get("/health/ready"), timeout=5)
                    self.assertEqual(ready.json()["status"], "ready")
                    busy = await asyncio.wait_for(http.post(PATH, json=QUESTION), timeout=5)
                    self.assert_error(busy, 503, "service_unavailable")
                    self.assertEqual(busy.headers["Retry-After"], "5")
                    self.assertEqual(self.pipeline.call_count, 1)
                finally:
                    release.set()
                    completed = await asyncio.wait_for(first, timeout=5)
                self.assertEqual(completed.status_code, 200)
                self.assert_drained()
                self.run.side_effect = lambda request: result()
                self.assertEqual((await http.post(PATH, json=QUESTION)).status_code, 200)
                self.assert_drained()

        with patch.object(RAGResources, "lease", new=short_lease):
            with TestClient(app, headers={"Authorization": "Bearer synthetic-token"}) as client:
                client.portal.call(exercise)


    def test_no_auth_never_constructs_pipeline_or_adapters(self):
        with TestClient(app) as client:
            self.assert_error(client.post(PATH, json=QUESTION), 401, "unauthorized")
            self.embedding.assert_not_called()
            self.pipeline.assert_not_called()
            self.run.assert_not_awaited()
            self.auth_service.authenticate.assert_not_called()
            self.assert_drained()
            self.assertEqual(client.get("/health/live").status_code, 200)
            self.assertEqual(client.get("/health/ready").status_code, 200)

    def test_revocation_between_requests_is_observed(self):
        with TestClient(app, headers={"Authorization": "Bearer synthetic-token"}) as client:
            self.assertEqual(client.post(PATH, json=QUESTION).status_code, 200)
            self.auth_service.authenticate.side_effect = InvalidCredentials("revoked")
            self.assert_error(client.post(PATH, json=QUESTION), 401, "unauthorized")
            self.assertEqual(self.pipeline.call_count, 1)
            self.assertEqual(self.run.await_count, 1)
            self.assertEqual(self.auth_service.authenticate.call_count, 2)
            self.assert_drained()


if __name__ == "__main__":
    unittest.main()
