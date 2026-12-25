"""Typed output for the admin-only monitoring interface."""
from datetime import datetime
from typing import Literal, Annotated
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, model_validator
from app.services.observability.telemetry_schemas import (
    HTTPRequestMetric, MetricModel, UsageSummary, CacheState, QueryRewriteMetric, GuardrailMetric,
)


class RequestEvent(HTTPRequestMetric):
    event: Literal["rag_http_completed"]
    timestamp: AwareDatetime
    generation_usage: UsageSummary | None = None

    @model_validator(mode="after")
    def verify_usage(self):
        expected = self.rag.generation_usage() if self.rag else None
        if expected != self.generation_usage:
            raise ValueError("Stored usage does not match attempts")
        return self


class RequestSummary(MetricModel):
    http_request_id: UUID
    user_id: UUID | None
    started_at: AwareDatetime
    timestamp: AwareDatetime
    http_status: int | None
    pipeline_state: Literal["not_started", "returned", "failed_without_result", "unknown"]
    duration_ms: float
    rag_request_id: UUID | None
    rag_status: Literal["success", "abstained", "failed"] | None
    pipeline_ms: float | None
    provider: Literal["groq", "gemini"] | None
    model: str | None
    generation_usage: UsageSummary | None
    embedding_cache: CacheState | None
    retrieval_cache: CacheState | None
    answer_cache: CacheState | None
    query_rewriting: QueryRewriteMetric | None = None
    guardrails: GuardrailMetric | None = None

    @classmethod
    def from_event(cls, event: RequestEvent):
        rag = event.rag
        return cls(
            http_request_id=event.http_request_id, user_id=event.user_id,
            started_at=event.started_at, timestamp=event.timestamp,
            http_status=event.http_status, pipeline_state=event.pipeline_state,
            duration_ms=event.duration_ms,
            rag_request_id=rag.rag_request_id if rag else None,
            rag_status=rag.status if rag else None,
            pipeline_ms=rag.pipeline_ms if rag else None,
            provider=rag.answer_provider if rag else None,
            model=rag.answer_model if rag else None,
            generation_usage=event.generation_usage,
            embedding_cache=rag.embedding_cache.state if rag else None,
            retrieval_cache=rag.retrieval_cache.state if rag else None,
            answer_cache=rag.answer_cache.state if rag else None,
            query_rewriting=rag.query_rewriting if rag else None,
            guardrails=event.guardrails,
        )


class RequestPage(MetricModel):
    start: datetime
    end: datetime
    items: list[RequestSummary]
    has_more: bool
    next_before_ns: str | None
    pagination_blocked: bool = False


class RequestPayload(MetricModel):
    schema_version: Literal[1]
    event: Literal["rag_payload"]
    timestamp: AwareDatetime
    http_request_id: UUID
    rag_request_id: UUID
    query: Annotated[str, Field(strict=True, max_length=4000)]
    answer: Annotated[str, Field(strict=True, max_length=4000)] | None
    query_redacted: StrictBool
    answer_redacted: StrictBool
    query_truncated: StrictBool
    answer_truncated: StrictBool
