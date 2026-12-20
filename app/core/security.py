"""JWT access-token and opaque refresh-token primitives.

Cryptographic validation is NOT session validation. Every protected route
must separately check the active user and the matching, unexpired, unrevoked
database session. Never log or serialize token dataclasses indiscriminately.
"""
import hashlib
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import jwt

from app.core.auth_config import AuthSettings, decode_random_secret


ACCESS_ALGORITHM = "HS256"
ACCESS_HEADER_TYPE = "cybershield-access+jwt"
ACCESS_TOKEN_TYPE = "access"
MAX_ACCESS_TOKEN_LENGTH = 2048
_REQUIRED_CLAIMS = frozenset({"iss", "aud", "sub", "sid", "jti", "iat", "nbf", "exp", "token_type"})
_COMPACT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


class InvalidAccessToken(ValueError):
    """Safe, generic error; never includes raw JWT."""
    def __init__(self):
        super().__init__("Invalid access token.")


class ExpiredAccessToken(InvalidAccessToken):
    """Cryptographically verified token reported expired by JWT library."""
    def __init__(self):
        ValueError.__init__(self, "Access token expired.")


class InvalidRefreshToken(ValueError):
    def __init__(self):
        super().__init__("Invalid refresh token.")


@dataclass(frozen=True)
class IssuedAccessToken:
    token: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class AccessTokenClaims:
    user_id: UUID
    session_id: UUID
    token_id: UUID
    issued_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class IssuedRefreshToken:
    raw_token: str = field(repr=False)
    token_hash: str = field(repr=False)


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware datetime required.")
    return value.astimezone(timezone.utc)


def _uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise InvalidAccessToken()
    try:
        result = UUID(value)
    except ValueError:
        raise InvalidAccessToken() from None
    if str(result) != value or result.int == 0:
        raise InvalidAccessToken()
    return result


def calculate_session_expiry(settings: AuthSettings, *, now: datetime | None = None) -> datetime:
    issued = _utc(now) if now is not None else datetime.now(timezone.utc)
    return issued + timedelta(days=settings.session_days)


def create_access_token(
    user_id: UUID, session_id: UUID, session_expires_at: datetime,
    *, settings: AuthSettings, now: datetime | None = None,
) -> IssuedAccessToken:
    if not isinstance(user_id, UUID) or not isinstance(session_id, UUID) or not user_id.int or not session_id.int:
        raise ValueError("Valid user and session UUIDs required.")
    issued = _utc(now) if now is not None else datetime.now(timezone.utc)
    expires = min(
        issued + timedelta(minutes=settings.access_token_minutes),
        _utc(session_expires_at),
    )
    iat, exp = int(issued.timestamp()), int(expires.timestamp())
    if exp <= iat:
        raise ValueError("Session is expired or too close to expiry.")
    payload = {
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "sub": str(user_id),
        "sid": str(session_id),
        "jti": str(uuid4()),
        "iat": iat,
        "nbf": iat,
        "exp": exp,
        "token_type": ACCESS_TOKEN_TYPE,
    }
    token = jwt.encode(payload, settings.signing_key(), algorithm=ACCESS_ALGORITHM,
                       headers={"typ": ACCESS_HEADER_TYPE})
    return IssuedAccessToken(token=token, expires_at=datetime.fromtimestamp(exp, timezone.utc))


def decode_access_token(token: str, *, settings: AuthSettings) -> AccessTokenClaims:
    if not isinstance(token, str) or len(token) > MAX_ACCESS_TOKEN_LENGTH or _COMPACT.fullmatch(token) is None:
        raise InvalidAccessToken()
    try:
        header = jwt.get_unverified_header(token)
        # Untrusted header only filters acceptable format, never selects a key.
        if header != {"alg": ACCESS_ALGORITHM, "typ": ACCESS_HEADER_TYPE}:
            raise InvalidAccessToken()
        claims = jwt.decode(
            token,
            settings.signing_key(),
            algorithms=[ACCESS_ALGORITHM],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            leeway=0,
            options={
                "require": sorted(_REQUIRED_CLAIMS),
                "verify_signature": True, "verify_exp": True,
                "verify_iat": True, "verify_nbf": True,
                "verify_aud": True, "verify_iss": True,
                "strict_aud": True,
            },
        )
        # Strict app-level contract beyond PyJWT's general-purpose validation.
        if set(claims) != _REQUIRED_CLAIMS or claims["token_type"] != ACCESS_TOKEN_TYPE:
            raise InvalidAccessToken()
        if any(type(claims[k]) is not int for k in ("iat", "nbf", "exp")):
            raise InvalidAccessToken()
        iat, nbf, exp = claims["iat"], claims["nbf"], claims["exp"]
        if not (0 < iat == nbf < exp <= iat + settings.access_token_minutes * 60):
            raise InvalidAccessToken()
        return AccessTokenClaims(
            user_id=_uuid(claims["sub"]),
            session_id=_uuid(claims["sid"]),
            token_id=_uuid(claims["jti"]),
            issued_at=datetime.fromtimestamp(iat, timezone.utc),
            expires_at=datetime.fromtimestamp(exp, timezone.utc),
        )
    except jwt.ExpiredSignatureError:
        raise ExpiredAccessToken() from None
    except InvalidAccessToken:
        raise
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError, OSError, RecursionError):
        raise InvalidAccessToken() from None


def hash_refresh_token(raw_token: str) -> str:
    """Hash the canonical 43-character ASCII bearer token, not a password."""
    try:
        decode_random_secret(raw_token)
    except ValueError:
        raise InvalidRefreshToken() from None
    return hashlib.sha256(raw_token.encode("ascii")).hexdigest()


def generate_refresh_token() -> IssuedRefreshToken:
    raw_token = secrets.token_urlsafe(32)
    return IssuedRefreshToken(raw_token=raw_token, token_hash=hash_refresh_token(raw_token))
