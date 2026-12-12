from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable, CreateIndex

from app.models import KnowledgeSource, Document


def test_document_model():

    # Verify ORM relationship configuration
    configure_mappers()

    source = KnowledgeSource(
        name="RBI",
        website_url="https://www.rbi.org.in",
    )

    document = Document(
        source_id=source.id,
        title="Cyber Fraud Awareness Booklet",
        source_url="https://example.org/awareness.pdf",
        document_type="pdf",
        language="en",
        jurisdiction="IN",
    )

    document.source = source

    assert document.source_id == source.id
    assert document.source is source
    assert document in source.documents

    print("Document model created successfully")
    print("Bidirectional relationship verified")

    print("\nDocument:", document.model_dump())

    print("\nGenerated PostgreSQL DDL:\n")

    print(
        CreateTable(Document.__table__).compile(
            dialect=postgresql.dialect()
        )
    )

    print("\nGenerated indexes:\n")

    for index in Document.__table__.indexes:
        print(
            CreateIndex(index).compile(
                dialect=postgresql.dialect()
            )
        )


if __name__ == "__main__":
    test_document_model()