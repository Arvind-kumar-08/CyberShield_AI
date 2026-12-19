from pydantic import (
    BaseModel,
    Field,
    ConfigDict,
)


class ContextConfig(BaseModel):

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
    )

    max_context_characters: int = Field(
        default=16000,
        ge=2,
    )

    max_chunks: int = Field(
        default=5,
        ge=1,
    )


class CitationSource(BaseModel):

    citation_id: str

    chunk_key: str

    document_title: str | None = None

    section_title: str | None = None

    source_url: str | None = None

    page_numbers: list[int] = Field(
        default_factory=list
    )

    retrieval_rank: int = Field(ge=1)


class ContextPassage(BaseModel):

    citation_id: str

    content: str

    document_title: str | None = None

    section_title: str | None = None

    page_numbers: list[int] = Field(
        default_factory=list
    )


class ContextDiagnostics(BaseModel):

    input_chunk_count: int = 0

    included_chunk_count: int = 0

    duplicate_chunk_count: int = 0

    omitted_chunk_count: int = 0

    context_characters: int = 0

    character_budget: int = 0


class ContextBundle(BaseModel):

    request_id: str

    query: str

    context_json: str

    passages: list[ContextPassage]

    sources: dict[str, CitationSource]

    diagnostics: ContextDiagnostics


class CitationValidationResult(BaseModel):

    valid: bool

    cited_ids: list[str] = Field(
        default_factory=list
    )

    unknown_ids: list[str] = Field(
        default_factory=list
    )

    missing_citations: bool = False