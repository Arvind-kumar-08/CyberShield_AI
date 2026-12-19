"""Public RAG HTTP contract (v1), independent of internal service models."""

from typing import Annotated, Literal

from pydantic import (
    AnyHttpUrl, BaseModel, ConfigDict, Field, StringConstraints,
    field_validator, model_validator,
)

QueryText = Annotated[
    str,
    StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=500),
]
CitationID = Annotated[str, StringConstraints(pattern=r"^S[1-9][0-9]*$")]
PageNumber = Annotated[int, Field(ge=1)]


class AskRequest(BaseModel):
    """Only the end user's question; pipeline settings remain server-owned."""

    model_config = ConfigDict(extra="forbid")

    query: QueryText = Field(description="Cybersecurity question, 1–500 characters after trimming.")

    @field_validator("query")
    @classmethod
    def reject_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Query contains an invalid null character")
        return value


class PublicCitation(BaseModel):
    """A displayable citation, not a retrieved chunk or database record."""

    model_config = ConfigDict(extra="forbid")

    citation_id: CitationID
    document_title: str | None = None
    section_title: str | None = None
    page_numbers: list[PageNumber] = Field(default_factory=list)
    source_url: AnyHttpUrl | None = None

    @field_validator("source_url")
    @classmethod
    def reject_credentials(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is not None and (value.username is not None or value.password is not None):
            raise ValueError("Source URL must not contain credentials")
        return value


class AskResponse(BaseModel):
    """A successful answer or an evidence-based abstention; not a server error."""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1)
    status: Literal["success", "abstained"]
    answer: str = Field(min_length=1)
    sources: list[PublicCitation] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_sources(self):
        if not self.answer.strip():
            raise ValueError("Answer cannot be empty")
        if self.status == "success" and not self.sources:
            raise ValueError("Successful answers require cited sources")
        if self.status == "abstained" and self.sources:
            raise ValueError("Abstentions must not expose cited sources")
        ids = [source.citation_id for source in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate citation IDs")
        return self
