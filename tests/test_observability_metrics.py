"""Offline contract and projection tests; no application I/O."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from enum import Enum
from types import SimpleNamespace
import unittest
from uuid import uuid4

from pydantic import ValidationError

from app.services.observability.metrics import capture_rag_metrics
from app.services.observability.telemetry_schemas import (
    CacheObservation, GenerationAttemptMetric, HTTPRequestMetric,
)


def attempt(status="success", input_tokens=10, output_tokens=4, total_tokens=17,
            **extra):
    return {
        "provider": "groq", "model": "openai/gpt-oss-120b",
        "status": status, "latency_ms": 80.0,
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens,
                  "total_tokens": total_tokens},
        **extra,
    }


def response():
    return {
        "request_id": str(uuid4()), "status": "success",
        "query": "SECRET QUESTION", "answer": "SECRET ANSWER",
        "sources": [{"content": "SECRET CHUNK"}],
        "diagnostics": {
            "total_latency_ms": 150.0, "retrieval_latency_ms": 60.0,
            "context_latency_ms": 10.0, "generation_latency_ms": 80.0,
            "retrieved_chunk_count": 5, "context_passage_count": 5,
            "cited_source_count": 2, "retrieval_strategy": "dense_reranked",
            "retrieval_diagnostics": {
                "cache_hit": False, "cache_lookup_ms": 0.0,
                "embedding_latency_ms": 20.0, "retrieval_latency_ms": 10.0,
                "reranking_latency_ms": 30.0, "reranking_attempted": True,
                "reranking_applied": True, "input_tokens": 300, "output_tokens": 20,
                "fallback_reason": None, "embedding": [0.1, 0.2],
            },
            "context_diagnostics": {"prompt": "SECRET PROMPT"},
        },
        "generation": {
            "provider": "groq", "model": "openai/gpt-oss-120b",
            "diagnostics": {
                "fallback_used": False, "fallback_level": 0, "cache_hit": False,
                "cache_lookup_ms": 0.0, "attempts": [attempt(raw_output="SECRET OUTPUT")],
            },
        },
    }


def service(**overrides):
    return SimpleNamespace(**{
        "embedding_cache": None, "retrieval_cache": None, "answer_cache": None,
        **overrides,
    })


def cached(hits, misses, **extra):
    return SimpleNamespace(stats=SimpleNamespace(
        hits=hits, misses=misses, **extra))


def as_attributes(value):
    if isinstance(value, dict):
        return SimpleNamespace(**{k: as_attributes(v) for k, v in value.items()})
    if isinstance(value, list):
        return [as_attributes(v) for v in value]
    return value


class TestObservation(unittest.TestCase):
    def test_projection_and_privacy(self):
        r = response()
        metrics = capture_rag_metrics(r, service())
        self.assertEqual(str(metrics.rag_request_id), r["request_id"])
        self.assertEqual(metrics.pipeline_ms, 150.0)
        self.assertEqual(metrics.dense_search_ms, 10.0)
        self.assertEqual(metrics.reranker_input_tokens, 300)
        data = metrics.model_dump_json()
        for secret in ("SECRET QUESTION", "SECRET ANSWER", "SECRET CHUNK",
                       "SECRET PROMPT", "SECRET OUTPUT"):
            self.assertNotIn(secret, data)
        for key in ("query", "answer", "sources", "raw_output", "embedding"):
            self.assertNotIn('"' + key + '"', data)

    def test_attribute_access_and_enums(self):
        class Status(str, Enum):
            SUCCESS = "success"
        r = as_attributes(response())
        r.status = Status.SUCCESS
        result = capture_rag_metrics(r, service())
        self.assertEqual(result.status, "success")

    def test_known_usage_and_provider_total_not_reconstructed(self):
        result = capture_rag_metrics(response(), service()).generation_usage()
        self.assertEqual(result.known_input_tokens, 10)
        self.assertEqual(result.known_output_tokens, 4)
        self.assertEqual(result.known_reported_total_tokens, 17)
        self.assertEqual(result.attempts_missing_total, 0)

    def test_failed_fallback_and_skipped_attempt_accounting(self):
        r = response()
        gd = r["generation"]["diagnostics"]
        gd["fallback_used"] = True
        gd["attempts"] = [
            attempt("failed", 5, None, None, error_code="generation_timeout"),
            attempt("skipped", None, None, None, error_code="provider_temporarily_blocked"),
            attempt("success", 10, 4, 14, provider="gemini", model="gemini-test"),
        ]
        result = capture_rag_metrics(r, service())
        u = result.generation_usage()
        self.assertEqual((u.attempted_routes, u.skipped_routes), (2, 1))
        self.assertEqual((u.known_input_tokens, u.known_output_tokens), (15, 4))
        self.assertEqual(u.attempts_missing_output, 1)
        self.assertEqual(u.attempts_missing_total, 1)
        self.assertEqual(result.generation_attempts[0].error_category, "timeout")
        self.assertTrue(result.generation_fallback_used)

    def test_unknown_usage_not_reported_as_complete_zero(self):
        r = response()
        r["generation"]["diagnostics"]["attempts"] = [attempt("failed", None, None, None)]
        summary = capture_rag_metrics(r, service()).generation_usage()
        self.assertEqual(summary.known_input_tokens, 0)
        self.assertEqual(summary.attempts_missing_input, 1)
        self.assertEqual(summary.attempts_missing_total, 1)

    def test_answer_hit_has_no_current_provider_calls(self):
        r = response()
        r["generation"]["diagnostics"].update(cache_hit=True, attempts=[], cache_lookup_ms=3.0)
        m = capture_rag_metrics(r, service(answer_cache=cached(1, 0)))
        self.assertEqual(m.answer_cache.state, "hit")
        self.assertEqual(m.answer_cache.lookup_ms, 3.0)
        self.assertEqual(m.generation_usage().attempted_routes, 0)
        self.assertEqual(m.generation_usage().attempts_missing_total, 0)
        self.assertEqual(m.answer_model, "openai/gpt-oss-120b")  # provenance only

    def test_retrieval_hit_skips_embedding_search_and_rerank(self):
        r = response()
        r["diagnostics"]["retrieval_diagnostics"].update(
            cache_hit=True, cache_lookup_ms=2.0,
            embedding_latency_ms=0.0, retrieval_latency_ms=0.0,
            reranking_attempted=False, reranking_applied=False,
            reranking_latency_ms=None, input_tokens=0, output_tokens=0,
        )
        m = capture_rag_metrics(r, service(
            retrieval_cache=cached(1, 0), embedding_cache=cached(0, 0)))
        self.assertEqual(m.retrieval_cache.state, "hit")
        self.assertEqual(m.embedding_cache.state, "not_used")
        self.assertIsNone(m.embedding_ms)
        self.assertIsNone(m.dense_search_ms)
        self.assertIsNone(m.reranking_ms)
        self.assertEqual(m.reranker_input_tokens, 0)

    def test_cache_error_and_miss_independently(self):
        m = capture_rag_metrics(response(), service(
            retrieval_cache=cached(0, 1, read_errors=1, write_errors=0)))
        self.assertEqual(m.retrieval_cache.state, "miss")
        self.assertEqual(m.retrieval_cache.read_errors, 1)
        self.assertEqual(m.answer_cache.state, "disabled")
        self.assertIsNone(m.answer_cache.hits)

    def test_absent_cache_attributes_unknown(self):
        m = capture_rag_metrics(response(), SimpleNamespace())
        self.assertEqual(m.embedding_cache.state, "unknown")
        self.assertIsNone(m.embedding_cache.misses)

    def test_legacy_reranker_zero_is_unknown_when_attempted(self):
        r = response()
        r["diagnostics"]["retrieval_diagnostics"].update(
            input_tokens=0, output_tokens=0, reranking_applied=False,
            fallback_reason="reranker_timeout")
        m = capture_rag_metrics(r, service())
        self.assertIsNone(m.reranker_input_tokens)
        self.assertEqual(m.reranking_fallback, "timeout")

    def test_unknown_error_normalized_without_raw_detail(self):
        r = response()
        r["generation"]["error_code"] = "PROVIDER SECRET EXCEPTION"
        r["generation"]["diagnostics"]["attempts"][0]["error_code"] = "TOKEN SECRET"
        m = capture_rag_metrics(r, service())
        self.assertEqual(m.error_category, "other")
        self.assertEqual(m.generation_attempts[0].error_category, "other")
        self.assertNotIn("SECRET", m.model_dump_json())

    def test_abstention_without_provider_calls(self):
        r = response()
        r["status"] = "abstained"
        r["generation"].update(provider=None, model=None)
        r["generation"]["diagnostics"]["attempts"] = []
        m = capture_rag_metrics(r, service())
        self.assertEqual(m.status, "abstained")
        self.assertEqual(m.generation_usage().attempted_routes, 0)

    def test_missing_diagnostics_fail_validation(self):
        with self.assertRaises(ValueError):
            capture_rag_metrics({"status": "failed"}, service())

    def test_nan_negative_and_boolean_numbers_rejected(self):
        for value in (float("nan"), float("inf"), -1, True):
            with self.subTest(value=value):
                r = response()
                r["diagnostics"]["total_latency_ms"] = value
                with self.assertRaises(ValidationError):
                    capture_rag_metrics(r, service())

    def test_inconsistent_cache_and_skipped_usage_rejected(self):
        with self.assertRaises(ValidationError):
            CacheObservation(state="hit", hits=0, misses=1)
        with self.assertRaises(ValidationError):
            GenerationAttemptMetric(provider="groq", status="skipped", input_tokens=1)
        with self.assertRaises(ValidationError):
            capture_rag_metrics(response(), service(answer_cache=cached(1, 0)))


class TestHTTPEnvelope(unittest.TestCase):
    def base(self):
        return {
            "http_request_id": uuid4(), "started_at": datetime.now(timezone(timedelta(hours=5, minutes=30))),
            "duration_ms": 2.0, "pipeline_state": "not_started", "http_status": 401,
        }

    def test_unauthorized_has_no_user_or_pipeline(self):
        event = HTTPRequestMetric(**self.base())
        self.assertIsNone(event.user_id)
        self.assertIsNone(event.rag)
        self.assertEqual(event.started_at.utcoffset(), timedelta(0))

    def test_returned_pipeline_links_uuids_and_http(self):
        fields = self.base()
        fields.update(user_id=uuid4(), pipeline_state="returned", http_status=200,
                      rag=capture_rag_metrics(response(), service()))
        record = HTTPRequestMetric(**fields)
        self.assertEqual(record.http_status, 200)
        self.assertNotEqual(record.http_request_id, record.rag.rag_request_id)

    def test_pipeline_cannot_exist_without_identity_or_result(self):
        for fields in ({"pipeline_state": "returned", "user_id": uuid4()},
                       {"pipeline_state": "failed_without_result"},
                       {"rag": capture_rag_metrics(response(), service())}):
            with self.subTest(fields=fields.keys()):
                with self.assertRaises(ValidationError):
                    HTTPRequestMetric(**{**self.base(), **fields})

    def test_http_envelope_rejects_extra_content_naive_time_and_bad_status(self):
        for fields in ({"query": "SECRET"}, {"started_at": datetime(2025, 1, 1)},
                       {"http_status": 999}, {"duration_ms": -2}):
            with self.subTest(fields=fields.keys()):
                with self.assertRaises(ValidationError):
                    HTTPRequestMetric(**{**self.base(), **fields})


if __name__ == "__main__":
    unittest.main()
