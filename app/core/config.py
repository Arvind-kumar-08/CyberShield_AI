from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):

    # Application configuration
    APP_NAME: str = "CyberShield AI"
    APP_VERSION: str = "1.0.0"
    APP_ENV: Literal[
        "development", "testing", "production"
    ] = "development"

    # PostgreSQL configuration
    DATABASE_URL: str = Field(min_length=1, repr=False)

    # Redis configuration
    REDIS_URL: str = Field(min_length=1, repr=False)
    REDIS_KEY_PREFIX: str = "cybershield:"
    CACHE_TTL: int = Field(default=3600, gt=0)

    # Embedding configuration
    EMBEDDING_DIMENSION: int = Field(default=768, gt=0)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )
    # Database connection pool
    DB_POOL_SIZE: int = Field(default=5, gt=0)
    DB_MAX_OVERFLOW: int = Field(default=10, ge=0)
    DB_POOL_TIMEOUT: int = Field(default=30, gt=0)
    DB_POOL_RECYCLE: int = Field(default=1800, gt=0)
    DB_POOL_PRE_PING: bool = True

    # Redis connection pool
    REDIS_MAX_CONNECTIONS: int = Field(default=20, gt=0)
    REDIS_POOL_TIMEOUT: float = Field(default=2.0, gt=0)
    REDIS_SOCKET_TIMEOUT: float = Field(default=2.0, gt=0)
    REDIS_CONNECT_TIMEOUT: float = Field(default=2.0, gt=0)
    REDIS_HEALTH_CHECK_INTERVAL: int = Field(default=30, ge=0)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()