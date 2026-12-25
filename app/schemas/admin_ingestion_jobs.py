"""Admin read contracts for durable ingestion jobs."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

JobStatus = Literal["queued", "running", "awaiting_review", "succeeded", "failed"]
VersionStatus = Literal["pending", "processing", "ready", "published", "failed"]


class JobPreview(BaseModel):
    run_id: str
    chunks_sha256: str
    omitted_pages: list[int]
    gate_passed: bool
    approved_at: datetime | None


class JobView(BaseModel):
    id: UUID
    document_id: UUID
    document_title: str
    source_id: UUID
    source_name: str
    version_id: UUID
    version_number: int = Field(gt=0)
    version_status: VersionStatus
    is_current: bool
    requested_by: UUID
    status: JobStatus
    attempt_count: int = Field(ge=0)
    error_code: str | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    lease_expires_at: datetime | None
    lease_expired: bool
    latest_attempt_elapsed_seconds: float | None = Field(ge=0)
    review_required: bool
    preview: JobPreview | None
    observed_at: datetime


class JobPage(BaseModel):
    items: list[JobView]
    total: int = Field(ge=0)
    limit: int
    offset: int
    observed_at: datetime


class JobCounts(BaseModel):
    queued: int = Field(ge=0)
    running: int = Field(ge=0)
    awaiting_review: int = Field(ge=0)
    succeeded: int = Field(ge=0)
    failed: int = Field(ge=0)


class JobSummary(BaseModel):
    total: int = Field(ge=0)
    counts: JobCounts
    expired_running: int = Field(ge=0)
    observed_at: datetime


class JobMonitoringError(BaseModel):
    error_code: str
    detail: str
    request_id: str
