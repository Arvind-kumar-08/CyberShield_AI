import unittest

from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

from uuid import uuid4

from pydantic import ValidationError

from app.services.generation.context_schemas import (
    CitationSource,
)

from app.services.generation.generation_schemas import (
    GenerationResponse,
    GenerationStatus,
)

from app.services.rag.rag_schemas import (
    RAGRequest,
)

from app.services.rag.rag_pipeline import (
    RAGPipeline,
)


class TestRAGPipeline(
    unittest.IsolatedAsyncioTestCase
):

    def setUp(self):

        self.request_id = str(uuid4())

        self.retrieval = SimpleNamespace(
            retrieve=AsyncMock()
        )

        self.context_builder = SimpleNamespace(
            build=Mock()
        )

        self.generation = SimpleNamespace(
            generate=AsyncMock()
        )

        self.pipeline = RAGPipeline(

            retrieval_orchestrator=(
                self.retrieval
            ),

            context_builder=(
                self.context_builder
            ),

            llm_orchestrator=(
                self.generation
            ),
        )

        self.source = CitationSource(

            citation_id="S1",

            chunk_key="test-document:0",

            document_title="Test Cyber Safety Guide",

            section_title="Phishing Awareness",

            source_url="https://example.com/guide",

            page_numbers=[7],

            retrieval_rank=1,
        )

        self.retrieval_response = SimpleNamespace(

            request_id=self.request_id,

            chunks=[
                SimpleNamespace(
                    content="Verify suspicious emails."
                ),
            ],

            strategy=SimpleNamespace(
                value="dense_reranked"
            ),

            diagnostics=Mock(),
        )

        self.retrieval_response.diagnostics.model_dump.return_value = {
            "retrieval_latency_ms": 100
        }

        self.context = SimpleNamespace(

            request_id=self.request_id,

            query="How can I identify phishing?",

            passages=[
                SimpleNamespace(
                    citation_id="S1"
                ),
            ],

            sources={
                "S1": self.source,
            },

            diagnostics=Mock(),
        )

        self.context.diagnostics.model_dump.return_value = {
            "passage_count": 1
        }

        self.retrieval.retrieve.return_value = (
            self.retrieval_response
        )

        self.context_builder.build.return_value = (
            self.context
        )

        self.generation.generate.return_value = (
            GenerationResponse(

                request_id=self.request_id,

                status=GenerationStatus.SUCCESS,

                answer=(
                    "Verify suspicious emails [S1]."
                ),

                cited_ids=["S1"],
            )
        )

    async def test_successful_pipeline(self):

        response = await self.pipeline.run(
            RAGRequest(
                query="How can I identify phishing?"
            )
        )

        self.assertEqual(
            response.status,
            GenerationStatus.SUCCESS,
        )

        self.assertEqual(
            response.request_id,
            self.request_id,
        )

        self.assertEqual(
            len(response.sources),
            1,
        )

    async def test_source_mapping(self):

        response = await self.pipeline.run(
            RAGRequest(
                query="Phishing prevention"
            )
        )

        self.assertEqual(
            response.sources[0].citation_id,
            "S1",
        )

        self.assertEqual(
            response.sources[0].page_numbers,
            [7],
        )

    async def test_pipeline_call_order(self):

        await self.pipeline.run(
            RAGRequest(
                query="Phishing prevention"
            )
        )

        self.retrieval.retrieve.assert_awaited_once()

        self.context_builder.build.assert_called_once_with(
            self.retrieval_response
        )

        self.generation.generate.assert_awaited_once_with(
            self.context
        )

    async def test_abstention(self):

        self.generation.generate.return_value = (
            GenerationResponse(

                request_id=self.request_id,

                status=GenerationStatus.ABSTAINED,

                answer="Insufficient evidence.",
            )
        )

        response = await self.pipeline.run(
            RAGRequest(
                query="Unsupported question"
            )
        )

        self.assertEqual(
            response.status,
            GenerationStatus.ABSTAINED,
        )

        self.assertEqual(
            response.sources,
            [],
        )

    async def test_generation_failure(self):

        self.generation.generate.return_value = (
            GenerationResponse(

                request_id=self.request_id,

                status=GenerationStatus.FAILED,

                error_code="generation_timeout",
            )
        )

        response = await self.pipeline.run(
            RAGRequest(
                query="Phishing prevention"
            )
        )

        self.assertEqual(
            response.status,
            GenerationStatus.FAILED,
        )

        self.assertEqual(
            response.sources,
            [],
        )

    async def test_retrieval_failure_propagates(self):

        self.retrieval.retrieve.side_effect = (
            RuntimeError(
                "Database unavailable"
            )
        )

        with self.assertRaises(RuntimeError):

            await self.pipeline.run(
                RAGRequest(
                    query="Phishing prevention"
                )
            )

        self.generation.generate.assert_not_awaited()

    async def test_diagnostics(self):

        response = await self.pipeline.run(
            RAGRequest(
                query="Phishing prevention"
            )
        )

        diagnostics = response.diagnostics

        self.assertGreaterEqual(
            diagnostics.total_latency_ms,
            diagnostics.retrieval_latency_ms,
        )

        self.assertEqual(
            diagnostics.retrieved_chunk_count,
            1,
        )

        self.assertEqual(
            diagnostics.context_passage_count,
            1,
        )

        self.assertEqual(
            diagnostics.cited_source_count,
            1,
        )

    def test_empty_query_rejected(self):

        with self.assertRaises(
            ValidationError
        ):

            RAGRequest(
                query="   "
            )


if __name__ == "__main__":

    unittest.main()