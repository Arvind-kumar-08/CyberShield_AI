import unittest
from enum import Enum
from types import SimpleNamespace

from pydantic import ValidationError

from app.schemas.rag import AskRequest, AskResponse, PublicCitation
from app.api.rag_mapper import (
    ABSTENTION_MESSAGE,
    InvalidRAGResult,
    RAGExecutionFailed,
    to_ask_response,
)


class Status(str, Enum):
    SUCCESS = "success"
    ABSTAINED = "abstained"
    FAILED = "failed"


def internal_result(status=Status.SUCCESS, url="https://example.org/guide.pdf"):
    # Boundary-test fixture matching the internal RAGResponse attributes.
    source = SimpleNamespace(
        citation_id="S1",
        document_title="Cyber Safety Guide",
        section_title="Privacy",
        page_numbers=[35, 36],
        source_url=url,
        chunk_key="internal-db-key",
        retrieval_rank=1,
        content="internal retrieved text",
    )
    success = status == Status.SUCCESS
    return SimpleNamespace(
        request_id="test-request-id",
        query="How do I stay safe online?",
        status=status,
        answer="Use privacy controls [S1]." if success else "Untrusted provider message",
        sources=[source] if success else [],
        generation=SimpleNamespace(
            cited_ids=["S1"] if success else [],
            provider="groq",
            error_code="private_error_code",
        ),
        diagnostics={"private": "diagnostics"},
    )


class TestAskRequest(unittest.TestCase):
    def test_trims_query(self):
        self.assertEqual(AskRequest(query="  What is phishing?  ").query, "What is phishing?")

    def test_empty_and_whitespace_rejected(self):
        for query in ("", "   ", "\n\t"):
            with self.subTest(query=query), self.assertRaises(ValidationError):
                AskRequest(query=query)

    def test_length_limits(self):
        self.assertEqual(len(AskRequest(query="x" * 500).query), 500)
        with self.assertRaises(ValidationError):
            AskRequest(query="x" * 501)

    def test_pipeline_controls_rejected(self):
        for name, value in (
            ("enable_reranking", False),
            ("model", "other"),
            ("cache_answers", True),
            ("top_k", 100),
        ):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                AskRequest(**{"query": "What is phishing?", name: value})

    def test_invalid_types_rejected(self):
        for query in (None, 123, ["question"], {"text": "question"}):
            with self.subTest(query=query), self.assertRaises(ValidationError):
                AskRequest(query=query)

    def test_null_character_rejected(self):
        with self.assertRaises(ValidationError):
            AskRequest(query="What\x00is phishing?")


class TestAskResponse(unittest.TestCase):
    def test_success_exposes_only_public_fields(self):
        response = to_ask_response(internal_result()).model_dump(mode="json")
        self.assertEqual(set(response), {"request_id", "status", "answer", "sources"})
        self.assertEqual(set(response["sources"][0]), {
            "citation_id", "document_title", "section_title", "page_numbers", "source_url",
        })
        self.assertEqual(response["sources"][0]["page_numbers"], [35, 36])
        self.assertEqual(response["status"], "success")
        self.assertEqual(response["sources"][0]["source_url"], "https://example.org/guide.pdf")

    def test_abstention_has_safe_message_and_no_sources(self):
        response = to_ask_response(internal_result(Status.ABSTAINED))
        self.assertEqual(response.status, "abstained")
        self.assertEqual(response.answer, ABSTENTION_MESSAGE)
        self.assertEqual(response.sources, [])

    def test_failed_result_not_exposed(self):
        with self.assertRaisesRegex(RAGExecutionFailed, "could not produce"):
            to_ask_response(internal_result(Status.FAILED))

    def test_mismatched_citation_rejected(self):
        result = internal_result()
        result.generation.cited_ids = ["S2"]
        with self.assertRaises(InvalidRAGResult):
            to_ask_response(result)

    def test_missing_citations_rejected(self):
        result = internal_result()
        result.sources = []
        with self.assertRaises(InvalidRAGResult):
            to_ask_response(result)

    def test_duplicate_citations_rejected(self):
        result = internal_result()
        result.sources.append(result.sources[0])
        with self.assertRaises(InvalidRAGResult):
            to_ask_response(result)

    def test_abstention_with_sources_rejected(self):
        result = internal_result(Status.ABSTAINED)
        result.sources = internal_result().sources
        with self.assertRaises(InvalidRAGResult):
            to_ask_response(result)

    def test_unsafe_urls_omitted(self):
        for url in ("file:///tmp/guide.pdf", "javascript:alert(1)",
                    "https://user:secret@example.org/guide.pdf", "not a URL", None):
            with self.subTest(url=url):
                response = to_ask_response(internal_result(url=url))
                self.assertIsNone(response.sources[0].source_url)

    def test_blank_answer_rejected(self):
        result = internal_result()
        result.answer = "   "
        with self.assertRaises(InvalidRAGResult):
            to_ask_response(result)

    def test_public_schema_enforces_status_source_relationship(self):
        citation = PublicCitation(citation_id="S1")
        for status, sources in (("success", []), ("abstained", [citation]), ("failed", [])):
            with self.subTest(status=status), self.assertRaises(ValidationError):
                AskResponse(request_id="id", status=status, answer="Answer", sources=sources)

    def test_schema_generation(self):
        request_schema = AskRequest.model_json_schema()
        self.assertEqual(request_schema["additionalProperties"], False)
        self.assertEqual(request_schema["properties"]["query"]["maxLength"], 500)
        self.assertEqual(set(AskResponse.model_json_schema()["properties"]),
                         {"request_id", "status", "answer", "sources"})


if __name__ == "__main__":
    unittest.main()
