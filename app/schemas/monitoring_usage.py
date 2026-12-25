"""Token and model analytics; observed usage, not billing records."""
from datetime import datetime
from typing import Literal

from app.schemas.monitoring_analytics import AnalyticCoverage, LatencyStats
from app.services.observability.telemetry_schemas import MetricModel, ProviderName, ModelName


class RouteUsage(MetricModel):
    attempted_routes: int
    successful_routes: int
    failed_routes: int
    skipped_routes: int
    known_input_tokens: int
    known_output_tokens: int
    known_reported_total_tokens: int
    attempts_missing_input: int
    attempts_missing_output: int
    attempts_missing_total: int
    success_rate_percent: float | None
    attempt_latency: LatencyStats


class ProviderUsage(MetricModel):
    provider: ProviderName
    usage: RouteUsage


class ModelUsage(ProviderUsage):
    model: ModelName | None


class RerankerUsage(MetricModel):
    attempted_requests: int
    applied_requests: int
    known_input_tokens: int
    known_output_tokens: int
    attempts_missing_input: int
    attempts_missing_output: int


class FallbackUsage(MetricModel):
    requests_with_attempts: int
    requests_reporting_fallback: int
    requests_not_reporting_fallback: int
    reported_fallback_rate_percent: float | None
    fallback_answered: int
    fallback_abstained: int
    fallback_failed: int
    fallback_answer_rate_percent: float | None
    # Historical flags on cache/no-attempt responses are not current fallback.
    no_attempt_requests_reporting_fallback: int


class QueryRewriteUsage(MetricModel):
    observed_requests: int
    unknown_requests: int
    disabled_requests: int
    enabled_requests: int
    skipped_requests: int
    attempted_requests: int
    rewritten_requests: int
    kept_requests: int
    fallback_requests: int
    fallback_without_attempt: int
    successful_attempts: int
    skip_rate_percent: float | None
    attempted_success_rate_percent: float | None
    fallback_rate_percent: float | None
    known_input_tokens: int
    known_output_tokens: int
    known_reported_total_tokens: int
    attempts_missing_input: int
    attempts_missing_output: int
    attempts_missing_total: int
    stage_latency: LatencyStats
    attempted_stage_latency: LatencyStats


class UsageBucket(MetricModel):
    start: datetime
    end: datetime
    returned_requests: int
    query_rewriting: QueryRewriteUsage | None = None
    generation_attempted_routes: int
    generation_known_input_tokens: int
    generation_known_output_tokens: int
    generation_known_reported_total_tokens: int
    generation_attempts_missing_input: int
    generation_attempts_missing_output: int
    generation_attempts_missing_total: int
    reranker_known_input_tokens: int
    reranker_known_output_tokens: int
    reranker_attempts_missing_input: int
    reranker_attempts_missing_output: int


class TokenUsageAnalytics(MetricModel):
    coverage: AnalyticCoverage
    usage_scope: Literal["observed_returned_rag_metrics"] = "observed_returned_rag_metrics"
    embedding_token_usage_available: Literal[False] = False
    returned_requests: int
    requests_without_returned_metrics: int
    requests_with_generation_attempts: int
    requests_without_generation_attempts: int
    answer_cache_hit_requests: int
    generation: RouteUsage
    query_rewriting: QueryRewriteUsage | None = None
    providers: list[ProviderUsage]
    models: list[ModelUsage]
    reranking: RerankerUsage
    fallback: FallbackUsage
    bucket_minutes: int
    buckets: list[UsageBucket]
