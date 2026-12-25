from typing import Any

from pydantic import (
    BaseModel,
    Field,
    field_validator,
)

from app.services.generation.context_schemas import (
    CitationSource,
)

from app.services.generation.generation_schemas import (
    GenerationResponse,
    GenerationStatus,
)


class RAGRequest(BaseModel):

    query: str = Field(
        min_length=1,
        max_length=500,
    )

    enable_reranking: bool | None = None

    @field_validator("query")
    @classmethod
    def validate_query(
        cls,
        value: str,
    ) -> str:

        value = value.strip()

        if not value:

            raise ValueError(
                "Query cannot be empty"
            )

        return value


class RAGDiagnostics(BaseModel):

    # Numeric/fixed metadata only; raw effective query resides in private trace.
    query_rewriting: dict[str, Any] = Field(default_factory=dict)
    guardrails: dict[str, Any] = Field(default_factory=dict)

    retrieval_latency_ms: float = Field(
        default=0,
        ge=0,
    )

    context_latency_ms: float = Field(
        default=0,
        ge=0,
    )

    generation_latency_ms: float = Field(
        default=0,
        ge=0,
    )

    total_latency_ms: float = Field(
        default=0,
        ge=0,
    )

    retrieved_chunk_count: int = Field(
        default=0,
        ge=0,
    )

    context_passage_count: int = Field(
        default=0,
        ge=0,
    )

    cited_source_count: int = Field(
        default=0,
        ge=0,
    )

    retrieval_strategy: str | None = None

    retrieval_diagnostics: dict[str, Any] = Field(
        default_factory=dict,
    )

    context_diagnostics: dict[str, Any] = Field(
        default_factory=dict,
    )


class RAGResponse(BaseModel):

    request_id: str

    query: str

    status: GenerationStatus

    answer: str | None = None

    sources: list[CitationSource] = Field(
        default_factory=list,
    )

    generation: GenerationResponse

    diagnostics: RAGDiagnostics
