from uuid import uuid4

from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable, CreateIndex

from app.models import (
    DocumentChunk,
    FraudCategory,
    ChunkCategory,
)


def test_model():

    configure_mappers()

    upi_fraud = FraudCategory(
        name="UPI Fraud",
        slug="upi-fraud",
    )

    phishing = FraudCategory(
        name="Phishing",
        slug="phishing",
    )

    chunk = DocumentChunk(
        version_id=uuid4(),
        chunk_index=0,
        content="Beware of fake UPI payment links.",
        token_count=8,
        pipeline_version="v1",
    )

    chunk.categories.extend([
        upi_fraud,
        phishing,
    ])

    assert len(chunk.categories) == 2

    assert chunk in upi_fraud.chunks

    assert chunk in phishing.chunks

    chunk.categories.remove(phishing)

    assert len(chunk.categories) == 1

    assert chunk not in phishing.chunks

    primary_key_columns = {
        column.name
        for column in ChunkCategory.__table__.primary_key
    }

    assert primary_key_columns == {
        "chunk_id",
        "category_id",
    }

    print("Chunk category model verified")
    print("Many-to-many relationship verified")
    print("Bidirectional relationship verified")
    print("Association removal verified")
    print("Composite primary key verified")

    print("\nGenerated PostgreSQL DDL:\n")

    print(
        CreateTable(
            ChunkCategory.__table__
        ).compile(
            dialect=postgresql.dialect()
        )
    )

    print("\nGenerated indexes:\n")

    for index in ChunkCategory.__table__.indexes:

        print(
            CreateIndex(index).compile(
                dialect=postgresql.dialect()
            )
        )


if __name__ == "__main__":
    test_model()