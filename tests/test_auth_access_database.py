"""Opt-in PostgreSQL authentication & RBAC tests; synthetic fixtures only."""
from datetime import datetime, timezone, timedelta
import os
import secrets
import unittest
from uuid import uuid4

from sqlalchemy import delete
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.api import auth_dependencies as auth_deps
from app.api.routes import auth
from app.api.http_middleware import configure_http
from sqlmodel import Session, select

from app.core.auth_config import AuthSettings
from app.core.security import decode_access_token, create_access_token
from app.models import User, AuthSession, RefreshToken
from app.schemas.auth import LoginRequest, RegisterRequest, RefreshRequest
from app.services.auth.auth_service import AuthService, InvalidCredentials


@unittest.skipUnless(os.environ.get("CYBERSHIELD_AUTH_DB_TEST") == "1",
                     "Enable only for local PostgreSQL using CYBERSHIELD_AUTH_DB_TEST=1")
class AuthAccessDatabaseTests(unittest.TestCase):
    def setUp(self):
        from app.core.config import settings
        from app.db.database import engine
        environment = str(getattr(settings.APP_ENV, "value", settings.APP_ENV)).lower()
        self.assertIn(environment, {"local", "dev", "development", "test", "testing"})
        self.engine = engine
        self.assertEqual(engine.dialect.name, "postgresql")
        self.settings = AuthSettings(_env_file=None, jwt_secret=secrets.token_urlsafe(32),
                                     jwt_issuer="test-issuer", jwt_audience="test-audience",
                                     access_token_minutes=15, session_days=30)
        self.service = AuthService(engine, self.settings)
        self.email = f"cybershield-access-test-{uuid4().hex}@example.com"
        self.password = secrets.token_urlsafe(24)
        self.registration = RegisterRequest(email=self.email, full_name="Synthetic Auth Test",
                                            password=self.password)
        self.credentials = LoginRequest(email=self.email, password=self.password)
        self.addCleanup(self.remove_fixture)

    def remove_fixture(self, email=None):
        # The service intentionally commits; cleanup needs a separate transaction.
        # Only the randomly generated fixture email is targeted.
        with Session(self.engine) as db, db.begin():
            user = db.exec(select(User).where(User.email == (email or self.email))).one_or_none()
            if user is not None:
                db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
                db.execute(delete(User).where(User.id == user.id))

    def login(self):
        user = self.service.register(self.registration)
        response = self.service.login(self.credentials)
        claims = decode_access_token(response.access_token, settings=self.settings)
        return user, response, claims.session_id

    def rotate(self, raw):
        return self.service.refresh(RefreshRequest(refresh_token=raw))

    def state(self, sid):
        with Session(self.engine) as db:
            row = db.get(AuthSession, sid)
            tokens = db.exec(select(RefreshToken).where(RefreshToken.session_id == sid)).all()
            return row.revoked_at, row.last_used_at, row.expires_at, {
                t.token_hash: (t.used_at, t.expires_at) for t in tokens
            }

    def other_account(self):
        email = f"cybershield-access-test-{uuid4().hex}@example.com"
        self.addCleanup(self.remove_fixture, email)
        self.service.register(RegisterRequest(email=email, full_name="Other Test",
                                              password=self.password))
        return self.service.login(LoginRequest(email=email, password=self.password))

    def sid(self, login):
        return decode_access_token(login.access_token, settings=self.settings).session_id

    def test_authenticate_returns_public_identity(self):
        user, login, sid = self.login()
        before = self.state(sid)
        public = self.service.authenticate(login.access_token)
        self.assertEqual(public, user)
        self.assertNotIn("password_hash", public.model_dump())
        self.assertEqual(before, self.state(sid))  # read-only, no token updates

    def test_revoked_session_rejected_immediately(self):
        _, login, _ = self.login()
        self.service.logout(login.access_token)
        # JWT remains structurally and cryptographically valid.
        decode_access_token(login.access_token, settings=self.settings)
        with self.assertRaises(InvalidCredentials):
            self.service.authenticate(login.access_token)

    def test_logout_all_rejects_both_access_tokens(self):
        _, login, _ = self.login()
        second = self.service.login(self.credentials)
        self.service.logout(login.access_token, all_sessions=True)
        for token in (login.access_token, second.access_token):
            with self.assertRaises(InvalidCredentials):
                self.service.authenticate(token)

    def test_refresh_does_not_revoke_live_session(self):
        _, login, _ = self.login()
        second = self.rotate(login.refresh_token)
        self.assertEqual(self.service.authenticate(login.access_token),
                         self.service.authenticate(second.access_token))
        with self.assertRaises(InvalidCredentials):
            self.rotate(login.refresh_token)
        with self.assertRaises(InvalidCredentials):
            self.service.authenticate(second.access_token)

    def test_inactive_user_rejected(self):
        user, login, _ = self.login()
        with Session(self.engine) as db, db.begin():
            db.get(User, user.id).is_active = False
        with self.assertRaises(InvalidCredentials):
            self.service.authenticate(login.access_token)

    def test_expired_jwt_unknown_session_and_refresh_rejected(self):
        user, login, sid = self.login()
        expired = create_access_token(user.id, sid, login.session_expires_at,
                                      settings=self.settings,
                                      now=datetime.now(timezone.utc) - timedelta(minutes=20))
        unknown_session = create_access_token(user.id, uuid4(), login.session_expires_at,
                                              settings=self.settings)
        for token in ("invalid", login.refresh_token, expired.token, unknown_session.token):
            with self.assertRaises(InvalidCredentials):
                self.service.authenticate(token)

    def test_expired_session_rejected(self):
        _, login, sid = self.login()
        now = datetime.now(timezone.utc)
        with Session(self.engine) as db, db.begin():
            row = db.get(AuthSession, sid)
            row.created_at = now - timedelta(days=2)
            row.last_used_at = row.created_at
            row.expires_at = now - timedelta(days=1)
        with self.assertRaises(InvalidCredentials):
            self.service.authenticate(login.access_token)

    def test_mismatched_session_owner_rejected(self):
        user, login, _ = self.login()
        other = self.other_account()
        wrong_scope = create_access_token(user.id, self.sid(other), other.session_expires_at,
                                          settings=self.settings)
        with self.assertRaises(InvalidCredentials):
            self.service.authenticate(wrong_scope.token)
        self.service.authenticate(login.access_token)

    def test_admin_role_live_change_same_jwt(self):
        user, login, _ = self.login()
        app = FastAPI()
        configure_http(app)
        app.include_router(auth.router, prefix="/api/v1")
        app.dependency_overrides[auth_deps.get_auth_service] = lambda: self.service
        headers = {"Authorization": "Bearer " + login.access_token}
        with TestClient(app, raise_server_exceptions=False) as client:
            self.assertEqual(client.get("/api/v1/auth/admin-check", headers=headers).status_code, 403)
            with Session(self.engine) as db, db.begin():
                db.get(User, user.id).role = "admin"
            response = client.get("/api/v1/auth/admin-check", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["role"], "admin")
            with Session(self.engine) as db, db.begin():
                db.get(User, user.id).role = "user"
            self.assertEqual(client.get("/api/v1/auth/admin-check", headers=headers).status_code, 403)

    def test_deleted_session_rejected(self):
        _, login, sid = self.login()
        with Session(self.engine) as db, db.begin():
            db.execute(delete(AuthSession).where(AuthSession.id == sid))
        with self.assertRaises(InvalidCredentials):
            self.service.authenticate(login.access_token)


if __name__ == "__main__":
    unittest.main()
