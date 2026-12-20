"""Reusable authentication and authorization dependencies (local development)."""
from contextlib import contextmanager
from threading import BoundedSemaphore
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError, TimeoutError as DBPoolTimeout

from app.core.auth_config import get_auth_settings
from app.core.security import MAX_ACCESS_TOKEN_LENGTH
from app.core.config import settings
from app.db.database import engine
from app.schemas.auth import PublicUser
from app.services.auth.auth_service import AuthService, InvalidCredentials


# Shared by sync handlers within a worker. Not a distributed rate limiter.
_AUTH_SLOTS = BoundedSemaphore(2)


def get_auth_service() -> AuthService:
    environment = str(getattr(settings.APP_ENV, "value", settings.APP_ENV)).lower()
    if environment not in {"local", "development", "dev", "test", "testing"}:
        raise HTTPException(503, detail="Authentication not enabled in this environment.")
    try:
        config = get_auth_settings()
    except ValidationError:
        raise HTTPException(503, detail="Authentication is unavailable.") from None
    return AuthService(engine, config)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


@contextmanager
def auth_slot():
    if not _AUTH_SLOTS.acquire(blocking=False):
        raise HTTPException(503, detail="Authentication busy.", headers={"Retry-After": "1"})
    try:
        yield
    except (OperationalError, DBPoolTimeout):
        raise HTTPException(503, detail="Authentication is unavailable.") from None
    finally:
        _AUTH_SLOTS.release()


bearer_scheme = HTTPBearer(auto_error=False, scheme_name="CyberShieldAccessToken")


def get_bearer_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(bearer_scheme)],
) -> str:
    """Read a single Bearer header; cryptographic verification is in service."""
    if (len(request.headers.getlist("authorization")) != 1
            or credentials is None
            or credentials.scheme.casefold() != "bearer"
            or not credentials.credentials
            or len(credentials.credentials) > MAX_ACCESS_TOKEN_LENGTH
            or any(ch.isspace() for ch in credentials.credentials)):
        raise HTTPException(401, detail="Invalid credentials.",
                            headers={"WWW-Authenticate": "Bearer"})
    return credentials.credentials


BearerTokenDep = Annotated[str, Depends(get_bearer_token)]


def get_current_user(
    response: Response,
    token: BearerTokenDep,
    service: AuthServiceDep,
) -> PublicUser:
    """Authenticate on each protected request; never cache across requests."""
    response.headers["Cache-Control"] = "no-store"
    with auth_slot():
        try:
            return service.authenticate(token)
        except InvalidCredentials:
            raise HTTPException(401, detail="Invalid credentials.",
                                headers={"WWW-Authenticate": "Bearer"}) from None


CurrentUserDep = Annotated[PublicUser, Depends(get_current_user)]


def require_admin(user: CurrentUserDep) -> PublicUser:
    """Deny by default. Use the database role, not token or client input."""
    if user.role != "admin":
        raise HTTPException(403, detail="Access is forbidden.")
    return user


AdminUserDep = Annotated[PublicUser, Depends(require_admin)]
