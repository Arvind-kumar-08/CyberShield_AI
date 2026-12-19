from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint, Column, DateTime, Index, UniqueConstraint, func, text,
)
from sqlmodel import Field, SQLModel


class RefreshToken(SQLModel, table=True):
    __tablename__ = "refresh_tokens"

    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_refresh_tokens_token_hash"),
        # SHA-256 digest of a cryptographically random opaque token.
        CheckConstraint(
            "token_hash ~ '^[0-9a-f]{64}$'",
            name="ck_refresh_tokens_hash_format",
        ),
        CheckConstraint("expires_at > created_at", name="ck_refresh_tokens_expiry"),
        CheckConstraint(
            "used_at IS NULL OR (used_at >= created_at AND used_at < expires_at)",
            name="ck_refresh_tokens_used_at",
        ),
        Index("ix_refresh_tokens_session_id", "session_id"),
        # Expired or revoked sessions still need validation in the service.
        Index(
            "uq_refresh_tokens_unconsumed_session",
            "session_id",
            unique=True,
            postgresql_where=text("used_at IS NULL"),
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    session_id: UUID = Field(
        foreign_key="auth_sessions.id",
        ondelete="CASCADE",
        nullable=False,
    )
    token_hash: str = Field(max_length=64, nullable=False, repr=False)
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    expires_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    used_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True),
    )
