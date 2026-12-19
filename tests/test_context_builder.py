import json
import unittest

from app.services.retrieval.retrieval_schemas import (
    RetrievalResponse,
    RetrievedChunk,
    RetrievalDiagnostics,
    RetrievalStrategy,
)

from app.services.generation.context_schemas import (
    ContextConfig,
)

from app.services.generation.context_builder import (
    ContextBuilder,
)

from app.services.generation.citation_validator import (
    CitationValidator,
)


def make_retrieval(chunks):

    return RetrievalResponse(
        request_id="test-request",
        query="How to stay safe online?",
        strategy=RetrievalStrategy.DENSE,
        embedding_model="gemini-embedding-2",
        chunks=chunks,
        diagnostics=RetrievalDiagnostics(),
    )


def make_chunk(
    key,
    content,
    rank,
):

    return RetrievedChunk(
        chunk_key=key,
        content=content,
        document_title="Example Cyber Safety",
        source_url="https://example.org/document.pdf",
        original_rank=rank,
        final_rank=rank,
        page_start=1,
        page_end=2,
    )


class TestContextBuilder(unittest.TestCase):

    def setUp(self):

        self.builder = ContextBuilder()

        self.validator = CitationValidator()

        self.chunks = [
            make_chunk(
                "chunk-1",
                "Verify suspicious email senders.",
                1,
            ),
            make_chunk(
                "chunk-2",
                "Use multi-factor authentication.",
                2,
            ),
        ]

    def test_context_creation(self):

        result = self.builder.build(
            make_retrieval(self.chunks)
        )

        self.assertEqual(
            len(result.passages),
            2,
        )

        self.assertEqual(
            list(result.sources),
            ["S1", "S2"],
        )

    def test_duplicate_content_removed(self):

        duplicate = make_chunk(
            "chunk-3",
            self.chunks[0].content,
            3,
        )

        result = self.builder.build(
            make_retrieval(
                self.chunks + [duplicate]
            )
        )

        self.assertEqual(
            len(result.passages),
            2,
        )

        self.assertEqual(
            result.diagnostics.duplicate_chunk_count,
            1,
        )

    def test_character_budget(self):

        builder = ContextBuilder(
            ContextConfig(
                max_context_characters=200
            )
        )

        oversized = make_chunk(
            "large-chunk",
            "x" * 1000,
            1,
        )

        result = builder.build(
            make_retrieval([
                oversized,
            ])
        )

        self.assertLessEqual(
            len(result.context_json),
            200,
        )

        self.assertEqual(
            result.diagnostics.omitted_chunk_count,
            1,
        )

    def test_citation_mapping(self):

        result = self.builder.build(
            make_retrieval(self.chunks)
        )

        self.assertEqual(
            result.sources["S1"].chunk_key,
            "chunk-1",
        )

        self.assertEqual(
            result.sources["S1"].page_numbers,
            [1, 2],
        )

    def test_context_serialization(self):

        result = self.builder.build(
            make_retrieval(self.chunks)
        )

        data = json.loads(
            result.context_json
        )

        self.assertEqual(
            data[0]["citation_id"],
            "S1",
        )

    def test_empty_retrieval(self):

        result = self.builder.build(
            make_retrieval([])
        )

        self.assertEqual(
            result.context_json,
            "[]",
        )

        self.assertEqual(
            result.sources,
            {},
        )

    def test_valid_citations(self):

        context = self.builder.build(
            make_retrieval(self.chunks)
        )

        result = self.validator.validate(
            "Verify senders. [S1, S2]",
            context,
        )

        self.assertTrue(
            result.valid
        )

    def test_unknown_citations(self):

        context = self.builder.build(
            make_retrieval(self.chunks)
        )

        result = self.validator.validate(
            "Verify senders. [S9]",
            context,
        )

        self.assertFalse(
            result.valid
        )

        self.assertEqual(
            result.unknown_ids,
            ["S9"],
        )

    def test_missing_citations(self):

        context = self.builder.build(
            make_retrieval(self.chunks)
        )

        result = self.validator.validate(
            "Verify senders.",
            context,
        )

        self.assertFalse(
            result.valid
        )

        self.assertTrue(
            result.missing_citations
        )

    def test_optional_citations(self):

        context = self.builder.build(
            make_retrieval([])
        )

        result = self.validator.validate(
            "Insufficient evidence.",
            context,
            require_citations=False,
        )

        self.assertTrue(
            result.valid
        )


if __name__ == "__main__":

    unittest.main()