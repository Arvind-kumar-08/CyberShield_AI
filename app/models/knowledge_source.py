from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Column, DateTime, Text, func, true
from sqlmodel import Field, SQLModel
from typing import TYPE_CHECKING

from sqlmodel import Relationship

if TYPE_CHECKING:
    from app.models.document import Document

class KnowledgeSource(SQLModel, table=True):

    __tablename__ = "knowledge_sources"

    id: UUID = Field(
        default_factory=uuid4,
        primary_key=True,
    )

    name: str = Field(
        max_length=150,
        nullable=False,
        unique=True,
    )

    website_url: str = Field(
        sa_column=Column(
            Text,
            nullable=False,
        ),
    )

    description: str | None = Field(
        default=None,
        sa_column=Column(
            Text,
            nullable=True,
        ),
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
    documents: list["Document"] = Relationship(
    back_populates="source",
    passive_deletes="all",
)