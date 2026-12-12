"""Offline tests: no API key or paid calls required."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from app.services.embeddings.gemini_embedder import (
    DIMENSION, MODEL, GeminiEmbedder, document_input, query_input, validate_vector,
)
from scripts.generate_embeddings import RUN_NAME, generate, read_jsonl, write_json, write_jsonl

UNIT_VECTOR = [1.0] + [0.0] * (DIMENSION - 1)


class FakeEmbedder:
    def __init__(self, fail_after=None):
        self.calls = 0
        self.fail_after = fail_after

    def embed_documents(self, rows):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise RuntimeError("Simulated interruption")
        return [UNIT_VECTOR.copy() for _ in rows]


def fixture(path):
    path.mkdir(parents=True)
    rows = [{
        "chunk_index": i,
        "content": f"Fraud awareness example {i}",
        "section_title": "Awareness",
        "page_start": i + 1,
        "page_end": i + 1,
        "token_count": 8,
        "pipeline_version": "hybrid-v1+retrieval-v1+review-v1",
        "metadata": {"source_file": "example.pdf", "source_sha256": "a" * 64,
                     "page_numbers": [i + 1]},
    } for i in [0, 2, 4]]
    write_jsonl(path / "embedding_candidates.jsonl", rows)
    write_json(path / "finalization_report.json", {
        "source_file": "example.pdf", "source_sha256": "a" * 64,
        "remaining_flagged_chunks": 0, "publication_status": "not_published",
        "embedding_candidates": 3, "token_budget": 384,
    })
    return rows


class EmbeddingTests(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(document_input("body", "heading"), "title: heading | text: body")
        self.assertEqual(document_input("body"), "title: none | text: body")
        self.assertEqual(query_input(" question "), "task: question answering | query: question")
        with self.assertRaises(ValueError):
            query_input(" ")

    def test_vector_validation(self):
        self.assertEqual(validate_vector(UNIT_VECTOR), UNIT_VECTOR)
        for bad in ([1.0], [0.0] * DIMENSION, [float("nan")] * DIMENSION,
                    [True] + [0.0] * (DIMENSION - 1), [2.0] * DIMENSION):
            with self.subTest(bad=bad[:1]), self.assertRaises(ValueError):
                validate_vector(bad)

    def test_separate_content_and_count(self):
        # Construct provider without importing or contacting the live SDK.
        e = GeminiEmbedder.__new__(GeminiEmbedder)
        e.types = SimpleNamespace(
            Content=lambda **kw: SimpleNamespace(**kw),
            Part=SimpleNamespace(from_text=lambda **kw: SimpleNamespace(**kw)),
            EmbedContentConfig=lambda **kw: kw,
        )
        e.minimum_interval = 0
        e.next_request = 0
        e.api_error = RuntimeError
        e.network_errors = (TimeoutError,)
        captured = {}
        def embed_content(**kw):
            captured.update(kw)
            return SimpleNamespace(embeddings=[
                SimpleNamespace(values=UNIT_VECTOR),
                SimpleNamespace(values=UNIT_VECTOR),
            ])
        e.client = SimpleNamespace(models=SimpleNamespace(embed_content=embed_content))
        self.assertEqual(len(e._embed(["first", "second"])), 2)
        self.assertEqual(captured["model"], MODEL)
        self.assertEqual(captured["config"]["output_dimensionality"], DIMENSION)
        self.assertEqual([c.parts[0].text for c in captured["contents"]], ["first", "second"])
        with self.assertRaises(ValueError):
            e._embed(["only one"])  # simulated response count mismatch

    def test_resume_and_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            ready = Path(tmp) / "embedding-ready-v1"
            originals = fixture(ready)
            out = ready / "embeddings" / RUN_NAME
            with self.assertRaisesRegex(RuntimeError, "interruption"):
                generate(ready, FakeEmbedder(fail_after=1), 2)
            self.assertEqual(len(read_jsonl(out / "embeddings.jsonl")), 2)
            self.assertFalse((out / "embedding_report.json").exists())

            fake = FakeEmbedder()
            report = generate(ready, fake, 2)
            self.assertEqual(report["generated_vectors"], 3)
            self.assertEqual(report["resumed_vectors"], 2)
            self.assertEqual(fake.calls, 1)
            for original, embedded in zip(originals, read_jsonl(out / "embeddings.jsonl")):
                self.assertEqual(original["content"], embedded["content"])
                self.assertEqual(original["chunk_index"], embedded["chunk_index"])
                self.assertEqual(embedded["embedding_model"], MODEL)

            fake = FakeEmbedder()
            generate(ready, fake, 2)
            self.assertEqual(fake.calls, 0)

            originals[0]["content"] += " changed"
            write_jsonl(ready / "embedding_candidates.jsonl", originals)
            with self.assertRaisesRegex(ValueError, "changed"):
                generate(ready, fake, 2)

    def test_retry(self):
        e = GeminiEmbedder.__new__(GeminiEmbedder)
        e.types = SimpleNamespace(
            Content=lambda **kw: kw,
            Part=SimpleNamespace(from_text=lambda **kw: kw),
            EmbedContentConfig=lambda **kw: kw,
        )
        e.minimum_interval = 0
        e.next_request = 0
        class APIError(Exception):
            def __init__(self, code):
                self.code = code
        e.api_error = APIError
        e.network_errors = (TimeoutError,)
        calls = []
        def embed_content(**kw):
            calls.append(kw)
            if len(calls) == 1:
                raise APIError(429)
            return SimpleNamespace(embeddings=[SimpleNamespace(values=UNIT_VECTOR)])
        e.client = SimpleNamespace(models=SimpleNamespace(embed_content=embed_content))
        with patch("app.services.embeddings.gemini_embedder.time.sleep"):
            self.assertEqual(e.embed_query("test"), UNIT_VECTOR)
        self.assertEqual(len(calls), 2)
        e.client.models.embed_content = lambda **kw: (_ for _ in ()).throw(APIError(401))
        with self.assertRaisesRegex(RuntimeError, "401"):
            e.embed_query("test")


if __name__ == "__main__":
    unittest.main()
