"""Offline ingestion boundary tests. No PostgreSQL or Gemini calls."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from app.services.embeddings.gemini_embedder import DIMENSION
from scripts.generate_embeddings import RUN_NAME, generate, write_json, write_jsonl
from scripts.ingest_embeddings import load_inputs


class FakeEmbedder:
    def embed_documents(self, rows):
        return [[1.0] + [0.0] * (DIMENSION - 1) for _ in rows]


class IngestionInputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.previous_dir = Path.cwd()
        os.chdir(self.tmp.name)
        self.addCleanup(self.cleanup_directory)
        self.root = Path("data/processed/docling").resolve()
        self.catalog = Path("source_catalog.json").resolve()
        self.entries = []
        self.ready_dirs = []
        for name, count in [("a.pdf", 2), ("b.pdf", 3)]:
            raw = Path("data/raw") / name
            raw.parent.mkdir(parents=True, exist_ok=True)
            raw.write_bytes(f"%PDF synthetic fixture {name}".encode())
            sha = hashlib.sha256(raw.read_bytes()).hexdigest()
            full = self.root / sha / "mixed/full"
            ready = full / "chunking/hybrid-384/embedding-ready-v1"
            ready.mkdir(parents=True)
            write_json(full / "manifest.json", {
                "full_document": True, "status": "success",
                "source_sha256": sha, "source_file": name,
                "source_page_count": 4, "processed_pages": [1, 2, 3, 4],
            })
            rows = [{
                "chunk_index": i * 2, "content": f"Sample {i}",
                "section_title": "Safety", "page_start": i + 1,
                "page_end": i + 1, "token_count": 4,
                "pipeline_version": "hybrid-v1+retrieval-v1+review-v1",
                "metadata": {"source_file": name, "source_sha256": sha,
                             "page_numbers": [i + 1]},
            } for i in range(count)]
            write_jsonl(ready / "embedding_candidates.jsonl", rows)
            write_json(ready / "finalization_report.json", {
                "source_file": name, "source_sha256": sha,
                "remaining_flagged_chunks": 0,
                "publication_status": "not_published", "embedding_candidates": count,
                "token_budget": 384,
            })
            generate(ready, FakeEmbedder(), 2)
            self.ready_dirs.append(ready)
            self.entries.append({
                "source_file": name, "source_sha256": sha, "storage_key": raw.as_posix(),
                "source_name": "Example", "source_website_url": "https://example.org/",
                "title": name, "source_url": f"https://example.org/{name}",
                "page_count": 4, "expected_chunks": count,
                "language": "en", "jurisdiction": "IN", "publication_date": None,
            })
        write_json(self.catalog, {"documents": self.entries})

    def cleanup_directory(self):
        os.chdir(self.previous_dir)
        self.tmp.cleanup()

    def load(self):
        return load_inputs(self.root, self.catalog)

    def test_complete_two_document_import(self):
        items = self.load()
        self.assertEqual([len(i["rows"]) for i in items], [2, 3])
        self.assertEqual([r["chunk_index"] for r in items[1]["rows"]], [0, 2, 4])

    def test_modified_raw_pdf_rejected(self):
        Path(self.entries[0]["storage_key"]).write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "Raw PDF SHA-256 mismatch"):
            self.load()

    def test_tampered_vectors_rejected(self):
        path = self.ready_dirs[0] / "embeddings" / RUN_NAME / "embeddings.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        rows[0]["embedding"][1] = 0.2
        write_jsonl(path, rows)
        with self.assertRaisesRegex(ValueError, "embedding run mismatch"):
            self.load()

    def test_partial_extraction_rejected(self):
        path = self.ready_dirs[0].parent.parent.parent / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["full_document"] = False
        write_json(path, manifest)
        with self.assertRaisesRegex(ValueError, "full extraction"):
            self.load()

    def test_incomplete_report_rejected(self):
        path = self.ready_dirs[0] / "embeddings" / RUN_NAME / "embedding_report.json"
        report = json.loads(path.read_text())
        report["status"] = "partial"
        write_json(path, report)
        with self.assertRaisesRegex(ValueError, "embedding run mismatch"):
            self.load()


if __name__ == "__main__":
    unittest.main()
