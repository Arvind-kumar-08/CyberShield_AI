from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.models.knowledge_source import KnowledgeSource


def test_model():

    source1 = KnowledgeSource(
        name="RBI",
        website_url="https://www.rbi.org.in",
        description="Central bank of India",
    )

    source2 = KnowledgeSource(
        name="CERT-In",
        website_url="https://www.cert-in.org.in",
    )

    assert source1.id != source2.id
    assert source1.is_active is True

    print("Source 1:", source1.model_dump())
    print("Source 2:", source2.model_dump())

    print("\nGenerated PostgreSQL DDL:\n")

    statement = CreateTable(
        KnowledgeSource.__table__
    ).compile(
        dialect=postgresql.dialect()
    )

    print(statement)


if __name__ == "__main__":
    test_model()