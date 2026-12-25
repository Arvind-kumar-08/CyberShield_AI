"""Request-body guard settings, separate from the PDF ingestion policy."""
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class RequestLimitSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_prefix="REQUEST_LIMIT_",
        extra="ignore", frozen=True, hide_input_in_errors=True,
    )

    max_body_bytes: int = Field(default=65536, ge=1024, le=1048576)
    body_timeout_seconds: float = Field(default=10.0, ge=0.1, le=120)


@lru_cache(maxsize=1)
def get_request_limit_settings() -> RequestLimitSettings:
    return RequestLimitSettings()
