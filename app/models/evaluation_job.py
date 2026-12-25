"""Durable evaluation queue. Deleting a target version deletes its jobs."""
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import CheckConstraint, Column, DateTime, Index, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

class EvaluationJob(SQLModel, table=True):
    __tablename__ = "evaluation_jobs"
    __table_args__ = (
        UniqueConstraint("version_id", "profile", "run_key", name="uq_eval_job_identity"),
        CheckConstraint("status IN ('queued','running','needs_review','completed','failed','canceled')", name="ck_eval_status"),
        CheckConstraint("attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10 AND attempt_count <= max_attempts", name="ck_eval_attempts"),
        CheckConstraint("(status='running' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status<>'running' AND lease_token IS NULL AND lease_expires_at IS NULL)", name="ck_eval_lease"),
        CheckConstraint("(status IN ('needs_review','completed','failed','canceled')) = (finished_at IS NOT NULL)", name="ck_eval_finished"),
        CheckConstraint("profile ~ '^[a-z0-9][a-z0-9_-]{0,63}$' AND run_key ~ '^[a-z0-9][a-z0-9_-]{0,63}$'", name="ck_eval_keys"),
        CheckConstraint("(scope_sha256 IS NULL AND dataset_sha256 IS NULL) OR (scope_sha256 IS NOT NULL AND dataset_sha256 IS NOT NULL AND scope_sha256 ~ '^[0-9a-f]{64}$' AND dataset_sha256 ~ '^[0-9a-f]{64}$')", name="ck_eval_input_digests"),
        CheckConstraint("report_sha256 IS NULL OR report_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eval_report_digest"),
        CheckConstraint("summary IS NULL OR jsonb_typeof(summary)='object'", name="ck_eval_summary"),
        CheckConstraint("report IS NULL OR (status IN ('completed','needs_review') AND jsonb_typeof(report)='object' AND octet_length(report::text)<=131072)", name="ck_eval_report_payload"),
        CheckConstraint("(status IN ('completed','needs_review') AND scope_sha256 IS NOT NULL AND dataset_sha256 IS NOT NULL AND report_sha256 IS NOT NULL AND summary IS NOT NULL AND error_code IS NULL) OR (status NOT IN ('completed','needs_review') AND report_sha256 IS NULL AND summary IS NULL)", name="ck_eval_result"),
        CheckConstraint("error_code IS NULL OR error_code ~ '^[a-z][a-z0-9_]{0,99}$'", name="ck_eval_error"),
        Index("ix_eval_job_ready", "status", "available_at", "created_at"),
        Index("ix_eval_job_lease", "status", "lease_expires_at"),
        Index("ix_eval_job_ingestion", "ingestion_job_id"),
    )
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    version_id: UUID = Field(foreign_key="document_versions.id", nullable=False, ondelete="CASCADE")
    ingestion_job_id: UUID | None = Field(default=None, foreign_key="ingestion_jobs.id", ondelete="SET NULL")
    profile: str = Field(max_length=64, nullable=False)
    run_key: str = Field(max_length=64, nullable=False)
    status: str = Field(default="queued", max_length=20, nullable=False, sa_column_kwargs={"server_default":"queued"})
    attempt_count: int = Field(default=0, nullable=False, sa_column_kwargs={"server_default":"0"})
    max_attempts: int = Field(default=3, nullable=False, sa_column_kwargs={"server_default":"3"})
    lease_token: UUID | None = Field(default=None)
    lease_expires_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    available_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True),nullable=False,server_default=func.now()))
    created_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True),nullable=False,server_default=func.now()))
    updated_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True),nullable=False,server_default=func.now()))
    started_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True),nullable=True))
    finished_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True),nullable=True))
    error_code: str | None = Field(default=None,max_length=100)
    scope_sha256: str | None = Field(default=None,max_length=64)
    dataset_sha256: str | None = Field(default=None,max_length=64)
    report_sha256: str | None = Field(default=None,max_length=64)
    summary: dict | None = Field(default=None,sa_column=Column(JSONB(none_as_null=True),nullable=True))
    report: dict | None = Field(default=None,sa_column=Column(JSONB(none_as_null=True),nullable=True))
