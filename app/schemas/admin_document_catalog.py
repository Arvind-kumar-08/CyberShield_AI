"""Read-only admin document catalog contracts."""
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

VersionStatus = Literal["pending", "processing", "ready", "published", "failed"]
JobStatus = Literal["queued", "running", "awaiting_review", "succeeded", "failed"]


class VersionSummary(BaseModel):
    id: UUID
    version_number: int = Field(gt=0)
    status: VersionStatus
    is_current: bool
    page_count: int | None
    file_size_bytes: int = Field(gt=0)
    created_at: datetime
    chunk_count: int = Field(ge=0)
    embedded_chunk_count: int = Field(ge=0)
    job_id: UUID | None
    job_status: JobStatus | None


class VersionDetail(VersionSummary):
    document_id: UUID
    content_hash: str
    source_url: str
    publication_date: date | None
    fetched_at: datetime
    verified_at: datetime | None


class DocumentSummary(BaseModel):
    id: UUID
    source_id: UUID
    source_name: str
    source_is_active: bool
    title: str
    source_url: str
    document_type: Literal["pdf", "html", "json"]
    language: str
    jurisdiction: str
    is_active: bool
    created_at: datetime
    updated_at: datetime
    version_count: int = Field(ge=0)
    current_version_id: UUID | None
    latest_version: VersionSummary | None


class DocumentPage(BaseModel):
    items: list[DocumentSummary]
    total: int = Field(ge=0)
    limit: int
    offset: int


class VersionPage(BaseModel):
    document_id: UUID
    items: list[VersionDetail]
    total: int = Field(ge=0)
    limit: int
    offset: int


class CatalogError(BaseModel):
    error_code: str
    detail: str
    request_id: str
