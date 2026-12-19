from enum import Enum

from pydantic import (
    BaseModel,
    Field,
    ConfigDict,
    field_validator,
)


class RetrievalStrategy(str, Enum):

    DENSE = "dense"

    DENSE_RERANKED = "dense_reranked"

    DENSE_FALLBACK = "dense_fallback"


class FallbackReason(str, Enum):

    RERANKER_TIMEOUT = "reranker_timeout"

    RERANKER_UNAVAILABLE = "reranker_unavailable"

    INVALID_RANKING = "invalid_ranking"


class RetrievalRequest(BaseModel):

    query: str = Field(min_length=1)

    enable_reranking: bool | None = None

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str):

        value = value.strip()

        if not value:

            raise ValueError(
                "Query cannot be empty"
            )

        return value


class RetrievedChunk(BaseModel):

    model_config = ConfigDict(extra="allow")

    chunk_key: str

    content: str = Field(min_length=1)

    document_title: str | None = None

    section_title: str | None = None

    source_url: str | None = None

    page_start: int | None = None

    page_end: int | None = None

    dense_score: float | None = None

    original_rank: int = Field(ge=1)

    final_rank: int | None = Field(
        default=None,
        ge=1,
    )

    metadata: dict = Field(
        default_factory=dict
    )


class RetrievalDiagnostics(BaseModel):

    cache_hit: bool = False

    cache_lookup_ms: float = 0.0

    embedding_latency_ms: float = 0.0

    retrieval_latency_ms: float = 0.0

    reranking_latency_ms: float | None = None

    total_latency_ms: float = 0.0

    candidate_count: int = 0

    final_chunk_count: int = 0

    reranking_attempted: bool = False

    reranking_applied: bool = False

    input_tokens: int = 0

    output_tokens: int = 0

    fallback_reason: FallbackReason | None = None


class RetrievalResponse(BaseModel):

    request_id: str

    query: str

    strategy: RetrievalStrategy

    embedding_model: str

    reranker_model: str | None = None

    chunks: list[RetrievedChunk]

    diagnostics: RetrievalDiagnostics
