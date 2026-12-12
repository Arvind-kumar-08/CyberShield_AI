from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    func,
    text,
)

from sqlmodel import Field, SQLModel


class KnowledgeBaseState(SQLModel, table=True):

    __tablename__ = "knowledge_base_state"

    __table_args__ = (
        CheckConstraint(
            "id = 1",
            name="ck_kb_state_singleton",
        ),
        CheckConstraint(
            "revision >= 1",
            name="ck_kb_state_revision_positive",
        ),
    )

    id: int = Field(
        default=1,
        primary_key=True,
        sa_column_kwargs={
            "autoincrement": False,
        },
    )

    revision: int = Field(
        default=1,
        sa_column=Column(
            BigInteger,
            nullable=False,
            server_default=text("1"),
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