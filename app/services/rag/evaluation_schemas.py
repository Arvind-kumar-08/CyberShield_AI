from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import (
    BaseModel,
    Field,
)

from app.services.generation.context_schemas import (
    ContextBundle,
)

from app.services.rag.rag_schemas import (
    RAGRequest,
    RAGResponse,
)


class RAGEvaluationTrace(BaseModel):

    schema_version: Literal["rag-trace-v1"] = (
        "rag-trace-v1"
    )

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(
            timezone.utc
        )
    )

    request: RAGRequest

    retrieval: dict[str, Any]

    context: ContextBundle

    response: RAGResponse

    corpus_scope: dict[str, tuple[str, int]] = Field(
        default_factory=dict
    )