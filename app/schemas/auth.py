"""Public authentication request/response contracts."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.core.passwords import MAX_RAW_PASSWORD_LENGTH, validate_new_password


def normalize_email(value: str) -> str:
    """Case-insensitive account identifiers; ASCII/local + IDNA domain."""
    try:
        validated = validate_email(
            value.strip(), check_deliverability=False, allow_smtputf8=False,
        )
    except EmailNotValidError:
        raise ValueError("Invalid email address.") from None
    email = validated.ascii_email
    if email is None or not 1 <= len(email) <= 254:
        raise ValueError("Invalid email address.")
    return email.lower()


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True,
                              frozen=True)

    email: str = Field(min_length=1, max_length=512, json_schema_extra={"format": "email"})
    password: SecretStr = Field(min_length=1, max_length=MAX_RAW_PASSWORD_LENGTH)

    @field_validator("email")
    @classmethod
    def normalized_email(cls, value: str) -> str:
        return normalize_email(value)


class RegisterRequest(LoginRequest):
    full_name: str = Field(min_length=1, max_length=150)

    @field_validator("full_name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("Invalid full name.")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Invalid full name.") from None
        return value

    @field_validator("password")
    @classmethod
    def new_password_policy(cls, value: SecretStr) -> SecretStr:
        return SecretStr(validate_new_password(value.get_secret_value()))


class PublicUser(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    email: str
    full_name: str
    role: Literal["user", "admin"]
    is_active: bool


class LoginResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    user: PublicUser
    access_token: str = Field(min_length=1, repr=False)
    refresh_token: str = Field(min_length=1, repr=False)
    token_type: Literal["bearer"] = "bearer"
    access_expires_at: datetime
    session_expires_at: datetime


class RefreshRequest(BaseModel):
    """Opaque bearer credential. Format verification belongs to security.py."""
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True,
                              frozen=True)

    refresh_token: SecretStr = Field(min_length=1, max_length=512)
