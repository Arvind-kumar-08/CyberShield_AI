"""Content-free cache and error analytics over observed RAG request events."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from app.schemas.monitoring_analytics import AnalyticCoverage, LatencyStats
from app.services.observability.telemetry_schemas import MetricModel, ErrorCategory


class CacheLayerAnalytics(MetricModel):
    state_counts: dict[str, int]
    hits: int
    misses: int
    hit_rate_percent: float | None
    known_read_errors: int
    known_write_errors: int
    known_invalid_entries: int
    observed_requests_missing_read_errors: int
    observed_requests_missing_write_errors: int
    observed_requests_missing_invalid_entries: int
    lookup_latency: LatencyStats


class CacheBucket(MetricModel):
    start: datetime
    end: datetime
    returned_requests: int
    embedding_hits: int
    embedding_misses: int
    retrieval_hits: int
    retrieval_misses: int
    answer_hits: int
    answer_misses: int


class CacheAnalytics(MetricModel):
    coverage: AnalyticCoverage
    returned_requests: int
    requests_without_returned_metrics: int
    embedding: CacheLayerAnalytics
    retrieval: CacheLayerAnalytics
    answer: CacheLayerAnalytics
    bucket_minutes: int
    buckets: list[CacheBucket]


class FailureCounts(MetricModel):
    observed_requests: int
    known_http_status_requests: int
    unknown_http_status_requests: int
    http_4xx: int
    http_5xx: int
    http_error_rate_percent: float | None
    http_error_status_counts: dict[int, int]
    rag_failed: int
    failed_without_result: int
    pipeline_state_unknown: int
    requests_with_failures: int
    generation_failed_routes: int
    generation_skipped_routes: int
    reranking_fallback_requests: int


class ErrorBucket(MetricModel):
    start: datetime
    end: datetime
    observed_requests: int
    http_4xx: int
    http_5xx: int
    requests_with_failures: int
    generation_failed_routes: int
    reranking_fallback_requests: int


class RecentIncident(MetricModel):
    http_request_id: UUID
    rag_request_id: UUID | None
    timestamp: datetime
    http_status: int | None
    pipeline_state: Literal["not_started", "returned", "failed_without_result", "unknown"]
    rag_status: Literal["success", "abstained", "failed"] | None
    rag_error_category: ErrorCategory | None
    failed_generation_routes: int
    reranking_fallback: ErrorCategory | None


class ErrorAnalytics(MetricModel):
    coverage: AnalyticCoverage
    counts: FailureCounts
    rag_failure_categories: dict[str, int]
    generation_failure_categories: dict[str, int]
    generation_skipped_categories: dict[str, int]
    reranking_fallback_categories: dict[str, int]
    recent_incidents: list[RecentIncident]
    recent_incident_limit: int
    bucket_minutes: int
    buckets: list[ErrorBucket]
