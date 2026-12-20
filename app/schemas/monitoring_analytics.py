"""Content-free dashboard data for retained request log events."""
from datetime import datetime
from typing import Literal
from pydantic import Field
from app.services.observability.telemetry_schemas import MetricModel


class AnalyticCoverage(MetricModel):
    source: Literal["retained_rag_events"] = "retained_rag_events"
    start: datetime
    end: datetime
    observed_request_count: int = Field(ge=0)
    scan_limit: int = Field(ge=1)
    telemetry_best_effort: Literal[True] = True


class HTTPCounts(MetricModel):
    total: int
    status_known: int
    unknown_status: int
    success_2xx: int
    redirect_3xx: int
    client_error_4xx: int
    server_error_5xx: int
    informational_1xx: int
    success_rate_percent: float | None
    status_counts: dict[int, int]


class RAGCounts(MetricModel):
    returned: int
    not_started: int
    failed_without_result: int
    unknown: int
    success: int
    abstained: int
    failed: int
    returned_success_rate_percent: float | None


class LatencyStats(MetricModel):
    sample_count: int
    mean_ms: float | None
    min_ms: float | None
    max_ms: float | None
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None


class DashboardOverview(MetricModel):
    coverage: AnalyticCoverage
    http: HTTPCounts
    rag: RAGCounts
    distinct_known_users: int
    requests_with_unknown_user: int
    requests_per_minute: float
    http_latency: LatencyStats
    pipeline_latency: LatencyStats


class LatencyBucket(MetricModel):
    start: datetime
    end: datetime
    observed_request_count: int
    http: LatencyStats
    pipeline: LatencyStats


class LatencyAnalytics(MetricModel):
    coverage: AnalyticCoverage
    percentile_method: Literal["nearest_rank"] = "nearest_rank"
    bucket_minutes: int
    http: LatencyStats
    pipeline: LatencyStats
    retrieval: LatencyStats
    context: LatencyStats
    generation: LatencyStats
    embedding: LatencyStats
    dense_search: LatencyStats
    reranking: LatencyStats
    buckets: list[LatencyBucket]
