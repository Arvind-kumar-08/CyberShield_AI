"""Phase 35.10: actual auth HTTP routes + PostgreSQL + protected RAG admission.

Explicitly opt in on a local development database. No live embedding, Redis,
reranking or generation requests: only the RAG service factory is replaced.
Every test uses random synthetic credentials and deletes only its own accounts.
"""
import os
import secrets
import unittest
from contextlib import asynccontextmanager, ExitStack
from datetime import datetime, timedelta, timezone
from enum import Enum
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlmodel import Session, select

from app.api.http_middleware import configure_http
from app.api.router import api_router
from app.core.auth_config import AuthSettings
from app.core.security import create_access_token, decode_access_token, hash_refresh_token
from app.models import AuthSession, RefreshToken, User

PREFIX = "/api/v1"
AUTH = PREFIX + "/auth"
ASK = PREFIX + "/rag/ask"
QUESTION = {"query": "How can students protect privacy online?"}


class Status(str, Enum):
    SUCCESS = "success"


def fake_result():
    return SimpleNamespace(
        request_id=str(uuid4()), status=Status.SUCCESS,
        answer="Restrict who can view your posts [S1].",
        sources=[SimpleNamespace(
            citation_id="S1", document_title="Synthetic test source",
            section_title="Privacy", page_numbers=[1],
            source_url="https://example.com/test.pdf",
        )],
        generation=SimpleNamespace(cited_ids=["S1"]),
    )


@unittest.skipUnless(os.environ.get("CYBERSHIELD_AUTH_DB_TEST") == "1",
                     "Explicit local DB opt-in required")
class AuthRAGFlowDatabaseTests(unittest.TestCase):
    def setUp(self):
        from app.core.config import settings
        from app.db.database import engine

        environment = str(getattr(settings.APP_ENV, "value", settings.APP_ENV)).lower()
        self.assertIn(environment, {"local", "development", "dev", "test", "testing"},
                      "Run only against local development")
        self.assertEqual(engine.dialect.name, "postgresql")
        self.assertIn(engine.url.host, {"localhost", "127.0.0.1", "::1"},
                      "A loopback PostgreSQL connection is required")
        self.engine = engine
        self.auth_settings = AuthSettings(
            _env_file=None, jwt_secret=secrets.token_urlsafe(32),
            jwt_issuer="phase-35-10-test", jwt_audience="phase-35-10-test",
            access_token_minutes=15, session_days=30,
        )
        self.app = FastAPI()
        configure_http(self.app)
        self.app.include_router(api_router)
        self.app.state.rag_resources = object()
        self.app.state.rag_options = object()
        self.app.state.rag_scope = {"test": ("synthetic", 1)}
        self.lease_events = []
        self.rag = SimpleNamespace(run=AsyncMock(side_effect=lambda request: fake_result()))
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

        @asynccontextmanager
        async def fake_open(*args, **kwargs):
            self.lease_events.append("open")
            try:
                yield self.rag
            finally:
                self.lease_events.append("close")

        # Actual get_auth_service, auth_slot, JWT checks, DB transactions,
        # shared dependency evaluation, HTTP routing and mapper execute.
        # Inject only a test signing configuration and the fake RAG factory.
        self.stack.enter_context(patch(
            "app.api.auth_dependencies.get_auth_settings",
            return_value=self.auth_settings,
        ))
        self.stack.enter_context(patch(
            "app.api.dependencies.open_rag_service", new=fake_open,
        ))
        self.client = self.stack.enter_context(TestClient(self.app))

    def cleanup_account(self, email):
        # Random synthetic email created by this test, never a real user.
        with Session(self.engine) as db, db.begin():
            user = db.exec(select(User).where(User.email == email)).one_or_none()
            if user is not None:
                db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
                db.execute(delete(User).where(User.id == user.id))

    @staticmethod
    def bearer(token):
        return {"Authorization": "Bearer " + token}

    def check_status(self, response, expected):
        # Never attach request/response bodies or authorization to assertions.
        self.assertEqual(response.status_code, expected)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        request_id = response.headers.get("X-Request-ID", "")
        self.assertTrue(bool(request_id), "Missing correlation ID")
        UUID(request_id)
        if expected >= 400:
            self.assertEqual(response.json().get("request_id"), request_id)
        if expected == 401:
            self.assertEqual(response.headers.get("WWW-Authenticate"), "Bearer")
            self.assertEqual(response.json().get("error_code"), "unauthorized")
        return response

    def make_account(self):
        email = f"cybershield-e2e-test-{uuid4().hex}@example.com"
        self.addCleanup(self.cleanup_account, email)
        password = secrets.token_urlsafe(24)
        credentials = {"email": email, "password": password}
        payload = {**credentials, "full_name": "Synthetic E2E Test"}
        response = self.check_status(self.client.post(AUTH + "/register", json=payload), 201)
        public = response.json()
        self.assertEqual(public["role"], "user")
        self.assertEqual(set(public), {"id", "email", "full_name", "role", "is_active"})
        return credentials, public

    def login(self, credentials):
        response = self.check_status(self.client.post(AUTH + "/login", json=credentials), 200)
        body = response.json()
        self.assertEqual(set(body), {
            "user", "access_token", "refresh_token", "token_type",
            "access_expires_at", "session_expires_at",
        })
        self.assertEqual(body["token_type"], "bearer")
        self.assertTrue(bool(body["access_token"]) and bool(body["refresh_token"]))
        return body

    def ask(self, token, expected=200):
        before = list(self.lease_events)
        count = self.rag.run.await_count
        kwargs = {} if token is None else {"headers": self.bearer(token)}
        response = self.check_status(self.client.post(ASK, json=QUESTION, **kwargs), expected)
        if expected == 200:
            self.assertEqual(response.json()["status"], "success")
            self.assertEqual(response.json()["sources"][0]["citation_id"], "S1")
            self.assertEqual(self.rag.run.await_count, count + 1)
            self.assertEqual(self.lease_events, before + ["open", "close"])
        else:
            self.assertEqual(self.rag.run.await_count, count)
            self.assertEqual(self.lease_events, before)
        return response

    def refresh(self, token, expected=200):
        response = self.check_status(self.client.post(
            AUTH + "/refresh", json={"refresh_token": token}), expected)
        return response.json()

    def logout(self, token, all_sessions=False):
        path = "/logout-all" if all_sessions else "/logout"
        response = self.check_status(self.client.post(
            AUTH + path, headers=self.bearer(token)), 204)
        self.assertEqual(response.content, b"")

    def test_registration_login_storage_and_rag(self):
        credentials, public = self.make_account()
        self.check_status(self.client.post(AUTH + "/register", json={
            **credentials, "full_name": "Duplicate",
        }), 409)
        login = self.login(credentials)
        self.assertEqual(public, login["user"])
        claims = decode_access_token(login["access_token"], settings=self.auth_settings)
        with Session(self.engine) as db:
            user = db.get(User, claims.user_id)
            self.assertTrue(user.password_hash.startswith("$argon2id$"))
            self.assertTrue(user.password_hash != credentials["password"])
            stored = db.exec(select(RefreshToken).where(
                RefreshToken.session_id == claims.session_id)).one()
            self.assertTrue(stored.token_hash == hash_refresh_token(login["refresh_token"]))
            self.assertTrue(stored.token_hash != login["refresh_token"])
        response = self.check_status(self.client.get(
            AUTH + "/me", headers=self.bearer(login["access_token"])), 200)
        self.assertEqual(response.json(), public)
        self.ask(login["access_token"])

    def test_missing_wrong_type_expired_and_bad_signature_never_lease(self):
        credentials, _ = self.make_account()
        login = self.login(credentials)
        access = login["access_token"]
        claims = decode_access_token(access, settings=self.auth_settings)
        session_expiry = datetime.fromisoformat(login["session_expires_at"])
        expired = create_access_token(
            claims.user_id, claims.session_id, session_expiry,
            settings=self.auth_settings, now=datetime.now(timezone.utc) - timedelta(minutes=20),
        ).token
        # Change first signature character (not ambiguous trailing padding bits).
        head, body, signature = access.split(".")
        tampered = ".".join((head, body, ("A" if signature[0] != "A" else "B") + signature[1:]))
        for label, token in (("missing", None), ("malformed", "invalid"),
                             ("refresh", login["refresh_token"]), ("expired", expired),
                             ("signature", tampered)):
            with self.subTest(case=label):
                self.ask(token, 401)
        self.ask(access)

    def test_refresh_rotation_replay_blocks_rag(self):
        credentials, _ = self.make_account()
        first = self.login(credentials)
        unrelated_session = self.login(credentials)
        second = self.refresh(first["refresh_token"])
        self.assertTrue(second["refresh_token"] != first["refresh_token"])
        self.ask(second["access_token"])
        self.refresh(first["refresh_token"], 401)
        # Both JWTs still belong to the now-revoked session.
        self.ask(first["access_token"], 401)
        self.ask(second["access_token"], 401)
        self.refresh(second["refresh_token"], 401)
        self.ask(unrelated_session["access_token"])

    def test_logout_revokes_only_current_session(self):
        credentials, _ = self.make_account()
        first = self.login(credentials)
        second = self.login(credentials)
        self.ask(first["access_token"])
        self.logout(first["access_token"])
        decode_access_token(first["access_token"], settings=self.auth_settings)
        self.ask(first["access_token"], 401)
        self.refresh(first["refresh_token"], 401)
        self.ask(second["access_token"])

    def test_logout_all_preserves_other_user(self):
        credentials, _ = self.make_account()
        other_credentials, _ = self.make_account()
        first, second = self.login(credentials), self.login(credentials)
        other = self.login(other_credentials)
        self.logout(first["access_token"], all_sessions=True)
        for login in (first, second):
            self.ask(login["access_token"], 401)
            self.refresh(login["refresh_token"], 401)
        self.ask(other["access_token"])

    def test_live_role_and_account_status_are_enforced(self):
        credentials, public = self.make_account()
        login = self.login(credentials)
        headers = self.bearer(login["access_token"])
        uid = UUID(public["id"])
        self.check_status(self.client.get(AUTH + "/admin-check", headers=headers), 403)
        self.ask(login["access_token"])
        with Session(self.engine) as db, db.begin():
            db.get(User, uid).role = "admin"
        self.check_status(self.client.get(AUTH + "/admin-check", headers=headers), 200)
        self.ask(login["access_token"])
        with Session(self.engine) as db, db.begin():
            db.get(User, uid).role = "user"
        self.check_status(self.client.get(AUTH + "/admin-check", headers=headers), 403)
        with Session(self.engine) as db, db.begin():
            db.get(User, uid).is_active = False
        self.check_status(self.client.get(AUTH + "/me", headers=headers), 401)
        self.ask(login["access_token"], 401)

    def test_client_cannot_choose_role_or_pass_identity(self):
        # A synthetic registration attempt with a client-supplied role.
        email = f"cybershield-e2e-test-{uuid4().hex}@example.com"
        self.addCleanup(self.cleanup_account, email)
        self.check_status(self.client.post(AUTH + "/register", json={
            "email": email, "password": secrets.token_urlsafe(24),
            "full_name": "Synthetic", "role": "admin",
        }), 422)
        with Session(self.engine) as db:
            self.assertIsNone(db.exec(select(User.id).where(User.email == email)).one_or_none())
        credentials, _ = self.make_account()
        login = self.login(credentials)
        self.check_status(self.client.post(
            ASK, headers=self.bearer(login["access_token"]),
            json={**QUESTION, "user_id": str(uuid4())}), 422)
        self.assertEqual(self.lease_events, [])
        self.rag.run.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
