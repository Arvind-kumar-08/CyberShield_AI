"""Allowlisted projection of existing internal RAG diagnostics.

Projection is pure. Call once after a request-owned RAGService.run returns.
Do not pass a public AskResponse or use the entire model_dump as telemetry.
"""
from collections.abc import Mapping
from enum import Enum
import re

from app.services.observability.telemetry_schemas import (
    CacheObservation, GenerationAttemptMetric, RAGMetrics, QueryRewriteMetric,
)

_MISSING = object()
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}")
# Only recognized normalized code values map to stable categories.
# New codes deliberately become "other", never stored verbatim.
_ERRORS = {
    "timeout": "timeout", "generation_timeout": "timeout", "reranker_timeout": "timeout",
    "rate_limit": "rate_limit", "unknown_rate_limit": "rate_limit", "model_rate_limit": "rate_limit",
    "provider_rate_limit": "rate_limit", "http_429": "rate_limit",
    "provider_unavailable": "unavailable", "reranker_unavailable": "unavailable",
    "network_error": "unavailable", "provider_error": "unavailable",
    "invalid_ranking": "invalid_output", "invalid_response": "invalid_output",
    "invalid_json": "invalid_output", "invalid_citations": "invalid_output",
    "citation_validation_failed": "invalid_output",
    "configuration_error": "configuration", "invalid_api_key": "configuration",
    "provider_temporarily_blocked": "blocked",
}


def _get(obj, key, default=None):
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _value(value):
    return value.value if isinstance(value, Enum) else value


def _error(value):
    value = _value(value)
    if value is None:
        return None
    return _ERRORS.get(value, "other") if isinstance(value, str) else "other"


def _model(value):
    return value if isinstance(value, str) and _MODEL.fullmatch(value) else None


def _cache(service, name, lookup_ms=None):
    wrapper = _get(service, name, _MISSING)
    if wrapper is _MISSING:
        return CacheObservation(state="unknown")
    if wrapper is None:
        return CacheObservation(state="disabled")
    stats = _get(wrapper, "stats")
    hits, misses = _get(stats, "hits"), _get(stats, "misses")
    if hits is None or misses is None:
        return CacheObservation(state="unknown")
    state = ("mixed" if hits and misses else "hit" if hits else
             "miss" if misses else "not_used")
    return CacheObservation(
        state=state, hits=hits, misses=misses,
        read_errors=_get(stats, "read_errors"), write_errors=_get(stats, "write_errors"),
        invalid_entries=_get(stats, "invalid_entries"),
        lookup_ms=lookup_ms if state != "not_used" else None,
    )


def _attempt(raw):
    usage = _get(raw, "usage")
    return GenerationAttemptMetric(
        provider=_value(_get(raw, "provider")), model=_model(_get(raw, "model")),
        status=_value(_get(raw, "status")), latency_ms=_get(raw, "latency_ms"),
        error_category=_error(_get(raw, "error_code")),
        input_tokens=_get(usage, "input_tokens"), output_tokens=_get(usage, "output_tokens"),
        total_tokens=_get(usage, "total_tokens"),
    )


_REWRITE_REASONS = frozenset({
    "mode_off", "well_formed_question", "chain_unavailable", "timeout",
    "provider_error", "invalid_output", "keep_mismatch", "model_kept",
    "unchanged", "protected_term_changed", "validated_format",
})


def _rewrite_metric(raw):
    # Older events and malformed optional diagnostics do not lose the base
    # request observation. Null is unknown, not zero or "disabled".
    if not raw:
        return None
    try:
        reason = _get(raw, "reason")
        usage = _get(raw, "usage")
        attempted = _get(raw, "attempted")
        return QueryRewriteMetric(
            status=_get(raw, "status"),
            reason=reason if isinstance(reason, str) and reason in _REWRITE_REASONS else "other",
            attempted=attempted,
            latency_ms=_get(raw, "latency_ms"),
            model=_model(_get(raw, "model")) if attempted is True else None,
            prompt_version="rewrite-v1" if _get(raw, "prompt_version") == "rewrite-v1" else None,
            input_tokens=_get(usage, "input_tokens") if attempted is True else None,
            output_tokens=_get(usage, "output_tokens") if attempted is True else None,
            total_tokens=_get(usage, "total_tokens") if attempted is True else None,
        )
    except (ValueError, TypeError):
        return None


def capture_rag_metrics(response, service) -> RAGMetrics:
    """Extract only internal RAGResponse and request-local cache counters.

    Missing embedding token usage is not fabricated. Retrieval's legacy zero
    counters can mean unavailable usage after an attempted rerank, so a zero
    for that situation becomes null. The provider's generation total is
    preserved separately from input/output and never reconstructed.
    """
    d = _get(response, "diagnostics")
    r = _get(d, "retrieval_diagnostics")
    g = _get(response, "generation")
    gd = _get(g, "diagnostics")
    if any(x is None for x in (d, r, g, gd)):
        raise ValueError("Internal RAG diagnostics required")
    rerank_attempted = _get(r, "reranking_attempted")
    cached_retrieval = _get(r, "cache_hit")
    input_tokens = _get(r, "input_tokens")
    output_tokens = _get(r, "output_tokens")
    if rerank_attempted:
        input_tokens = None if input_tokens == 0 else input_tokens
        output_tokens = None if output_tokens == 0 else output_tokens
    elif rerank_attempted is False:
        input_tokens = output_tokens = 0

    return RAGMetrics(
        rag_request_id=_get(response, "request_id"), status=_value(_get(response, "status")),
        error_category=_error(_get(g, "error_code")),
        pipeline_ms=_get(d, "total_latency_ms"), retrieval_ms=_get(d, "retrieval_latency_ms"),
        context_ms=_get(d, "context_latency_ms"), generation_ms=_get(d, "generation_latency_ms"),
        # Cached rankings bypass embedding/search: null rather than an ambiguous zero.
        embedding_ms=None if cached_retrieval else _get(r, "embedding_latency_ms"),
        dense_search_ms=None if cached_retrieval else _get(r, "retrieval_latency_ms"),
        reranking_ms=_get(r, "reranking_latency_ms") if rerank_attempted else None,
        retrieved_chunks=_get(d, "retrieved_chunk_count"),
        context_passages=_get(d, "context_passage_count"), cited_sources=_get(d, "cited_source_count"),
        retrieval_strategy=_value(_get(d, "retrieval_strategy")),
        reranking_attempted=rerank_attempted, reranking_applied=_get(r, "reranking_applied"),
        reranking_fallback=_error(_get(r, "fallback_reason")),
        reranker_input_tokens=input_tokens, reranker_output_tokens=output_tokens,
        answer_provider=_value(_get(g, "provider")), answer_model=_model(_get(g, "model")),
        generation_fallback_used=_get(gd, "fallback_used"),
        generation_fallback_level=_get(gd, "fallback_level"),
        generation_attempts=tuple(_attempt(a) for a in _get(gd, "attempts")),
        embedding_cache=_cache(service, "embedding_cache"),
        retrieval_cache=_cache(service, "retrieval_cache", _get(r, "cache_lookup_ms")),
        answer_cache=_cache(service, "answer_cache", _get(gd, "cache_lookup_ms")),
        query_rewriting=_rewrite_metric(_get(d, "query_rewriting")),
    )
