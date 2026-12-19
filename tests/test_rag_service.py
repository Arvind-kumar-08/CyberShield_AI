import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

from app.services.rag.rag_schemas import RAGRequest
from app.services.rag.rag_service import (
    CorpusState,
    RAGService,
    RAGServiceOptions,
)


class TestRAGServiceOptions(unittest.TestCase):

    def test_defaults_keep_caching_disabled(self):
        options = RAGServiceOptions()
        self.assertFalse(options.cache_embeddings)
        self.assertFalse(options.cache_retrieval)
        self.assertFalse(options.cache_answers)
        self.assertFalse(options.published)

    def test_invalid_timeout_rejected(self):
        for invalid in (0, -1, 121, float("nan")):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    RAGServiceOptions(retrieval_timeout=invalid)

    def test_published_rejects_snapshot_caches(self):
        for flag in ("cache_retrieval", "cache_answers"):
            with self.subTest(flag=flag):
                with self.assertRaises(ValueError):
                    RAGServiceOptions(published=True, **{flag: True})

    def test_empty_cache_epoch_rejected(self):
        with self.assertRaises(ValueError):
            RAGServiceOptions(cache_epoch=" ")


class TestRAGService(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.request = RAGRequest(query="What is cyberbullying?")
        self.pipeline = SimpleNamespace(
            run=AsyncMock(),
            run_with_trace=AsyncMock(),
        )
        self.version_id = UUID("a987a976-de85-4c1c-9de8-4267ee750001")
        self.metadata = ("a" * 64, 139)
        self.service = RAGService(
            pipeline=self.pipeline,
            retrieval_config=None,
            generation_config=None,
            corpus=CorpusState(scope={self.version_id: self.metadata}),
        )

    async def test_run_delegates_to_existing_pipeline(self):
        response = object()
        self.pipeline.run.return_value = response

        actual = await self.service.run(self.request)

        self.assertIs(actual, response)
        self.pipeline.run.assert_awaited_once_with(self.request)
        self.pipeline.run_with_trace.assert_not_awaited()

    async def test_trace_contains_current_scope(self):
        trace = SimpleNamespace(corpus_scope=None)
        self.pipeline.run_with_trace.return_value = trace

        actual = await self.service.run_with_trace(self.request)

        self.assertIs(actual, trace)
        self.assertEqual(
            actual.corpus_scope,
            {str(self.version_id): self.metadata},
        )
        self.pipeline.run_with_trace.assert_awaited_once_with(self.request)
        self.pipeline.run.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
