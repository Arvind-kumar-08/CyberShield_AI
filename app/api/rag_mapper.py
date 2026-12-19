"""Convert internal RAG results to the allowlisted HTTP response contract."""

from typing import TYPE_CHECKING

from pydantic import AnyHttpUrl, TypeAdapter, ValidationError

from app.schemas.rag import AskResponse, PublicCitation

if TYPE_CHECKING:
    from app.services.rag.rag_schemas import RAGResponse


class RAGExecutionFailed(RuntimeError):
    """No successful answer or abstention was produced."""


class InvalidRAGResult(RuntimeError):
    """An internal response violates the public response contract."""


_http_url = TypeAdapter(AnyHttpUrl)

ABSTENTION_MESSAGE = (
    "I could not find enough verified information in the available "
    "knowledge base to answer this question."
)


def _public_url(value: str | None) -> AnyHttpUrl | None:
    """Drop malformed or credential-bearing links; retain citation metadata."""
    if not value:
        return None
    try:
        url = _http_url.validate_python(value)
    except ValidationError:
        return None
    if url.username is not None or url.password is not None:
        return None
    return url


def to_ask_response(result: "RAGResponse") -> AskResponse:
    """Expose explicit fields only. Never serialize internal diagnostics.

    The future route catches RAGExecutionFailed and maps it to a safe 503.
    InvalidRAGResult indicates an unexpected internal invariant failure (500).
    """
    status = result.status.value

    if status == "failed":
        raise RAGExecutionFailed("RAG service could not produce an answer")

    if status not in ("success", "abstained"):
        raise InvalidRAGResult("Unexpected RAG status")

    if status == "abstained":
        # Fail closed rather than display accidental unsupported model text.
        if result.sources or result.generation.cited_ids:
            raise InvalidRAGResult("Abstention contains citation data")
        return AskResponse(
            request_id=result.request_id,
            status="abstained",
            answer=ABSTENTION_MESSAGE,
            sources=[],
        )

    source_ids = [source.citation_id for source in result.sources]
    cited_ids = result.generation.cited_ids
    if not source_ids or len(source_ids) != len(set(source_ids)):
        raise InvalidRAGResult("Missing or duplicate citation sources")
    if set(source_ids) != set(cited_ids):
        raise InvalidRAGResult("Citations do not match verified source mapping")

    try:
        return AskResponse(
            request_id=result.request_id,
            status="success",
            answer=result.answer,
            sources=[
                PublicCitation(
                    citation_id=source.citation_id,
                    document_title=source.document_title,
                    section_title=source.section_title,
                    page_numbers=source.page_numbers,
                    source_url=_public_url(source.source_url),
                )
                for source in result.sources
            ],
        )
    except ValidationError as exc:
        raise InvalidRAGResult("Invalid public answer fields") from exc
