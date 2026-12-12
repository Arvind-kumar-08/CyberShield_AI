from uuid import UUID

from sqlmodel import Field, SQLModel


class ChunkCategory(SQLModel, table=True):

    __tablename__ = "chunk_categories"

    chunk_id: UUID = Field(
        foreign_key="document_chunks.id",
        primary_key=True,
        nullable=False,
        ondelete="CASCADE",
    )

    category_id: UUID = Field(
        foreign_key="fraud_categories.id",
        primary_key=True,
        nullable=False,
        index=True,
        ondelete="CASCADE",
    )