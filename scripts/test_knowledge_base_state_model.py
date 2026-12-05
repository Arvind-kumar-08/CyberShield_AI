from sqlalchemy import update
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable

from app.models import KnowledgeBaseState


def test_model():

    configure_mappers()

    state = KnowledgeBaseState()

    assert state.id == 1
    assert state.revision == 1

    print("Knowledge base state model verified")
    print("Default singleton ID verified")
    print("Default revision verified")

    print("\nGenerated PostgreSQL DDL:\n")

    print(
        CreateTable(
            KnowledgeBaseState.__table__
        ).compile(
            dialect=postgresql.dialect()
        )
    )

    statement = (
        update(KnowledgeBaseState)
        .where(KnowledgeBaseState.id == 1)
        .values(
            revision=KnowledgeBaseState.revision + 1
        )
        .returning(
            KnowledgeBaseState.revision
        )
    )

    print("\nAtomic increment statement:\n")

    print(
        statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={
                "literal_binds": True,
            },
        )
    )


if __name__ == "__main__":
    test_model()