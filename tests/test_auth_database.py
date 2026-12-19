"""Opt-in PostgreSQL integration tests; committed synthetic rows are cleaned up."""
import os
import secrets
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import delete
from sqlmodel import Session, select

from app.core.auth_config import AuthSettings
from app.core.passwords import hash_password, verify_password
from app.core.security import decode_access_token, hash_refresh_token
from app.models import User, AuthSession, RefreshToken
from app.schemas.auth import LoginRequest, RegisterRequest
from app.services.auth import auth_service
from app.services.auth.auth_service import AuthService, DuplicateEmail, InvalidCredentials


@unittest.skipUnless(os.environ.get("CYBERSHIELD_AUTH_DB_TEST") == "1",
                     "Enable only for local PostgreSQL using CYBERSHIELD_AUTH_DB_TEST=1")
class AuthDatabaseTests(unittest.TestCase):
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
        self.email = f"cybershield-auth-test-{uuid4().hex}@example.com"
        self.password = secrets.token_urlsafe(24)
        self.registration = RegisterRequest(email=self.email, full_name="Synthetic Auth Test",
                                            password=self.password)
        self.credentials = LoginRequest(email=self.email, password=self.password)
        self.addCleanup(self.remove_fixture)

    def remove_fixture(self):
        # The service intentionally commits; cleanup needs a separate transaction.
        # Only the randomly generated fixture email is targeted.
        with Session(self.engine) as db, db.begin():
            user = db.exec(select(User).where(User.email == self.email)).one_or_none()
            if user is not None:
                db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
                db.execute(delete(User).where(User.id == user.id))

    def session_count(self, user_id):
        with Session(self.engine) as db:
            return len(db.exec(select(AuthSession).where(AuthSession.user_id == user_id)).all())

    def test_register_persists_digest_only(self):
        public = self.service.register(self.registration)
        with Session(self.engine) as db:
            user = db.get(User, public.id)
            self.assertEqual(user.role, "user")
            self.assertTrue(user.is_active)
            self.assertNotEqual(user.password_hash, self.password)
            self.assertTrue(verify_password(self.password, user.password_hash))
        self.assertEqual(self.session_count(public.id), 0)

    def test_duplicate_email_case_insensitive(self):
        first = self.service.register(self.registration)
        duplicate = RegisterRequest(email=self.email.upper(), full_name="Duplicate", password=self.password)
        with self.assertRaises(DuplicateEmail):
            self.service.register(duplicate)
        with Session(self.engine) as db:
            rows = db.exec(select(User).where(User.email == self.email)).all()
            self.assertEqual([row.id for row in rows], [first.id])

    def test_login_persists_session_and_refresh_digest(self):
        user = self.service.register(self.registration)
        result = self.service.login(self.credentials)
        claims = decode_access_token(result.access_token, settings=self.settings)
        self.assertEqual(claims.user_id, user.id)
        with Session(self.engine) as db:
            session = db.get(AuthSession, claims.session_id)
            self.assertEqual(session.user_id, user.id)
            self.assertIsNone(session.revoked_at)
            token = db.exec(select(RefreshToken).where(
                RefreshToken.session_id == session.id)).one()
            self.assertEqual(token.token_hash, hash_refresh_token(result.refresh_token))
            self.assertNotEqual(token.token_hash, result.refresh_token)
            self.assertIsNone(token.used_at)
            self.assertEqual(token.expires_at, session.expires_at)
            self.assertLessEqual(claims.expires_at, session.expires_at)

    def test_wrong_password_no_session(self):
        user = self.service.register(self.registration)
        with self.assertRaises(InvalidCredentials):
            self.service.login(LoginRequest(email=self.email, password="wrong"))
        self.assertEqual(self.session_count(user.id), 0)

    def test_unknown_user(self):
        with self.assertRaises(InvalidCredentials):
            self.service.login(self.credentials)

    def test_inactive_user_no_session(self):
        user = self.service.register(self.registration)
        with Session(self.engine) as db, db.begin():
            db.get(User, user.id).is_active = False
        with self.assertRaises(InvalidCredentials):
            self.service.login(self.credentials)
        self.assertEqual(self.session_count(user.id), 0)

    def test_failure_rolls_back_session(self):
        user = self.service.register(self.registration)
        with patch.object(auth_service, "create_access_token", side_effect=RuntimeError("synthetic")):
            with self.assertRaises(RuntimeError):
                self.service.login(self.credentials)
        self.assertEqual(self.session_count(user.id), 0)

    def test_password_changed_after_verification_rejected(self):
        user = self.service.register(self.registration)
        new_hash = hash_password(secrets.token_urlsafe(24))
        original_verify = auth_service.verify_and_rehash_password

        def verify_then_change(password, digest):
            result = original_verify(password, digest)
            with Session(self.engine) as db, db.begin():
                db.get(User, user.id).password_hash = new_hash
            return result

        with patch.object(auth_service, "verify_and_rehash_password", side_effect=verify_then_change):
            with self.assertRaises(InvalidCredentials):
                self.service.login(self.credentials)
        self.assertEqual(self.session_count(user.id), 0)


if __name__ == "__main__":
    unittest.main()
