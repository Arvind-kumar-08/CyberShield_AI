from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import CheckConstraint, Column, DateTime, Index, UniqueConstraint, func
from sqlmodel import Field, SQLModel
from sqlalchemy.dialects.postgresql import JSONB

class IngestionJob(SQLModel, table=True):
    __tablename__ = 'ingestion_jobs'
    __table_args__ = (
        UniqueConstraint('version_id', name='uq_ingestion_job_version'),
        CheckConstraint("status IN ('queued','running','awaiting_review','succeeded','failed')", name='ck_ingestion_job_status'),
        CheckConstraint('attempt_count >= 0', name='ck_ingestion_job_attempts'),
        Index('ix_ingestion_jobs_status_created_at', 'status', 'created_at'),
        Index('ix_ingestion_jobs_status_lease', 'status', 'lease_expires_at'),
        CheckConstraint("(status = 'running' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status <> 'running' AND lease_token IS NULL AND lease_expires_at IS NULL)", name='ck_ingestion_job_lease'),
        CheckConstraint("(preview_run_id IS NULL AND preview_chunks_sha256 IS NULL AND preview_omitted_pages IS NULL AND preview_gate_passed IS NULL AND preview_approved_at IS NULL) OR (preview_run_id IS NOT NULL AND preview_chunks_sha256 IS NOT NULL AND preview_omitted_pages IS NOT NULL AND preview_gate_passed IS NOT NULL AND jsonb_typeof(preview_omitted_pages) = 'array' AND (preview_approved_at IS NULL OR preview_gate_passed))", name='ck_ingestion_job_preview'),
        CheckConstraint("status <> 'awaiting_review' OR (preview_run_id IS NOT NULL AND preview_gate_passed IS TRUE AND preview_omitted_pages <> '[]'::jsonb AND preview_approved_at IS NULL)", name='ck_ingestion_job_review'),
    )
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    version_id: UUID = Field(foreign_key='document_versions.id', nullable=False, ondelete='RESTRICT')
    requested_by: UUID = Field(foreign_key='users.id', nullable=False, ondelete='RESTRICT')
    status: str = Field(default='queued', max_length=20, nullable=False, sa_column_kwargs={'server_default':'queued'})
    attempt_count: int = Field(default=0, nullable=False, sa_column_kwargs={'server_default':'0'})
    error_code: str | None = Field(default=None, max_length=100)
    created_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()))
    updated_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()))
    lease_token: UUID | None = Field(default=None)
    lease_expires_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    started_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    finished_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    preview_run_id: str | None = Field(default=None, max_length=32)
    preview_chunks_sha256: str | None = Field(default=None, max_length=64)
    preview_omitted_pages: list[int] | None = Field(default=None, sa_column=Column(JSONB(none_as_null=True), nullable=True))
    preview_gate_passed: bool | None = Field(default=None)
    preview_approved_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
