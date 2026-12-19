"""Synchronous registration/login with explicit transaction ownership."""
from datetime import datetime, timezone

from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.auth_config import AuthSettings
from app.core.passwords import (
    hash_password, initialize_password_security, verify_and_rehash_password,
    verify_missing_user_password,
)
from app.core.security import (
    calculate_session_expiry, create_access_token, generate_refresh_token,
)
from app.models import User, AuthSession, RefreshToken
from app.schemas.auth import LoginRequest, LoginResponse, PublicUser, RegisterRequest


class DuplicateEmail(ValueError):
    """The database uniqueness constraint rejected a registration."""


class InvalidCredentials(ValueError):
    """Missing, inactive, incorrect or concurrently changed credentials."""


def _public_user(user: User) -> PublicUser:
    # Explicit allowlist: do not serialize SQLModel's password_hash.
    return PublicUser(
        id=user.id, email=user.email, full_name=user.full_name,
        role=user.role, is_active=user.is_active,
    )


class AuthService:
    def __init__(self, engine: Engine, settings: AuthSettings):
        self.engine = engine
        self.settings = settings

    def register(self, request: RegisterRequest) -> PublicUser:
        # Compute outside a transaction. The unique constraint is authoritative,
        # including for concurrent registration attempts.
        digest = hash_password(request.password.get_secret_value())
        try:
            with Session(self.engine) as session, session.begin():
                user = User(
                    email=request.email, full_name=request.full_name,
                    password_hash=digest, role="user", is_active=True,
                )
                session.add(user)
                session.flush()
                public_user = _public_user(user)
            # Context exit committed; only now return to the caller.
            return public_user
        except IntegrityError as exc:
            diag = getattr(exc.orig, "diag", None)
            if getattr(diag, "constraint_name", None) == "uq_users_email":
                raise DuplicateEmail("Registration conflict.") from None
            raise

    def login(self, request: LoginRequest) -> LoginResponse:
        password = request.password.get_secret_value()
        # Warm once for both known and unknown users, inside route's work limit.
        initialize_password_security()

        # Snapshot only what's needed, then release connection and read transaction.
        with Session(self.engine) as session:
            user = session.exec(select(User).where(User.email == request.email)).one_or_none()
            snapshot = None if user is None else (user.id, user.password_hash, user.is_active)

        if snapshot is None or not snapshot[2]:
            verify_missing_user_password(password)
            raise InvalidCredentials("Invalid credentials.")

        user_id, old_hash, _ = snapshot
        valid, replacement = verify_and_rehash_password(password, old_hash)
        if not valid:
            raise InvalidCredentials("Invalid credentials.")

        # Recheck under a row lock; do not persist a rehash or issue tokens
        # using a credential check invalidated by a concurrent password change.
        with Session(self.engine) as session, session.begin():
            user = session.exec(
                select(User).where(User.id == user_id).with_for_update()
            ).one_or_none()
            if (user is None or not user.is_active or user.email != request.email
                    or user.password_hash != old_hash):
                raise InvalidCredentials("Invalid credentials.")

            if replacement is not None:
                user.password_hash = replacement

            now = datetime.now(timezone.utc)
            expires = calculate_session_expiry(self.settings, now=now)
            auth_session = AuthSession(
                user_id=user.id, created_at=now, last_used_at=now, expires_at=expires,
            )
            session.add(auth_session)
            session.flush()

            refresh = generate_refresh_token()
            session.add(RefreshToken(
                session_id=auth_session.id, token_hash=refresh.token_hash,
                created_at=now, expires_at=expires,
            ))
            session.flush()
            access = create_access_token(
                user.id, auth_session.id, expires,
                settings=self.settings, now=now,
            )
            response = LoginResponse(
                user=_public_user(user), access_token=access.token,
                refresh_token=refresh.raw_token, access_expires_at=access.expires_at,
                session_expires_at=expires,
            )
        # All rows (and rehash, if needed) committed atomically.
        return response
