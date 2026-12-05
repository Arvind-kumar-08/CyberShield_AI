from sqlalchemy.orm import configure_mappers
from sqlmodel import SQLModel

import app.models


def test_metadata():

    configure_mappers()

    expected_tables = {
        "knowledge_sources",
        "documents",
        "document_versions",
        "document_chunks",
        "fraud_categories",
        "chunk_categories",
        "knowledge_base_state",
    }

    registered_tables = set(
        SQLModel.metadata.tables.keys()
    )

    print("Registered database tables:\n")

    for table in sorted(registered_tables):
        print(f"- {table}")

    print(
        f"\nTotal tables: {len(registered_tables)}"
    )

    missing_tables = (
        expected_tables - registered_tables
    )

    unexpected_tables = (
        registered_tables - expected_tables
    )

    assert not missing_tables, (
        f"Missing tables: {missing_tables}"
    )

    assert not unexpected_tables, (
        f"Unexpected tables: {unexpected_tables}"
    )

    print("\nAll seven models registered successfully")


if __name__ == "__main__":
    test_metadata()