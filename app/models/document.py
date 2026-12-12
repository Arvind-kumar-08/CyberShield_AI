from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Text,
    func,
    true,
)

from sqlmodel import Field, Relationship, SQLModel


if TYPE_CHECKING:
    from app.models.knowledge_source import KnowledgeSource
    from app.models.document_version import DocumentVersion

class Document(SQLModel, table=True):

    __tablename__ = "documents"

    __table_args__ = (
        CheckConstraint(
            "document_type IN ('pdf', 'html', 'json')",
            name="ck_documents_document_type",
        ),
        CheckConstraint(
            "length(trim(title)) > 0",
            name="ck_documents_title_not_empty",
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        primary_key=True,
    )

    source_id: UUID = Field(
        foreign_key="knowledge_sources.id",
        nullable=False,
        index=True,
        ondelete="RESTRICT",
    )

    title: str = Field(
        max_length=500,
        nullable=False,
    )

    source_url: str = Field(
        sa_column=Column(
            Text,
            nullable=False,
        ),
    )

    document_type: str = Field(
        default="pdf",
        max_length=30,
        nullable=False,
    )

    language: str = Field(
        default="en",
        max_length=10,
        nullable=False,
    )

    jurisdiction: str = Field(
        default="IN",
        max_length=50,
        nullable=False,
    )

    is_active: bool = Field(
        default=True,
        nullable=False,
        sa_column_kwargs={
            "server_default": true(),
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

    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(
            DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
            onupdate=func.now(),
        ),
    )

    # ORM relationship
    source: "KnowledgeSource" = Relationship(
        back_populates="documents",
    )
    versions: list["DocumentVersion"] = Relationship(
    back_populates="document",
    passive_deletes="all",
)