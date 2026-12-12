import hashlib

from datetime import datetime, timezone

from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable, CreateIndex

from app.core.config import settings

from app.models import (
    KnowledgeSource,
    Document,
    DocumentVersion,
    DocumentChunk,
)


def test_model():

    configure_mappers()

    source = KnowledgeSource(
        name="RBI",
        website_url="https://www.rbi.org.in",
    )

    document = Document(
        source_id=source.id,
        title="Cyber Fraud Awareness",
        source_url="https://example.org/awareness.pdf",
    )

    content = b"Sample PDF content"

    version = DocumentVersion(
        document_id=document.id,
        version_number=1,
        content_hash=hashlib.sha256(
            content
        ).hexdigest(),
        storage_key="rbi/awareness/v1.pdf",
        source_url=document.source_url,
        file_size_bytes=len(content),
        fetched_at=datetime.now(timezone.utc),
    )

    chunk = DocumentChunk(
        version_id=version.id,
        chunk_index=0,
        content="Never share your UPI PIN.",
        section_title="UPI Fraud",
        page_start=1,
        page_end=1,
        token_count=7,
        pipeline_version="v1",
        chunk_metadata={
            "language": "en",
            "content_type": "paragraph",
        },
    )

    chunk.version = version

    assert chunk in version.chunks
    assert chunk.embedding is None
    assert chunk.embedding_model is None

    assert (
        chunk.chunk_metadata["language"] == "en"
    )

    vector_column = (
        DocumentChunk.__table__.c.embedding
    )

    assert (
        vector_column.type.dim
        == settings.EMBEDDING_DIMENSION
    )

    print("Document chunk model verified")
    print("ORM relationship verified")
    print("Embedding dimension verified")

    print("\nGenerated PostgreSQL DDL:\n")

    print(
        CreateTable(
            DocumentChunk.__table__
        ).compile(
            dialect=postgresql.dialect()
        )
    )

    print("\nGenerated indexes:\n")

    for index in DocumentChunk.__table__.indexes:
        print(
            CreateIndex(index).compile(
                dialect=postgresql.dialect()
            )
        )


if __name__ == "__main__":
    test_model()