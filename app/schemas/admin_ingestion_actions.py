from typing import Literal
from uuid import UUID
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

class RetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: AwareDatetime

class ApproveRequest(RetryRequest):
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    chunks_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    reviewed_pages: list[int] = Field(min_length=1, max_length=10000)
    @field_validator("reviewed_pages", mode="before")
    @classmethod
    def pages(cls, value):
        if not isinstance(value,list) or any(type(n) is not int or n < 1 for n in value) or len(set(value)) != len(value):
            raise ValueError("Pages must be unique positive integers")
        return sorted(value)

class ReviewView(BaseModel):
    job_id: UUID
    version_id: UUID
    updated_at: AwareDatetime
    run_id: str
    chunks_sha256: str
    omitted_pages: list[int]
    page_count: int
    accepted_chunks: int
    quality_gate_passed: Literal[True] = True

class ActionView(BaseModel):
    job_id: UUID
    version_id: UUID
    status: Literal["queued"] = "queued"
    version_status: Literal["pending"] = "pending"
    updated_at: AwareDatetime
    action: Literal["approve","retry"]
