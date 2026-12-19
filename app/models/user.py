from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint, Column, DateTime, String, Text,
    UniqueConstraint, func, text, true,
)
from sqlmodel import Field, SQLModel


class User(SQLModel, table=True):
    __tablename__ = "users"

    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint(
            "length(email) > 0 AND email = lower(trim(email))",
            name="ck_users_email_normalized",
        ),
        CheckConstraint(
            "length(trim(full_name)) > 0",
            name="ck_users_full_name_not_empty",
        ),
        CheckConstraint(
            "length(trim(password_hash)) > 0",
            name="ck_users_password_hash_not_empty",
        ),
        CheckConstraint(
            "role IN ('user', 'admin')",
            name="ck_users_role",
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    email: str = Field(max_length=254, nullable=False)
    full_name: str = Field(max_length=150, nullable=False)

    # Never expose this table model directly as an API response.
    password_hash: str = Field(
        repr=False,
        sa_column=Column(Text, nullable=False),
    )
    role: str = Field(
        default="user",
        sa_column=Column(String(20), nullable=False, server_default=text("'user'")),
    )
    is_active: bool = Field(
        default=True,
        nullable=False,
        sa_column_kwargs={"server_default": true()},
    )
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(
            DateTime(timezone=True), nullable=False,
            server_default=func.now(), onupdate=func.now(),
        ),
    )
