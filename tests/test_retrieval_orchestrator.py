import asyncio
import unittest

from unittest.mock import AsyncMock

from app.services.retrieval.retrieval_config import (
    RetrievalConfig,
)

from app.services.retrieval.retrieval_schemas import (
    RetrievedChunk,
    RetrievalRequest,
    RetrievalStrategy,
    FallbackReason,
)

from app.services.retrieval.retrieval_orchestrator import (
    RetrievalOrchestrator,
    RerankerUnavailable,
)


def make_candidates():

    return [
        RetrievedChunk(
            chunk_key=f"chunk-{index}",
            content=f"Example content {index}",
            original_rank=index,
        )
        for index in range(1, 11)
    ]


def make_ranking(candidates):

    ordered = list(
        reversed(candidates)
    )

    ranking = [
        {"chunk_key": chunk.chunk_key}
        for chunk in ordered
    ]

    return {
        "full_ranking": ranking,
        "ranked_chunks": ranking[:5],
        "input_tokens": 2000,
        "output_tokens": 100,
    }


class TestRetrievalOrchestrator(
    unittest.IsolatedAsyncioTestCase
):

    def setUp(self):

        self.candidates = make_candidates()

        self.embedding = [1.0] + [0.0] * 767

        self.embed = AsyncMock(
            return_value=self.embedding
        )

        self.search = AsyncMock(
            return_value=self.candidates
        )

        self.rerank = AsyncMock(
            return_value=make_ranking(
                self.candidates
            )
        )

    def create_orchestrator(
        self,
        config=None,
    ):

        return RetrievalOrchestrator(
            embed_query=self.embed,
            dense_search=self.search,
            rerank=self.rerank,
            config=config or RetrievalConfig(),
        )

    async def test_successful_reranking(self):

        orchestrator = (
            self.create_orchestrator()
        )

        result = await orchestrator.retrieve(
            RetrievalRequest(
                query="Test query",
            )
        )

        self.assertEqual(
            result.strategy,
            RetrievalStrategy.DENSE_RERANKED,
        )

        self.assertEqual(
            len(result.chunks),
            5,
        )

        self.assertEqual(
            result.chunks[0].chunk_key,
            "chunk-10",
        )

        self.assertTrue(
            result.diagnostics.reranking_applied
        )

    async def test_disabled_reranking(self):

        config = RetrievalConfig(
            enable_reranking=False
        )

        orchestrator = (
            self.create_orchestrator(
                config
            )
        )

        result = await orchestrator.retrieve(
            RetrievalRequest(
                query="Test query",
            )
        )

        self.assertEqual(
            result.strategy,
            RetrievalStrategy.DENSE,
        )

        self.rerank.assert_not_awaited()

    async def test_timeout_fallback(self):

        async def slow_reranker(
            *args,
            **kwargs,
        ):

            await asyncio.sleep(0.1)

        self.rerank.side_effect = (
            slow_reranker
        )

        config = RetrievalConfig(
            reranking_timeout_seconds=0.01
        )

        orchestrator = (
            self.create_orchestrator(
                config
            )
        )

        result = await orchestrator.retrieve(
            RetrievalRequest(
                query="Test query",
            )
        )

        self.assertEqual(
            result.strategy,
            RetrievalStrategy.DENSE_FALLBACK,
        )

        self.assertEqual(
            result.diagnostics.fallback_reason,
            FallbackReason.RERANKER_TIMEOUT,
        )

        self.assertEqual(
            result.chunks[0].chunk_key,
            "chunk-1",
        )

    async def test_provider_failure_fallback(self):

        self.rerank.side_effect = (
            RerankerUnavailable(
                "Rate limit exceeded"
            )
        )

        orchestrator = (
            self.create_orchestrator()
        )

        result = await orchestrator.retrieve(
            RetrievalRequest(
                query="Test query",
            )
        )

        self.assertEqual(
            result.strategy,
            RetrievalStrategy.DENSE_FALLBACK,
        )

        self.assertEqual(
            result.diagnostics.fallback_reason,
            FallbackReason.RERANKER_UNAVAILABLE,
        )

    async def test_invalid_ranking_fallback(self):

        self.rerank.return_value = {
            "full_ranking": [
                {"chunk_key": "unknown-chunk"}
            ],
            "ranked_chunks": [
                {"chunk_key": "unknown-chunk"}
            ],
        }

        orchestrator = (
            self.create_orchestrator()
        )

        result = await orchestrator.retrieve(
            RetrievalRequest(
                query="Test query",
            )
        )

        self.assertEqual(
            result.diagnostics.fallback_reason,
            FallbackReason.INVALID_RANKING,
        )

        self.assertEqual(
            result.strategy,
            RetrievalStrategy.DENSE_FALLBACK,
        )

    async def test_empty_candidates(self):

        self.search.return_value = []

        orchestrator = (
            self.create_orchestrator()
        )

        result = await orchestrator.retrieve(
            RetrievalRequest(
                query="Test query",
            )
        )

        self.assertEqual(
            result.chunks,
            [],
        )

        self.rerank.assert_not_awaited()

    async def test_invalid_embedding(self):

        self.embed.return_value = [
            0.1,
            0.2,
        ]

        orchestrator = (
            self.create_orchestrator()
        )

        with self.assertRaises(ValueError):

            await orchestrator.retrieve(
                RetrievalRequest(
                    query="Test query",
                )
            )

        self.search.assert_not_awaited()

    async def test_database_failure_propagates(self):

        self.search.side_effect = (
            RuntimeError(
                "Database unavailable"
            )
        )

        orchestrator = (
            self.create_orchestrator()
        )

        with self.assertRaises(RuntimeError):

            await orchestrator.retrieve(
                RetrievalRequest(
                    query="Test query",
                )
            )

        self.rerank.assert_not_awaited()


if __name__ == "__main__":

    unittest.main()