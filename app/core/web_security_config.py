"""Browser access policy. Origins are exact and never wildcard patterns."""
import ipaddress
import re
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_ENVS = frozenset({"local", "dev", "development", "test", "testing"})
DEV_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")


def validate_origin(value: str, *, local: bool) -> None:
    if (not value or not value.isascii() or any(ch.isspace() for ch in value)
            or any(ch in value for ch in "*\\?#")):
        raise ValueError("Expected an exact browser origin, not a URL pattern")
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise ValueError("Invalid browser origin") from None
    if (parts.scheme not in ("http", "https") or not host or parts.path
            or parts.username is not None or parts.password is not None):
        raise ValueError("Origin must contain only scheme, host and optional port")
    try:
        ip = ipaddress.ip_address(host)
        loopback = ip.is_loopback
        canonical_host = f"[{ip.compressed}]" if ip.version == 6 else str(ip)
    except ValueError:
        if (len(host) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                     for label in host.split("."))):
            raise ValueError("Invalid origin hostname") from None
        loopback = host == "localhost"
        canonical_host = host
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Invalid origin port")
    if port == (80 if parts.scheme == "http" else 443):
        port = None
    canonical = f"{parts.scheme}://{canonical_host}" + (f":{port}" if port is not None else "")
    if value != canonical:
        raise ValueError("Use the canonical browser origin (no default port or trailing slash)")
    if parts.scheme == "http" and not (local and loopback):
        raise ValueError("HTTP origins are allowed only for local loopback development")


class WebSecuritySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_prefix="WEB_SECURITY_",
        extra="ignore", frozen=True, hide_input_in_errors=True, populate_by_name=True,
    )

    app_env: str = Field(default="local", validation_alias="APP_ENV")
    allowed_origins: tuple[str, ...] | None = None
    preflight_max_age: int = Field(default=600, ge=0, le=3600)
    hsts_enabled: bool = False
    hsts_max_age: int = Field(default=31536000, ge=0, le=31536000)

    @field_validator("app_env")
    @classmethod
    def normalize_env(cls, value: str) -> str:
        return value.strip().lower()

    @model_validator(mode="after")
    def validate_origins(self):
        values = self.origins
        if len(values) > 32 or len(set(values)) != len(values):
            raise ValueError("At most 32 distinct browser origins are supported")
        for value in values:
            validate_origin(value, local=self.app_env in LOCAL_ENVS)
        return self

    @property
    def origins(self) -> tuple[str, ...]:
        if self.allowed_origins is not None:
            return self.allowed_origins
        return DEV_ORIGINS if self.app_env in LOCAL_ENVS else ()
