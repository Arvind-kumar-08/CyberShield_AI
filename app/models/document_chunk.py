from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4
from app.models.chunk_category import ChunkCategory
from pgvector.sqlalchemy import Vector

from sqlalchemy import (
    CheckConstraint,
    Column,
    Computed,
    DateTime,
    Index,
    Text,
    UniqueConstraint,
    func,
    text,
)

from sqlalchemy.dialects.postgresql import (
    JSONB,
    TSVECTOR,
)

from sqlmodel import Field, Relationship, SQLModel

from app.core.config import settings


if TYPE_CHECKING:
    from app.models.document_version import DocumentVersion
    from app.models.fraud_category import FraudCategory

class DocumentChunk(SQLModel, table=True):

    __tablename__ = "document_chunks"

    __table_args__ = (
        UniqueConstraint(
            "version_id",
            "chunk_index",
            name="uq_version_chunk_index",
        ),
        CheckConstraint(
            "chunk_index >= 0",
            name="ck_chunk_index_non_negative",
        ),
        CheckConstraint(
            "length(trim(content)) > 0",
            name="ck_chunk_content_not_empty",
        ),
        CheckConstraint(
            "token_count > 0",
            name="ck_chunk_token_count_positive",
        ),
        CheckConstraint(
            """
            (page_start IS NULL AND page_end IS NULL)
            OR
            (
                page_start IS NOT NULL
                AND page_end IS NOT NULL
                AND page_start >= 1
                AND page_end >= page_start
            )
            """,
            name="ck_chunk_page_range",
        ),
        CheckConstraint(
            """
            (embedding IS NULL AND embedding_model IS NULL)
            OR
            (embedding IS NOT NULL AND embedding_model IS NOT NULL)
            """,
            name="ck_chunk_embedding_model",
        ),
        Index(
            "ix_document_chunks_search_vector",
            "search_vector",
            postgresql_using="gin",
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        primary_key=True,
    )

    version_id: UUID = Field(
        foreign_key="document_versions.id",
        nullable=False,
        ondelete="RESTRICT",
    )

    chunk_index: int = Field(
        nullable=False,
    )

    content: str = Field(
        sa_column=Column(
            Text,
            nullable=False,
        ),
    )

    section_title: str | None = Field(
        default=None,
        sa_column=Column(
            Text,
            nullable=True,
        ),
    )

    page_start: int | None = Field(
        default=None,
    )

    page_end: int | None = Field(
        default=None,
    )

    token_count: int = Field(
        nullable=False,
    )

    embedding: list[float] | None = Field(
        default=None,
        sa_column=Column(
            Vector(settings.EMBEDDING_DIMENSION),
            nullable=True,
        ),
    )

    embedding_model: str | None = Field(
        default=None,
        max_length=100,
    )

    pipeline_version: str = Field(
        max_length=50,
        nullable=False,
    )

    search_vector: str | None = Field(
        default=None,
        sa_column=Column(
            TSVECTOR,
            Computed(
                """
                setweight(
                    to_tsvector(
                        'simple',
                        coalesce(section_title, '')
                    ),
                    'A'
                )
                ||
                setweight(
                    to_tsvector(
                        'simple',
                        content
                    ),
                    'B'
                )
                """,
                persisted=True,
            ),
            nullable=False,
        ),
    )

    chunk_metadata: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(
            "metadata",
            JSONB,
            nullable=False,
            server_default=text("'{}'::jsonb"),
        ),
    )

    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(
            DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
        ),
    )

    version: "DocumentVersion" = Relationship(
        back_populates="chunks",
    )
    categories: list["FraudCategory"] = Relationship(
    back_populates="chunks",
    link_model=ChunkCategory,
    passive_deletes=True,
)