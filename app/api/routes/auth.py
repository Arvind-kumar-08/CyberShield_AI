"""Local-development auth endpoints. Public deployment is not enabled."""
from fastapi import APIRouter, HTTPException, Response, status

from app.api.auth_dependencies import (
    AuthServiceDep, BearerTokenDep, CurrentUserDep, AdminUserDep, auth_slot,
)
from app.schemas.auth import LoginRequest, LoginResponse, PublicUser, RegisterRequest, RefreshRequest
from app.schemas.error import ErrorResponse
from starlette.requests import Request
from app.api.rate_limits import enforce_auth_limit
from app.services.auth.auth_service import AuthService, DuplicateEmail, InvalidCredentials


router = APIRouter(prefix="/auth", tags=["Authentication"])


# The project central handlers sanitize the response details for all errors.
@router.post(
    "/register", response_model=PublicUser, status_code=status.HTTP_201_CREATED,
    responses={429: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 422: {"model": ErrorResponse},
               503: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
def register(request: Request, payload: RegisterRequest, response: Response, service: AuthServiceDep) -> PublicUser:
    enforce_auth_limit(request, "register")
    response.headers["Cache-Control"] = "no-store"
    with auth_slot():
        try:
            return service.register(payload)
        except DuplicateEmail:
            raise HTTPException(409, detail="Registration conflict.") from None


@router.post(
    "/login", response_model=LoginResponse,
    responses={429: {"model": ErrorResponse}, 401: {"model": ErrorResponse}, 422: {"model": ErrorResponse},
               503: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
def login(request: Request, payload: LoginRequest, response: Response, service: AuthServiceDep) -> LoginResponse:
    enforce_auth_limit(request, "login")
    response.headers["Cache-Control"] = "no-store"
    with auth_slot():
        try:
            return service.login(payload)
        except InvalidCredentials:
            raise HTTPException(401, detail="Invalid credentials.",
                                headers={"WWW-Authenticate": "Bearer"}) from None


@router.post(
    "/refresh", response_model=LoginResponse,
    responses={429: {"model": ErrorResponse}, 401: {"model": ErrorResponse}, 422: {"model": ErrorResponse},
               503: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
def refresh(request: Request, payload: RefreshRequest, response: Response, service: AuthServiceDep) -> LoginResponse:
    enforce_auth_limit(request, "refresh")
    response.headers["Cache-Control"] = "no-store"
    with auth_slot():
        try:
            return service.refresh(payload)
        except InvalidCredentials:
            raise HTTPException(401, detail="Invalid credentials.",
                                headers={"WWW-Authenticate": "Bearer"}) from None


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

@router.get(
    "/me", response_model=PublicUser,
    responses={401: {"model": ErrorResponse}, 503: {"model": ErrorResponse},
               500: {"model": ErrorResponse}},
)
def me(user: CurrentUserDep) -> PublicUser:
    return user


@router.get(
    "/admin-check", response_model=PublicUser,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse},
               503: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
def admin_check(user: AdminUserDep) -> PublicUser:
    """Local RBAC verification endpoint; no administrative mutation."""
    return user
