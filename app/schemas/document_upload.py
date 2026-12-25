from datetime import date
from uuid import UUID
from typing import Literal
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, field_validator

class UploadMetadata(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    source_id: UUID
    title: str = Field(min_length=1, max_length=500)
    source_url: str = Field(min_length=1, max_length=2048)
    language: str = Field(default='en', pattern=r'^[a-z]{2,3}(-[A-Za-z0-9]{2,6})?$', max_length=10)
    jurisdiction: str = Field(default='IN', pattern=r'^[A-Z0-9_-]{2,50}$')
    publication_date: date | None = None


    @field_validator("source_url")
    @classmethod
    def check_url(cls, value: str) -> str:

        value = value.strip().strip("'\"")

        if not value:
            raise ValueError("Source URL cannot be empty")

        if "://" not in value:
            value = f"https://{value}"

        if any(
            char.isspace() or ord(char) < 32
            for char in value
        ) or "\\" in value:
            raise ValueError("Invalid URL")

        parts = urlsplit(value)

        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            raise ValueError("Enter a valid website URL")

        _ = parts.port

        return value

    @field_validator('title')
    @classmethod
    def check_title(cls, v):
        if any(ord(c) < 32 or ord(c) == 127 for c in v):
            raise ValueError('Invalid title')
        return v

class UploadAccepted(BaseModel):
    document_id: UUID
    version_id: UUID
    job_id: UUID
    status: Literal['queued'] = 'queued'
    document_status: Literal['pending'] = 'pending'
    version_number: int = Field(ge=1)
    content_hash: str
    file_size_bytes: int = Field(gt=0)
    page_count: int = Field(gt=0)
