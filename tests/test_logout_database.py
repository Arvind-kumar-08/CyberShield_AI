"""Opt-in PostgreSQL logout tests; committed synthetic rows cleaned up."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from threading import Barrier
import os
import secrets
import unittest
from uuid import uuid4

from sqlalchemy import delete
from sqlmodel import Session, select

from app.core.auth_config import AuthSettings
from app.core.security import decode_access_token, create_access_token
from app.models import User, AuthSession, RefreshToken
from app.schemas.auth import LoginRequest, RegisterRequest, RefreshRequest
from app.services.auth.auth_service import AuthService, InvalidCredentials


@unittest.skipUnless(os.environ.get("CYBERSHIELD_AUTH_DB_TEST") == "1",
                     "Enable only for local PostgreSQL using CYBERSHIELD_AUTH_DB_TEST=1")
class LogoutDatabaseTests(unittest.TestCase):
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
        self.email = f"cybershield-logout-test-{uuid4().hex}@example.com"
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
        email = f"cybershield-logout-test-{uuid4().hex}@example.com"
        self.addCleanup(self.remove_fixture, email)
        self.service.register(RegisterRequest(email=email, full_name="Other Test",
                                              password=self.password))
        return self.service.login(LoginRequest(email=email, password=self.password))

    def sid(self, login):
        return decode_access_token(login.access_token, settings=self.settings).session_id

    def test_logout_blocks_refresh_and_retains_history(self):
        _, first, sid = self.login()
        second = self.rotate(first.refresh_token)
        before = self.state(sid)
        self.service.logout(second.access_token)
        after = self.state(sid)
        self.assertIsNotNone(after[0])
        self.assertEqual(before[1:], after[1:])
        for raw in (first.refresh_token, second.refresh_token):
            with self.assertRaises(InvalidCredentials):
                self.rotate(raw)

    def test_current_logout_does_not_affect_other_device(self):
        _, first, sid = self.login()
        other = self.service.login(self.credentials)
        self.service.logout(first.access_token)
        self.assertIsNotNone(self.state(sid)[0])
        self.assertIsNone(self.state(self.sid(other))[0])
        self.rotate(other.refresh_token)

    def test_current_logout_idempotent(self):
        _, first, sid = self.login()
        self.service.logout(first.access_token)
        before = self.state(sid)
        self.service.logout(first.access_token)
        self.assertEqual(before, self.state(sid))

    def test_logout_all_scoped_to_owner(self):
        _, first, sid = self.login()
        second = self.service.login(self.credentials)
        different_user = self.other_account()
        self.service.logout(first.access_token, all_sessions=True)
        for login in (first, second):
            self.assertIsNotNone(self.state(self.sid(login))[0])
            with self.assertRaises(InvalidCredentials):
                self.rotate(login.refresh_token)
        self.assertIsNone(self.state(self.sid(different_user))[0])
        self.rotate(different_user.refresh_token)

    def test_revoked_token_cannot_logout_new_sessions(self):
        _, first, sid = self.login()
        self.service.logout(first.access_token, all_sessions=True)
        later = self.service.login(self.credentials)
        with self.assertRaises(InvalidCredentials):
            self.service.logout(first.access_token, all_sessions=True)
        self.assertIsNone(self.state(self.sid(later))[0])

    def test_mismatched_session_owner_rejected(self):
        user, first, sid = self.login()
        other = self.other_account()
        wrong_sid = self.sid(other)
        forged_scope = create_access_token(user.id, wrong_sid, other.session_expires_at,
                                          settings=self.settings)
        before = self.state(wrong_sid)
        with self.assertRaises(InvalidCredentials):
            self.service.logout(forged_scope.token, all_sessions=True)
        self.assertEqual(before, self.state(wrong_sid))
        self.assertIsNone(self.state(sid)[0])

    def test_expired_and_malformed_access_rejected(self):
        user, first, sid = self.login()
        expired = create_access_token(user.id, sid, first.session_expires_at,
                                      settings=self.settings,
                                      now=datetime.now(timezone.utc) - timedelta(minutes=20))
        before = self.state(sid)
        for raw in ("invalid", first.refresh_token, expired.token):
            with self.assertRaises(InvalidCredentials):
                self.service.logout(raw)
        self.assertEqual(before, self.state(sid))

    def test_inactive_user_rejected(self):
        user, first, sid = self.login()
        with Session(self.engine) as db, db.begin():
            db.get(User, user.id).is_active = False
        before = self.state(sid)
        with self.assertRaises(InvalidCredentials):
            self.service.logout(first.access_token, all_sessions=True)
        self.assertEqual(before, self.state(sid))

    def test_expired_session_rejected(self):
        _, first, sid = self.login()
        now = datetime.now(timezone.utc)
        with Session(self.engine) as db, db.begin():
            row = db.get(AuthSession, sid)
            row.created_at = now - timedelta(days=2)
            row.last_used_at = row.created_at
            row.expires_at = now - timedelta(days=1)
        before = self.state(sid)
        with self.assertRaises(InvalidCredentials):
            self.service.logout(first.access_token)
        self.assertEqual(before, self.state(sid))

    def test_refresh_logout_race_ends_revoked(self):
        _, first, sid = self.login()
        barrier = Barrier(2, timeout=10)

        def refresh_worker():
            barrier.wait()
            try:
                return self.rotate(first.refresh_token)
            except InvalidCredentials:
                return None

        def logout_worker():
            barrier.wait()
            self.service.logout(first.access_token)

        with ThreadPoolExecutor(max_workers=2) as pool:
            rf = pool.submit(refresh_worker)
            lf = pool.submit(logout_worker)
            response = rf.result(timeout=30)
            lf.result(timeout=30)
        self.assertIsNotNone(self.state(sid)[0])
        with self.assertRaises(InvalidCredentials):
            self.rotate(first.refresh_token)
        if response is not None:
            with self.assertRaises(InvalidCredentials):
                self.rotate(response.refresh_token)


if __name__ == "__main__":
    unittest.main()
