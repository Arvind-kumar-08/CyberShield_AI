"""Local-development auth endpoints. Public deployment is not enabled."""
from contextlib import contextmanager
from threading import BoundedSemaphore
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError, TimeoutError as DBPoolTimeout

from app.core.auth_config import get_auth_settings
from app.core.security import MAX_ACCESS_TOKEN_LENGTH
from app.core.config import settings
from app.db.database import engine
from app.schemas.auth import LoginRequest, LoginResponse, PublicUser, RegisterRequest, RefreshRequest
from app.schemas.error import ErrorResponse
from app.services.auth.auth_service import AuthService, DuplicateEmail, InvalidCredentials


router = APIRouter(prefix="/auth", tags=["Authentication"])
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


# The project central handlers sanitize the response details for all errors.
@router.post(
    "/register", response_model=PublicUser, status_code=status.HTTP_201_CREATED,
    responses={409: {"model": ErrorResponse}, 422: {"model": ErrorResponse},
               503: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
def register(payload: RegisterRequest, response: Response, service: AuthServiceDep) -> PublicUser:
    response.headers["Cache-Control"] = "no-store"
    with auth_slot():
        try:
            return service.register(payload)
        except DuplicateEmail:
            raise HTTPException(409, detail="Registration conflict.") from None


@router.post(
    "/login", response_model=LoginResponse,
    responses={401: {"model": ErrorResponse}, 422: {"model": ErrorResponse},
               503: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
def login(payload: LoginRequest, response: Response, service: AuthServiceDep) -> LoginResponse:
    response.headers["Cache-Control"] = "no-store"
    with auth_slot():
        try:
            return service.login(payload)
        except InvalidCredentials:
            raise HTTPException(401, detail="Invalid credentials.",
                                headers={"WWW-Authenticate": "Bearer"}) from None


@router.post(
    "/refresh", response_model=LoginResponse,
    responses={401: {"model": ErrorResponse}, 422: {"model": ErrorResponse},
               503: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
def refresh(payload: RefreshRequest, response: Response, service: AuthServiceDep) -> LoginResponse:
    response.headers["Cache-Control"] = "no-store"
    with auth_slot():
        try:
            return service.refresh(payload)
        except InvalidCredentials:
            raise HTTPException(401, detail="Invalid credentials.",
                                headers={"WWW-Authenticate": "Bearer"}) from None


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


def _logout(service: AuthService, token: str, *, all_sessions: bool) -> Response:
    with auth_slot():
        try:
            service.logout(token, all_sessions=all_sessions)
        except InvalidCredentials:
            raise HTTPException(401, detail="Invalid credentials.",
                                headers={"WWW-Authenticate": "Bearer"}) from None
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post(
    "/logout", status_code=204, response_class=Response, response_model=None,
    responses={401: {"model": ErrorResponse}, 503: {"model": ErrorResponse},
               500: {"model": ErrorResponse}},
)
def logout(token: BearerTokenDep, service: AuthServiceDep) -> Response:
    return _logout(service, token, all_sessions=False)


@router.post(
    "/logout-all", status_code=204, response_class=Response, response_model=None,
    responses={401: {"model": ErrorResponse}, 503: {"model": ErrorResponse},
               500: {"model": ErrorResponse}},
)
def logout_all(token: BearerTokenDep, service: AuthServiceDep) -> Response:
    return _logout(service, token, all_sessions=True)
