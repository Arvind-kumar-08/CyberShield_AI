import contextlib
from dataclasses import replace
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.services.observability.logging_config import ObservabilityLoggingConfig
from app.services.observability.payload_sanitizer import (
    sanitize_text, WITHHELD, OMITTED,
)
from app.services.observability.structured_logger import ObservabilityLogger
from app.services.observability.telemetry_schemas import (
    HTTPRequestMetric, CacheObservation, RAGMetrics, GenerationAttemptMetric,
)


def metric():
    cache = CacheObservation(state="disabled")
    rag = RAGMetrics(
        rag_request_id=uuid4(), status="success",
        pipeline_ms=100.0, retrieval_ms=40.0, context_ms=1.0, generation_ms=59.0,
        retrieved_chunks=5, context_passages=5, cited_sources=1,
        retrieval_strategy="dense", reranking_attempted=False, reranking_applied=False,
        generation_fallback_used=False, generation_attempts=(
            GenerationAttemptMetric(provider="groq", model="openai/gpt-oss-120b",
                                    status="success", input_tokens=15, output_tokens=5),
        ), embedding_cache=cache, retrieval_cache=cache, answer_cache=cache,
    )
    return HTTPRequestMetric(
        http_request_id=uuid4(), started_at=datetime.now(timezone.utc),
        user_id=uuid4(), http_status=200, duration_ms=101.0, pipeline_state="returned", rag=rag,
    )


class TestConfig(unittest.TestCase):
    def test_default_disabled(self):
        c = ObservabilityLoggingConfig.from_env(app_env="local", environ={})
        self.assertFalse(c.enabled)
        self.assertFalse(c.payload_enabled)

    def test_explicit_local_flags(self):
        c = ObservabilityLoggingConfig.from_env(app_env="development", environ={
            "OBSERVABILITY_ENABLED": "true", "OBSERVABILITY_LOG_PAYLOADS": "1",
        })
        self.assertTrue(c.payload_enabled)

    def test_production_refuses_payload(self):
        with self.assertRaises(ValueError):
            ObservabilityLoggingConfig(enabled=True, payload_enabled=True, app_env="production")

    def test_payload_without_events_rejected(self):
        with self.assertRaises(ValueError):
            ObservabilityLoggingConfig(payload_enabled=True, app_env="local")

    def test_unknown_env_refuses_payload(self):
        with self.assertRaises(ValueError):
            ObservabilityLoggingConfig(enabled=True, payload_enabled=True)

    def test_invalid_bool(self):
        with self.assertRaises(ValueError):
            ObservabilityLoggingConfig.from_env(app_env="local", environ={"OBSERVABILITY_ENABLED": "maybe"})

    def test_invalid_rotation(self):
        with self.assertRaises(ValueError):
            ObservabilityLoggingConfig(backup_count=0)


class TestSanitizer(unittest.TestCase):
    def test_ordinary_question(self):
        result = sanitize_text("What is phishing?")
        self.assertEqual(result.text, "What is phishing?")
        self.assertFalse(result.redacted)

    def test_email_and_phone_and_url(self):
        raw = "Contact alice@example.com or +91 9876543210 at https://example.com/?x=private"
        r = sanitize_text(raw)
        for value in ("alice@example.com", "9876543210", "private"):
            self.assertNotIn(value, r.text)
        self.assertTrue(r.redacted)

    def test_credentials_withhold_entire_field(self):
        samples = [
            "My password is test-value", "password: test-value", "password = test-value",
            "api_key=shortsecret", "access token: abc", "Authorization: Bearer abcdefghijkl",
            "OTP: 123456", "Cookie: session=xyz", "secret is value",
            "-----BEGIN PRIVATE KEY-----", "eyJhbGciOiJIUzI1NiJ9.abc.def",
            "gsk_abcdefghijklmnopqrst", "ghp_abcdefghijklmnopqrst",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertEqual(sanitize_text(sample).text, WITHHELD)

    def test_fullwidth_and_invisible(self):
        r = sanitize_text("ｐａｓｓ\u200bｗｏｒｄ： abc")
        self.assertEqual(r.text, WITHHELD)

    def test_inspect_before_truncate(self):
        self.assertEqual(sanitize_text("x " * 1500 + "password=abc", max_chars=20).text, WITHHELD)

    def test_overlong_input_withheld(self):
        self.assertEqual(sanitize_text("a" * 24001).text, OMITTED)

    def test_truncation(self):
        r = sanitize_text("safe text " * 50, max_chars=10)
        self.assertEqual(len(r.text), 10)
        self.assertTrue(r.truncated)

    def test_null(self):
        self.assertIsNone(sanitize_text(None).text)

    def test_raw_body_type_rejected(self):
        with self.assertRaises(TypeError):
            sanitize_text({"password": "secret"})


class TestLogger(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "logs"
        self.config = ObservabilityLoggingConfig(enabled=True, payload_enabled=True,
                                                  app_env="local", log_dir=self.path)
        self.metric = metric()

    def payload(self, logger, query="Contact alice@example.com", answer="A safe answer"):
        return logger.write_rag_payload(
            http_request_id=self.metric.http_request_id,
            rag_request_id=self.metric.rag.rag_request_id,
            query=query, answer=answer,
        )

    def read(self, filename):
        return [json.loads(line) for line in (self.path / filename).read_text().splitlines()]

    def test_disabled_no_files(self):
        with ObservabilityLogger(replace(self.config, enabled=False, payload_enabled=False)) as logger:
            self.assertFalse(logger.write_http_metric(self.metric))
            self.assertFalse(self.payload(logger))
            self.assertEqual(logger.stats.disabled, 2)
        self.assertFalse(self.path.exists())

    def test_metadata_only_event(self):
        with ObservabilityLogger(self.config) as logger:
            self.assertTrue(logger.write_http_metric(self.metric))
            self.assertEqual(logger.stats.event_writes, 1)
        data = self.read("events.jsonl")[0]
        self.assertEqual(data["event"], "rag_http_completed")
        self.assertEqual(data["generation_usage"]["known_input_tokens"], 15)
        self.assertEqual(data["generation_usage"]["attempts_missing_total"], 1)
        self.assertNotIn("query", data)
        self.assertNotIn("answer", data)
        self.assertEqual(str(self.metric.http_request_id), data["http_request_id"])
        datetime.fromisoformat(data["timestamp"])

    def test_payload_is_separate_and_sanitized(self):
        with ObservabilityLogger(self.config) as logger:
            self.assertTrue(logger.write_http_metric(self.metric))
            self.assertTrue(self.payload(logger, answer="password: secret-value"))
            self.assertEqual(logger.stats.payload_writes, 1)
        event = self.read("events.jsonl")[0]
        data = self.read("payloads.jsonl")[0]
        self.assertEqual(event["http_request_id"], data["http_request_id"])
        self.assertNotIn("alice@example.com", data["query"])
        self.assertEqual(data["answer"], WITHHELD)
        self.assertTrue(data["query_redacted"])
        self.assertNotIn("secret-value", (self.path / "payloads.jsonl").read_text())

    def test_payload_off_events_on(self):
        with ObservabilityLogger(replace(self.config, payload_enabled=False)) as logger:
            self.assertTrue(logger.write_http_metric(self.metric))
            self.assertFalse(self.payload(logger))
        self.assertFalse((self.path / "payloads.jsonl").exists())

    def test_unvalidated_records_not_logged(self):
        with ObservabilityLogger(self.config) as logger:
            self.assertFalse(logger.write_http_metric({"query": "secret"}))
            bad_metric = self.metric.model_copy(update={"duration_ms": -1.0})
            self.assertFalse(logger.write_http_metric(bad_metric))
            self.assertEqual(logger.stats.dropped, 2)
        self.assertFalse(self.path.exists())

    def test_bad_request_id_not_logged(self):
        with ObservabilityLogger(self.config) as logger:
            self.assertFalse(logger.write_rag_payload(
                http_request_id="not a UUID", rag_request_id=uuid4(), query="hello", answer=None))
            self.assertEqual(logger.stats.dropped, 1)
        self.assertFalse(self.path.exists())

    def test_io_failure_isolated(self):
        self.path.write_text("not a directory")
        with ObservabilityLogger(self.config) as logger:
            self.assertFalse(logger.write_http_metric(self.metric))
            self.assertEqual(logger.stats.dropped, 1)

    def test_handler_failure_does_not_print_payload(self):
        with ObservabilityLogger(self.config) as logger, contextlib.redirect_stderr(io.StringIO()) as err:
            handler = logger._handler("payload")
            with patch.object(handler, "shouldRollover", side_effect=OSError("simulated failure")):
                self.assertFalse(self.payload(logger))
            self.assertEqual(logger.stats.dropped, 1)
            self.assertEqual(err.getvalue(), "")

    def test_one_line_json_and_unicode(self):
        with ObservabilityLogger(self.config) as logger:
            self.assertTrue(self.payload(logger, query="line 1\nline 2\r\nनमस्ते 🔒"))
        p = self.path / "payloads.jsonl"
        self.assertEqual(len(p.read_bytes().splitlines()), 1)
        self.assertIn("नमस्ते", self.read(p.name)[0]["query"])

    def test_rotation_bounded(self):
        config = replace(self.config, max_line_bytes=512, payload_max_bytes=1024, backup_count=2)
        with ObservabilityLogger(config) as logger:
            for i in range(40):
                self.assertTrue(self.payload(logger, query=f"Question {i}"))
        files = list(self.path.glob("payloads.jsonl*"))
        self.assertEqual(len(files), 3)
        self.assertTrue(all(p.stat().st_size <= 1025 for p in files))
        for p in files:
            for line in p.read_text().splitlines():
                self.assertEqual(json.loads(line)["event"], "rag_payload")

    def test_oversized_event_dropped(self):
        with ObservabilityLogger(replace(self.config, max_line_bytes=256)) as logger:
            self.assertFalse(logger.write_http_metric(self.metric))
            self.assertEqual(logger.stats.dropped, 1)
        self.assertFalse(self.path.exists())

    def test_close_idempotent_no_reopening(self):
        logger = ObservabilityLogger(self.config)
        logger.close()
        logger.close()
        self.assertFalse(logger.write_http_metric(self.metric))
        self.assertEqual(logger.stats.dropped, 1)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
