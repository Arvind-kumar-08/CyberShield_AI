from datetime import date, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CHAR,
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)

from sqlmodel import Field, Relationship, SQLModel


if TYPE_CHECKING:
    from app.models.document import Document
    from app.models.document_chunk import DocumentChunk


class DocumentVersion(SQLModel, table=True):

    __tablename__ = "document_versions"

    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "version_number",
            name="uq_document_version_number",
        ),
        UniqueConstraint(
            "document_id",
            "content_hash",
            name="uq_document_content_hash",
        ),
        CheckConstraint(
            "version_number > 0",
            name="ck_version_number_positive",
        ),
        CheckConstraint(
            "content_hash ~ '^[0-9a-f]{64}$'",
            name="ck_version_content_hash",
        ),
        CheckConstraint(
            "file_size_bytes > 0",
            name="ck_version_file_size",
        ),
        CheckConstraint(
            "page_count IS NULL OR page_count > 0",
            name="ck_version_page_count",
        ),
        CheckConstraint(
            "status IN ("
            "'pending', 'processing', 'ready', "
            "'published', 'failed')",
            name="ck_version_status",
        ),
        CheckConstraint(
            "NOT is_current OR status = 'published'",
            name="ck_version_current_published",
        ),
        Index(
            "uq_document_current_version",
            "document_id",
            unique=True,
            postgresql_where=text("is_current = true"),
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        primary_key=True,
    )

    document_id: UUID = Field(
        foreign_key="documents.id",
        nullable=False,
        ondelete="RESTRICT",
    )

    version_number: int = Field(
        nullable=False,
    )

    content_hash: str = Field(
        sa_column=Column(
            CHAR(64),
            nullable=False,
        ),
    )

    storage_key: str = Field(
        sa_column=Column(
            Text,
            nullable=False,
        ),
    )

    source_url: str = Field(
        sa_column=Column(
            Text,
            nullable=False,
        ),
    )

    file_size_bytes: int = Field(
        sa_column=Column(
            BigInteger,
            nullable=False,
        ),
    )

    publication_date: date | None = Field(
        default=None,
    )

    fetched_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True),
            nullable=False,
        ),
    )

    verified_at: datetime | None = Field(
        default=None,
        sa_column=Column(
            DateTime(timezone=True),
            nullable=True,
        ),
    )

    page_count: int | None = Field(
        default=None,
    )

    status: str = Field(
        default="pending",
        max_length=30,
        nullable=False,
        sa_column_kwargs={
            "server_default": "pending",
        },
    )

    is_current: bool = Field(
        default=False,
        nullable=False,
        sa_column_kwargs={
            "server_default": false(),
        },
    )

    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(
            DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
        ),
    )

    document: "Document" = Relationship(
        back_populates="versions",
    )
    chunks: list["DocumentChunk"] = Relationship(
    back_populates="version",
    passive_deletes="all",
)