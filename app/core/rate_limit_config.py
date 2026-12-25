"""Independent, validated rate limiting settings."""
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class RateLimitSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_prefix="RATE_LIMIT_",
        extra="ignore", frozen=True, hide_input_in_errors=True,
    )

    enabled: bool = True
    rag_requests: int = Field(default=10, ge=1, le=10000)
    rag_window_seconds: int = Field(default=60, ge=1, le=86400)
    login_requests: int = Field(default=10, ge=1, le=10000)
    login_window_seconds: int = Field(default=60, ge=1, le=86400)
    register_requests: int = Field(default=5, ge=1, le=10000)
    register_window_seconds: int = Field(default=300, ge=1, le=86400)
    refresh_requests: int = Field(default=30, ge=1, le=10000)
    refresh_window_seconds: int = Field(default=60, ge=1, le=86400)


@lru_cache(maxsize=1)
def get_rate_limit_settings() -> RateLimitSettings:
    return RateLimitSettings()
