from datetime import datetime
from uuid import UUID, uuid4
from typing import TYPE_CHECKING

from app.models.chunk_category import ChunkCategory

if TYPE_CHECKING:
    from app.models.document_chunk import DocumentChunk

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Text,
    func,
    true,
)

from sqlmodel import Field, Relationship, SQLModel


class FraudCategory(SQLModel, table=True):

    __tablename__ = "fraud_categories"

    __table_args__ = (
        CheckConstraint(
            "length(trim(name)) > 0",
            name="ck_category_name_not_empty",
        ),
        CheckConstraint(
            "slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'",
            name="ck_category_slug_format",
        ),
        CheckConstraint(
            "parent_id IS NULL OR parent_id <> id",
            name="ck_category_not_own_parent",
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        primary_key=True,
    )

    name: str = Field(
        max_length=100,
        nullable=False,
    )

    slug: str = Field(
        max_length=100,
        nullable=False,
        unique=True,
    )

    description: str | None = Field(
        default=None,
        sa_column=Column(
            Text,
            nullable=True,
        ),
    )

    parent_id: UUID | None = Field(
        default=None,
        foreign_key="fraud_categories.id",
        nullable=True,
        index=True,
        ondelete="RESTRICT",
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

    parent: "FraudCategory" = Relationship(
        back_populates="children",
        sa_relationship_kwargs={
            "remote_side": "FraudCategory.id",
        },
    )

    children: list["FraudCategory"] = Relationship(
        back_populates="parent",
        passive_deletes="all",
    )
    chunks: list["DocumentChunk"] = Relationship(
    back_populates="categories",
    link_model=ChunkCategory,
    passive_deletes=True,
)