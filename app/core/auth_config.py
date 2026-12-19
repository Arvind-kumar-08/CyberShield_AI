"""Authentication settings, deliberately independent of RAG settings."""
import base64
import binascii
from functools import lru_cache
import re

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def decode_random_secret(value: str) -> bytes:
    """Accept exactly a canonical base64url encoding of 32 bytes."""
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", value) is None:
        raise ValueError("Expected a 32-byte base64url secret.")
    try:
        raw = base64.b64decode(value + "=", altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("Invalid base64url secret.") from None
    if len(raw) != 32 or base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != value:
        raise ValueError("Expected a canonical 32-byte base64url secret.")
    return raw


class AuthSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="AUTH_",
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,
        frozen=True,
    )

    jwt_secret: SecretStr
    jwt_issuer: str = Field(default="cybershield-ai", min_length=1, max_length=128)
    jwt_audience: str = Field(default="cybershield-api", min_length=1, max_length=128)
    access_token_minutes: int = Field(default=15, ge=1, le=60)
    session_days: int = Field(default=30, ge=1, le=90)

    @field_validator("jwt_secret")
    @classmethod
    def validate_key(cls, value: SecretStr) -> SecretStr:
        decode_random_secret(value.get_secret_value())
        # Format/length checks cannot certify entropy. Generate using secrets.
        return value

    @field_validator("jwt_issuer", "jwt_audience")
    @classmethod
    def no_whitespace(cls, value: str) -> str:
        if any(ch.isspace() for ch in value):
            raise ValueError("Issuer and audience must not contain whitespace.")
        return value

    def signing_key(self) -> bytes:
        return decode_random_secret(self.jwt_secret.get_secret_value())


@lru_cache(maxsize=1)
def get_auth_settings() -> AuthSettings:
    """Lazy validation; call once at application startup in a later phase."""
    return AuthSettings()
