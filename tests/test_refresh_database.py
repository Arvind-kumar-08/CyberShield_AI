"""Opt-in PostgreSQL refresh tests; committed synthetic rows cleaned up."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from threading import Barrier
import os
import secrets
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import delete
from sqlmodel import Session, select

from app.core.auth_config import AuthSettings
from app.core.passwords import hash_password, verify_password
from app.core.security import decode_access_token, hash_refresh_token, generate_refresh_token
from app.models import User, AuthSession, RefreshToken
from app.schemas.auth import LoginRequest, RegisterRequest, RefreshRequest
from app.services.auth import auth_service
from app.services.auth.auth_service import AuthService, DuplicateEmail, InvalidCredentials


@unittest.skipUnless(os.environ.get("CYBERSHIELD_AUTH_DB_TEST") == "1",
                     "Enable only for local PostgreSQL using CYBERSHIELD_AUTH_DB_TEST=1")
class RefreshDatabaseTests(unittest.TestCase):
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
        self.email = f"cybershield-refresh-test-{uuid4().hex}@example.com"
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

    def test_rotation_preserves_session_and_absolute_expiry(self):
        user, first, sid = self.login()
        new = self.rotate(first.refresh_token)
        self.assertNotEqual(first.refresh_token, new.refresh_token)
        self.assertNotEqual(first.access_token, new.access_token)
        claims = decode_access_token(new.access_token, settings=self.settings)
        self.assertEqual((claims.user_id, claims.session_id), (user.id, sid))
        revoked, last, expiry, tokens = self.state(sid)
        self.assertIsNone(revoked)
        self.assertEqual(first.session_expires_at, new.session_expires_at)
        self.assertEqual(new.session_expires_at, expiry)
        self.assertEqual(len(tokens), 2)
        self.assertEqual(tokens[hash_refresh_token(first.refresh_token)][0], last)
        self.assertEqual(tokens[hash_refresh_token(new.refresh_token)], (None, expiry))
        self.assertLessEqual(new.access_expires_at, expiry)
        self.assertEqual(self.session_count(user.id), 1)

    def test_chain_supports_multiple_rotations(self):
        _, first, sid = self.login()
        second = self.rotate(first.refresh_token)
        third = self.rotate(second.refresh_token)
        _, _, _, tokens = self.state(sid)
        self.assertEqual(len(tokens), 3)
        self.assertEqual([key for key, (used, _) in tokens.items() if used is None],
                         [hash_refresh_token(third.refresh_token)])

    def test_replay_commits_revocation_and_blocks_successor(self):
        _, first, sid = self.login()
        second = self.rotate(first.refresh_token)
        with self.assertRaises(InvalidCredentials):
            self.rotate(first.refresh_token)
        revoked, _, _, tokens = self.state(sid)
        self.assertIsNotNone(revoked)
        self.assertEqual(len(tokens), 2)
        with self.assertRaises(InvalidCredentials):
            self.rotate(second.refresh_token)
        self.assertEqual(self.state(sid)[0], revoked)

    def test_replay_revokes_only_affected_session(self):
        _, first, sid = self.login()
        other = self.service.login(self.credentials)
        other_sid = decode_access_token(other.access_token, settings=self.settings).session_id
        self.rotate(first.refresh_token)
        with self.assertRaises(InvalidCredentials):
            self.rotate(first.refresh_token)
        self.assertIsNotNone(self.state(sid)[0])
        self.assertIsNone(self.state(other_sid)[0])
        self.rotate(other.refresh_token)

    def test_unknown_and_malformed_token_do_not_change_session(self):
        _, _, sid = self.login()
        before = self.state(sid)
        for raw in ("malformed", generate_refresh_token().raw_token):
            with self.assertRaises(InvalidCredentials):
                self.rotate(raw)
        self.assertEqual(before, self.state(sid))

    def test_inactive_user_rejected(self):
        user, first, sid = self.login()
        with Session(self.engine) as db, db.begin():
            db.get(User, user.id).is_active = False
        with self.assertRaises(InvalidCredentials):
            self.rotate(first.refresh_token)
        self.assertEqual(len(self.state(sid)[3]), 1)

    def test_revoked_session_rejected(self):
        _, first, sid = self.login()
        with Session(self.engine) as db, db.begin():
            db.get(AuthSession, sid).revoked_at = datetime.now(timezone.utc)
        before = self.state(sid)
        with self.assertRaises(InvalidCredentials):
            self.rotate(first.refresh_token)
        self.assertEqual(before, self.state(sid))

    def test_expired_session_rejected(self):
        _, first, sid = self.login()
        now = datetime.now(timezone.utc)
        with Session(self.engine) as db, db.begin():
            row = db.get(AuthSession, sid)
            row.created_at = now - timedelta(days=2)
            row.last_used_at = row.created_at
            row.expires_at = now - timedelta(days=1)
            token = db.exec(select(RefreshToken).where(RefreshToken.session_id == sid)).one()
            token.created_at = row.created_at
            token.expires_at = row.expires_at
        before = self.state(sid)
        with self.assertRaises(InvalidCredentials):
            self.rotate(first.refresh_token)
        self.assertEqual(before, self.state(sid))

    def test_generation_error_rolls_back_consumption_and_insert(self):
        _, first, sid = self.login()
        before = self.state(sid)
        with patch.object(auth_service, "create_access_token", side_effect=RuntimeError("synthetic failure")):
            with self.assertRaises(RuntimeError):
                self.rotate(first.refresh_token)
        self.assertEqual(before, self.state(sid))
        self.rotate(first.refresh_token)

    def test_concurrent_same_token_only_one_rotation_then_revocation(self):
        _, first, sid = self.login()
        start = Barrier(2, timeout=10)

        def worker():
            start.wait()
            try:
                return self.rotate(first.refresh_token)
            except InvalidCredentials:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker) for _ in range(2)]
            results = [f.result(timeout=30) for f in futures]
        self.assertEqual(sum(r is not None for r in results), 1)
        revoked, _, _, tokens = self.state(sid)
        self.assertIsNotNone(revoked)
        self.assertEqual(len(tokens), 2)
        self.assertEqual(sum(used is None for used, _ in tokens.values()), 1)
        with self.assertRaises(InvalidCredentials):
            self.rotate(next(r.refresh_token for r in results if r is not None))


if __name__ == "__main__":
    unittest.main()
