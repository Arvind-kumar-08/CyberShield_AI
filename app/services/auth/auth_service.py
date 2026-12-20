"""Registration, login, refresh and logout with explicit transaction ownership."""
import logging
from datetime import datetime, timezone

from sqlalchemy import text, update, func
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
    hash_refresh_token, InvalidRefreshToken,
    decode_access_token, InvalidAccessToken,
)
from app.models import User, AuthSession, RefreshToken
from app.schemas.auth import LoginRequest, LoginResponse, PublicUser, RegisterRequest, RefreshRequest


logger = logging.getLogger(__name__)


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

    def refresh(self, request: RefreshRequest) -> LoginResponse:
        """Rotate a single-use refresh token, or revoke its session on replay."""
        try:
            digest = hash_refresh_token(request.refresh_token.get_secret_value())
        except InvalidRefreshToken:
            raise InvalidCredentials("Invalid credentials.") from None

        response = None
        replay = False
        with Session(self.engine) as session, session.begin():
            # This transaction deliberately requires PostgreSQL READ COMMITTED.
            # All refresh/logout/account-security writers must lock in the
            # order User -> AuthSession -> RefreshToken.
            session.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            session.execute(text("SET LOCAL lock_timeout = '5000ms'"))
            session.execute(text("SET LOCAL statement_timeout = '10000ms'"))

            # Read immutable identifiers only; do not preload ORM objects that
            # could remain stale after waiting for another transaction's lock.
            scope = session.exec(
                select(RefreshToken.session_id, AuthSession.user_id)
                .join(AuthSession, AuthSession.id == RefreshToken.session_id)
                .where(RefreshToken.token_hash == digest)
            ).one_or_none()
            if scope is None:
                raise InvalidCredentials("Invalid credentials.")
            session_id, user_id = scope

            user = session.exec(
                select(User).where(User.id == user_id).with_for_update()
            ).one_or_none()
            if user is None or not user.is_active:
                raise InvalidCredentials("Invalid credentials.")

            auth_session = session.exec(
                select(AuthSession).where(
                    AuthSession.id == session_id,
                    AuthSession.user_id == user_id,
                ).with_for_update()
            ).one_or_none()
            if auth_session is None:
                raise InvalidCredentials("Invalid credentials.")

            token = session.exec(
                select(RefreshToken).where(
                    RefreshToken.token_hash == digest,
                    RefreshToken.session_id == session_id,
                ).with_for_update()
            ).one_or_none()

            # Calculate time AFTER all locks, never before waiting for them.
            now = datetime.now(timezone.utc)
            if (token is None or auth_session.revoked_at is not None
                    or now < auth_session.created_at or now < token.created_at
                    or now >= auth_session.expires_at):
                raise InvalidCredentials("Invalid credentials.")

            if token.used_at is not None:
                # A previously consumed token belonging to a live session was
                # presented again. Keep all history, invalidate the entire
                # session, then COMMIT before returning a generic 401.
                auth_session.revoked_at = now
                replay = True
            else:
                expires = min(token.expires_at, auth_session.expires_at)
                # JWT NumericDate is second-granular; no almost-expired JWT.
                if int(expires.timestamp()) <= int(now.timestamp()):
                    raise InvalidCredentials("Invalid credentials.")
                if (auth_session.last_used_at is not None
                        and now < auth_session.last_used_at):
                    raise InvalidCredentials("Invalid credentials.")

                token.used_at = now
                auth_session.last_used_at = now
                # Release the partial unique index's unconsumed-token slot
                # BEFORE inserting the successor (same transaction).
                session.flush()
                successor = generate_refresh_token()
                session.add(RefreshToken(
                    session_id=session_id, token_hash=successor.token_hash,
                    created_at=now, expires_at=expires,
                ))
                session.flush()
                access = create_access_token(
                    user_id, session_id, expires, settings=self.settings, now=now,
                )
                response = LoginResponse(
                    user=_public_user(user), access_token=access.token,
                    refresh_token=successor.raw_token,
                    access_expires_at=access.expires_at,
                    session_expires_at=auth_session.expires_at,
                )

        # A raise inside the replay branch would roll back revocation.
        if replay:
            logger.warning("auth_refresh_reuse_detected session_revoked=true")
            raise InvalidCredentials("Invalid credentials.")
        if response is None:
            raise RuntimeError("Refresh transaction produced no result.")
        return response

    def logout(self, access_token: str, *, all_sessions: bool = False) -> None:
        """Revoke the current session or every live session of its owner.

        A still-valid JWT for an already revoked session may repeat current
        logout (no-op), but cannot revoke other or newly created sessions.
        """
        try:
            claims = decode_access_token(access_token, settings=self.settings)
        except InvalidAccessToken:
            raise InvalidCredentials("Invalid credentials.") from None

        with Session(self.engine) as session, session.begin():
            session.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            session.execute(text("SET LOCAL lock_timeout = '5000ms'"))
            session.execute(text("SET LOCAL statement_timeout = '10000ms'"))

            # Same lock order as refresh/login; derive identity only from
            # verified claims, never a user ID submitted in the request body.
            user = session.exec(
                select(User).where(User.id == claims.user_id).with_for_update()
            ).one_or_none()
            if user is None or not user.is_active:
                raise InvalidCredentials("Invalid credentials.")

            auth_session = session.exec(
                select(AuthSession).where(
                    AuthSession.id == claims.session_id,
                    AuthSession.user_id == claims.user_id,
                ).with_for_update()
            ).one_or_none()
            now = datetime.now(timezone.utc)
            # JWT may have expired while waiting for a row lock.
            if (auth_session is None or now >= claims.expires_at
                    or now < claims.issued_at
                    or now < auth_session.created_at
                    or now >= auth_session.expires_at
                    or claims.expires_at > auth_session.expires_at):
                raise InvalidCredentials("Invalid credentials.")

            if auth_session.revoked_at is not None:
                if all_sessions:
                    raise InvalidCredentials("Invalid credentials.")
                return  # Idempotent current-session logout; no changes.

            if all_sessions:
                # Every writer to a user's sessions first locks the user.
                # Retain token history; the revoked session gates all tokens.
                session.execute(
                    update(AuthSession)
                    .where(
                        AuthSession.user_id == claims.user_id,
                        AuthSession.revoked_at.is_(None),
                        AuthSession.expires_at > now,
                    )
                    .values(revoked_at=func.greatest(AuthSession.created_at, now))
                    .execution_options(synchronize_session=False)
                )
            else:
                auth_session.revoked_at = now

        # Commit must succeed before responding.
        logger.info("auth_logout_completed scope=%s", "all" if all_sessions else "current")

    def authenticate(self, access_token: str) -> PublicUser:
        """Return only current public identity after JWT AND session validation.

        One joined projection avoids loading credential hashes, detached ORM
        objects, and inconsistent user/session reads. No writes or cross-request
        cache. Authorization is a point-in-time check; mutations that need
        race-free authorization must recheck inside their own transaction.
        """
        try:
            claims = decode_access_token(access_token, settings=self.settings)
        except InvalidAccessToken:
            raise InvalidCredentials("Invalid credentials.") from None

        with Session(self.engine) as session, session.begin():
            session.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY"))
            session.execute(text("SET LOCAL statement_timeout = '5000ms'"))
            row = session.exec(
                select(
                    User.id, User.email, User.full_name, User.role, User.is_active,
                    AuthSession.created_at, AuthSession.expires_at, AuthSession.revoked_at,
                )
                .select_from(User)
                .join(AuthSession, AuthSession.user_id == User.id)
                .where(User.id == claims.user_id, AuthSession.id == claims.session_id)
            ).one_or_none()
            if row is None:
                raise InvalidCredentials("Invalid credentials.")

            user_id, email, full_name, role, active, created, expires, revoked = row
            # Recheck the JWT clock after DB/pool waits. JWT iat is truncated
            # to integer seconds, whereas PostgreSQL stores microseconds.
            now = datetime.now(timezone.utc)
            if (not active or role not in {"user", "admin"} or revoked is not None
                    or now < created or now < claims.issued_at
                    or now >= expires or now >= claims.expires_at
                    or claims.expires_at > expires
                    or claims.issued_at < created.replace(microsecond=0)):
                raise InvalidCredentials("Invalid credentials.")

            identity = PublicUser(
                id=user_id, email=email, full_name=full_name, role=role, is_active=active,
            )
        return identity
