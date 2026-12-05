import hashlib

from datetime import datetime, timezone
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable, CreateIndex

from app.models import (
    KnowledgeSource,
    Document,
    DocumentVersion,
)


def test_model():

    configure_mappers()

    source = KnowledgeSource(
        name="RBI",
        website_url="https://www.rbi.org.in",
    )

    document = Document(
        source_id=source.id,
        title="Cyber Fraud Awareness Booklet",
        source_url="https://example.org/booklet.pdf",
    )

    content = b"Sample PDF content"

    version = DocumentVersion(
        document_id=document.id,
        version_number=1,
        content_hash=hashlib.sha256(
            content
        ).hexdigest(),
        storage_key="rbi/booklet/v1.pdf",
        source_url=document.source_url,
        file_size_bytes=len(content),
        fetched_at=datetime.now(timezone.utc),
    )

    version.document = document

    assert version in document.versions
    assert version.status == "pending"
    assert version.is_current is False

    print("Document version model verified")

    print("\nGenerated PostgreSQL DDL:\n")

    print(
        CreateTable(
            DocumentVersion.__table__
        ).compile(
            dialect=postgresql.dialect()
        )
    )

    print("\nGenerated indexes:\n")

    for index in DocumentVersion.__table__.indexes:
        print(
            CreateIndex(index).compile(
                dialect=postgresql.dialect()
            )
        )


if __name__ == "__main__":
    test_model()