"""Versioned, content-free RAG telemetry contract.

No provider calls, database access, HTTP hooks or persistence in this module.
"""
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, Field, StrictBool,
    StringConstraints, field_validator, model_validator,
)

Count = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
Duration = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
ModelName = Annotated[str, StringConstraints(
    strict=True, min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")]
ProviderName = Literal["groq", "gemini"]
ErrorCategory = Literal["timeout", "rate_limit", "unavailable", "invalid_output",
                        "configuration", "blocked", "other"]
CacheState = Literal["disabled", "not_used", "hit", "miss", "mixed", "unknown"]


class MetricModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class CacheObservation(MetricModel):
    state: CacheState
    hits: Count | None = None
    misses: Count | None = None
    read_errors: Count | None = None
    write_errors: Count | None = None
    invalid_entries: Count | None = None
    lookup_ms: Duration | None = None

    @model_validator(mode="after")
    def check_state(self):
        if self.state in {"disabled", "unknown"}:
            if any(v is not None for v in (
                self.hits, self.misses, self.read_errors, self.write_errors,
                self.invalid_entries, self.lookup_ms,
            )):
                raise ValueError("Unobserved cache must not claim counters")
        else:
            if self.hits is None or self.misses is None:
                raise ValueError("Observed cache requires hit/miss counters")
            expected = ("mixed" if self.hits and self.misses else
                        "hit" if self.hits else "miss" if self.misses else "not_used")
            if self.state != expected:
                raise ValueError("Cache state/counter mismatch")
            if self.state == "not_used" and self.lookup_ms is not None:
                raise ValueError("Unaccessed cache has no measured lookup")
        return self


class GenerationAttemptMetric(MetricModel):
    provider: ProviderName
    model: ModelName | None = None
    status: Literal["success", "failed", "skipped"]
    latency_ms: Duration | None = None
    error_category: ErrorCategory | None = None
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    total_tokens: Count | None = None

    @model_validator(mode="after")
    def skipped_has_no_usage(self):
        if self.status == "skipped" and any(
            v not in (None, 0) for v in (self.input_tokens, self.output_tokens, self.total_tokens)
        ):
            raise ValueError("Skipped attempt cannot claim provider token usage")
        return self


class UsageSummary(MetricModel):
    attempted_routes: Count
    skipped_routes: Count
    known_input_tokens: Count
    known_output_tokens: Count
    known_reported_total_tokens: Count
    attempts_missing_input: Count
    attempts_missing_output: Count
    attempts_missing_total: Count


class QueryRewriteMetric(MetricModel):
    """Current-request rewrite metadata only; no query or provider output."""
    status: Literal["disabled", "skipped", "kept", "rewritten", "fallback"]
    reason: Literal[
        "mode_off", "well_formed_question", "chain_unavailable", "timeout",
        "provider_error", "invalid_output", "keep_mismatch", "model_kept",
        "unchanged", "protected_term_changed", "validated_format", "other",
    ]
    attempted: StrictBool
    latency_ms: Duration
    model: ModelName | None = None
    prompt_version: Literal["rewrite-v1"] | None = None
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    total_tokens: Count | None = None

    @model_validator(mode="after")
    def consistent_attempt(self):
        if self.status in {"disabled", "skipped"} and self.attempted:
            raise ValueError("Disabled or skipped rewriting cannot attempt a model")
        if self.status in {"kept", "rewritten"} and not self.attempted:
            raise ValueError("Model result requires an attempt")
        if not self.attempted and any(v is not None for v in (
            self.model, self.input_tokens, self.output_tokens, self.total_tokens,
        )):
            raise ValueError("Unattempted rewriting cannot have model or usage")
        return self


class RAGMetrics(MetricModel):
    rag_request_id: UUID
    status: Literal["success", "abstained", "failed"]
    error_category: ErrorCategory | None = None

    pipeline_ms: Duration
    retrieval_ms: Duration
    context_ms: Duration
    generation_ms: Duration
    embedding_ms: Duration | None = None
    dense_search_ms: Duration | None = None
    reranking_ms: Duration | None = None

    retrieved_chunks: Count
    context_passages: Count
    cited_sources: Count
    retrieval_strategy: Literal["dense", "dense_reranked", "dense_fallback"] | None
    reranking_attempted: StrictBool
    reranking_applied: StrictBool
    reranking_fallback: ErrorCategory | None = None
    reranker_input_tokens: Count | None = None
    reranker_output_tokens: Count | None = None

    answer_provider: ProviderName | None = None
    answer_model: ModelName | None = None
    generation_fallback_used: StrictBool
    generation_fallback_level: Count | None = None
    generation_attempts: tuple[GenerationAttemptMetric, ...] = Field(max_length=32)

    embedding_cache: CacheObservation
    retrieval_cache: CacheObservation
    answer_cache: CacheObservation
    query_rewriting: QueryRewriteMetric | None = None

    @model_validator(mode="after")
    def check_consistency(self):
        if self.reranking_applied and not self.reranking_attempted:
            raise ValueError("Reranking applied without an attempt")
        if not self.reranking_attempted and (
            self.reranker_input_tokens not in (None, 0) or
            self.reranker_output_tokens not in (None, 0)
        ):
            raise ValueError("No reranking attempt but tokens reported")
        if self.answer_cache.state == "hit" and self.generation_attempts:
            raise ValueError("Cached answer cannot contain old generation attempts")
        return self

    def generation_usage(self) -> UsageSummary:
        """Known sums and missing counts; do not infer missing provider usage."""
        attempted = [a for a in self.generation_attempts if a.status != "skipped"]
        return UsageSummary(
            attempted_routes=len(attempted),
            skipped_routes=len(self.generation_attempts) - len(attempted),
            known_input_tokens=sum(a.input_tokens or 0 for a in attempted),
            known_output_tokens=sum(a.output_tokens or 0 for a in attempted),
            known_reported_total_tokens=sum(a.total_tokens or 0 for a in attempted),
            attempts_missing_input=sum(a.input_tokens is None for a in attempted),
            attempts_missing_output=sum(a.output_tokens is None for a in attempted),
            attempts_missing_total=sum(a.total_tokens is None for a in attempted),
        )


class GuardrailStageMetric(MetricModel):
    status: Literal["not_run", "allowed", "blocked", "invalid_input", "invalid_output", "unavailable"]
    reason: Literal["input_policy", "input_policy_passed", "output_policy", "output_policy_passed",
                    "invalid_query", "invalid_question_context", "invalid_answer",
                    "unknown_rail_status", "unverified_rail_result", "rail_timeout",
                    "rail_execution_error", "generation_failed"] | None = None
    attempted: StrictBool | None = None
    latency_ms: Duration | None = None
    model: Literal["openai/gpt-oss-20b", "gemini-3.5-flash-lite"] | None = None
    policy_version: Literal["cybershield-input-v1", "cybershield-output-v1"] | None = None


class GuardrailMetric(MetricModel):
    input: GuardrailStageMetric
    output: GuardrailStageMetric
    error_code: Literal["rag_input_blocked", "rag_output_blocked", "rag_guardrail_unavailable", "rag_invalid_input"] | None = None
    rejected_stage: Literal["input", "output"] | None = None


class HTTPRequestMetric(MetricModel):
    """Future durable envelope for POST /rag/ask, including early rejection."""
    schema_version: Literal[1] = 1
    http_request_id: UUID
    started_at: AwareDatetime
    route: Literal["/api/v1/rag/ask"] = "/api/v1/rag/ask"
    user_id: UUID | None = None  # only from validated identity, never payload
    http_status: Annotated[int, Field(strict=True, ge=100, le=599)] | None = None
    duration_ms: Duration
    pipeline_state: Literal["not_started", "returned", "failed_without_result", "unknown"]
    rag: RAGMetrics | None = None
    guardrails: GuardrailMetric | None = None

    @field_validator("started_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def check_pipeline(self):
        if (self.pipeline_state == "returned") != (self.rag is not None):
            raise ValueError("RAG metrics required exactly for returned pipeline result")
        if self.pipeline_state in {"returned", "failed_without_result"} and self.user_id is None:
            raise ValueError("Pipeline execution requires authenticated identity")
        return self
