"""Metadata tests and explicitly enabled PostgreSQL constraint tests.

Default run does not connect to PostgreSQL. For the local migrated database,
set CYBERSHIELD_AUTH_DB_TEST=1. All test inserts run inside a transaction
that is rolled back, including on failure.
"""
import os
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import inspect, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlmodel import SQLModel

from app.models import User, AuthSession, RefreshToken


class AuthModelTests(unittest.TestCase):
    def test_models_registered(self):
        for model in (User, AuthSession, RefreshToken):
            self.assertIs(SQLModel.metadata.tables[model.__tablename__], model.__table__)

    def test_user_defaults_and_uuid(self):
        fields = dict(email="example@example.invalid", full_name="Example", password_hash="test-placeholder")
        first = User(**fields)
        second = User(**fields)
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(first.role, "user")
        self.assertTrue(first.is_active)
        self.assertNotIn("test-placeholder", repr(first))

    def test_user_constraints(self):
        names = {c.name for c in User.__table__.constraints}
        self.assertTrue({"uq_users_email", "ck_users_email_normalized",
                         "ck_users_full_name_not_empty",
                         "ck_users_password_hash_not_empty", "ck_users_role"} <= names)

    def test_foreign_keys(self):
        fk = next(iter(AuthSession.__table__.c.user_id.foreign_keys))
        self.assertEqual(fk.target_fullname, "users.id")
        self.assertEqual(fk.ondelete, "RESTRICT")
        fk = next(iter(RefreshToken.__table__.c.session_id.foreign_keys))
        self.assertEqual(fk.target_fullname, "auth_sessions.id")
        self.assertEqual(fk.ondelete, "CASCADE")

    def test_timezones_and_nullability(self):
        for model in (User, AuthSession, RefreshToken):
            self.assertTrue(model.__table__.c.created_at.type.timezone)
            self.assertFalse(model.__table__.c.created_at.nullable)
        for model in (AuthSession, RefreshToken):
            self.assertTrue(model.__table__.c.expires_at.type.timezone)
            self.assertFalse(model.__table__.c.expires_at.nullable)
        self.assertTrue(AuthSession.__table__.c.revoked_at.nullable)
        self.assertTrue(RefreshToken.__table__.c.used_at.nullable)

    def test_refresh_token_hash(self):
        table = RefreshToken.__table__
        self.assertEqual(table.c.token_hash.type.length, 64)
        self.assertFalse(table.c.token_hash.nullable)
        names = {c.name for c in table.constraints}
        self.assertIn("uq_refresh_tokens_token_hash", names)
        self.assertIn("ck_refresh_tokens_hash_format", names)

    def test_partial_unique_index(self):
        index = next(i for i in RefreshToken.__table__.indexes
                     if i.name == "uq_refresh_tokens_unconsumed_session")
        self.assertTrue(index.unique)
        sql = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
        self.assertIn("CREATE UNIQUE INDEX", sql)
        self.assertIn("WHERE used_at IS NULL", sql)

    def test_postgresql_create_table_compilation(self):
        for model in (User, AuthSession, RefreshToken):
            sql = str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))
            self.assertIn("UUID", sql)
            self.assertIn("TIMESTAMP WITH TIME ZONE", sql)


@unittest.skipUnless(
    os.environ.get("CYBERSHIELD_AUTH_DB_TEST") == "1",
    "Set CYBERSHIELD_AUTH_DB_TEST=1 for local PostgreSQL tests",
)
class AuthDatabaseTests(unittest.TestCase):
    def setUp(self):
        from app.db.database import engine

        self.conn = engine.connect()
        self.addCleanup(self.conn.close)
        self.transaction = self.conn.begin()
        self.addCleanup(self.transaction.rollback)
        self.assertEqual(self.conn.dialect.name, "postgresql")

        self.users = User.__table__
        self.sessions = AuthSession.__table__
        self.tokens = RefreshToken.__table__
        self.now = datetime.now(timezone.utc)
        self.user_id = uuid4()
        self.session_id = uuid4()
        self.email = f"auth-test-{self.user_id.hex}@example.invalid"

        self.conn.execute(self.users.insert().values(
            id=self.user_id, email=self.email, full_name="Database test",
            password_hash="test-placeholder-not-a-real-password-hash",
        ))
        self.conn.execute(self.sessions.insert().values(
            id=self.session_id, user_id=self.user_id,
            created_at=self.now, expires_at=self.now + timedelta(days=30),
        ))

    def reject(self, statement, constraint):
        # An expected constraint failure must not abort the outer transaction.
        with self.assertRaises(IntegrityError) as caught:
            with self.conn.begin_nested():
                self.conn.execute(statement)
        diag = getattr(caught.exception.orig, "diag", None)
        self.assertEqual(getattr(diag, "constraint_name", None), constraint)

    def token_values(self, **overrides):
        values = dict(
            id=uuid4(), session_id=self.session_id,
            token_hash=uuid4().hex + uuid4().hex,
            created_at=self.now, expires_at=self.now + timedelta(days=1),
        )
        values.update(overrides)
        return values

    def test_migrated_tables_and_defaults(self):
        self.assertTrue({"users", "auth_sessions", "refresh_tokens"}
                        <= set(inspect(self.conn).get_table_names()))
        row = self.conn.execute(select(self.users).where(
            self.users.c.id == self.user_id)).mappings().one()
        self.assertEqual(row["role"], "user")
        self.assertTrue(row["is_active"])
        self.assertIsNotNone(row["created_at"])

    def test_duplicate_email_rejected(self):
        self.reject(self.users.insert().values(
            id=uuid4(), email=self.email, full_name="Duplicate", password_hash="placeholder",
        ), "uq_users_email")

    def test_invalid_role_rejected(self):
        self.reject(self.users.update().where(self.users.c.id == self.user_id)
                    .values(role="superadmin"), "ck_users_role")

    def test_unnormalized_email_rejected(self):
        self.reject(self.users.update().where(self.users.c.id == self.user_id)
                    .values(email=self.email.upper()), "ck_users_email_normalized")

    def test_invalid_session_expiry_rejected(self):
        self.reject(self.sessions.update().where(self.sessions.c.id == self.session_id)
                    .values(expires_at=self.now), "ck_auth_sessions_expiry")

    def test_invalid_token_hash_rejected(self):
        self.reject(self.tokens.insert().values(**self.token_values(token_hash="not-a-digest")),
                    "ck_refresh_tokens_hash_format")

    def test_duplicate_token_hash_rejected(self):
        values = self.token_values()
        self.conn.execute(self.tokens.insert().values(**values))
        # Mark the first consumed so only the digest uniqueness is violated.
        self.conn.execute(self.tokens.update().where(self.tokens.c.id == values["id"])
                          .values(used_at=self.now))
        self.reject(self.tokens.insert().values(**self.token_values(token_hash=values["token_hash"])),
                    "uq_refresh_tokens_token_hash")

    def test_one_unconsumed_token_and_rotation_history(self):
        first = self.token_values()
        self.conn.execute(self.tokens.insert().values(**first))
        self.reject(self.tokens.insert().values(**self.token_values()),
                    "uq_refresh_tokens_unconsumed_session")
        # Consume before inserting the successor (same transaction).
        self.conn.execute(self.tokens.update().where(self.tokens.c.id == first["id"])
                          .values(used_at=self.now))
        second = self.token_values()
        self.conn.execute(self.tokens.insert().values(**second))
        rows = self.conn.execute(select(self.tokens).where(
            self.tokens.c.session_id == self.session_id)).mappings().all()
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(row["used_at"] is None for row in rows), 1)

    def test_invalid_token_usage_time_rejected(self):
        self.reject(self.tokens.insert().values(**self.token_values(
            used_at=self.now - timedelta(seconds=1))), "ck_refresh_tokens_used_at")

    def test_delete_session_cascades_tokens(self):
        self.conn.execute(self.tokens.insert().values(**self.token_values()))
        self.conn.execute(self.sessions.delete().where(self.sessions.c.id == self.session_id))
        self.assertIsNone(self.conn.execute(select(self.tokens.c.id).where(
            self.tokens.c.session_id == self.session_id)).first())

    def test_delete_user_restricted_by_session(self):
        # PostgreSQL chooses the name for this unnamed FK; verify SQLSTATE.
        with self.assertRaises(IntegrityError) as caught:
            with self.conn.begin_nested():
                self.conn.execute(self.users.delete().where(self.users.c.id == self.user_id))
        err = caught.exception.orig
        self.assertEqual(getattr(err, "sqlstate", None) or getattr(err, "pgcode", None), "23503")


if __name__ == "__main__":
    unittest.main()
