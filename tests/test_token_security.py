import hashlib
import secrets
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from pydantic import ValidationError

from app.core.auth_config import AuthSettings
from app.core.security import (
    ACCESS_ALGORITHM, ACCESS_HEADER_TYPE, ExpiredAccessToken, InvalidAccessToken,
    InvalidRefreshToken, calculate_session_expiry, create_access_token,
    decode_access_token, generate_refresh_token, hash_refresh_token,
)


def settings(**overrides):
    values = dict(jwt_secret=secrets.token_urlsafe(32), jwt_issuer="test-issuer",
                  jwt_audience="test-api", access_token_minutes=15, session_days=30)
    values.update(overrides)
    return AuthSettings(_env_file=None, **values)


class TokenSecurityTests(unittest.TestCase):
    def setUp(self):
        self.settings = settings()
        self.user_id = uuid4()
        self.session_id = uuid4()
        self.now = datetime.now(timezone.utc)
        self.expiry = calculate_session_expiry(self.settings, now=self.now)
        self.issued = create_access_token(self.user_id, self.session_id, self.expiry,
                                          settings=self.settings, now=self.now)
        # Synthetic fixture only; use verified payload to generate signed negative cases.
        self.payload = jwt.decode(self.issued.token, self.settings.signing_key(),
                                  algorithms=[ACCESS_ALGORITHM], audience=self.settings.jwt_audience)

    def sign(self, changes=None, *, omit=None, headers=None, algorithm=ACCESS_ALGORITHM, key=None):
        payload = dict(self.payload)
        payload.update(changes or {})
        if omit:
            payload.pop(omit)
        return jwt.encode(payload, key if key is not None else self.settings.signing_key(),
                          algorithm=algorithm, headers=headers or {"typ": ACCESS_HEADER_TYPE})

    def reject(self, token):
        with self.assertRaises(InvalidAccessToken):
            decode_access_token(token, settings=self.settings)

    def test_round_trip(self):
        claims = decode_access_token(self.issued.token, settings=self.settings)
        self.assertEqual(claims.user_id, self.user_id)
        self.assertEqual(claims.session_id, self.session_id)
        self.assertEqual(claims.expires_at, self.issued.expires_at)
        self.assertEqual((claims.expires_at - claims.issued_at).total_seconds(), 900)

    def test_unique_jti(self):
        second = create_access_token(self.user_id, self.session_id, self.expiry,
                                     settings=self.settings, now=self.now)
        a = decode_access_token(self.issued.token, settings=self.settings)
        b = decode_access_token(second.token, settings=self.settings)
        self.assertNotEqual(a.token_id, b.token_id)

    def test_session_deadline_caps_access(self):
        end = self.now + timedelta(seconds=40)
        issued = create_access_token(self.user_id, self.session_id, end, settings=self.settings)
        self.assertLessEqual(issued.expires_at, end)

    def test_expired_session_cannot_issue(self):
        with self.assertRaises(ValueError):
            create_access_token(self.user_id, self.session_id, self.now - timedelta(seconds=1),
                                settings=self.settings)

    def test_naive_dates_rejected(self):
        with self.assertRaises(ValueError):
            create_access_token(self.user_id, self.session_id, datetime.now(), settings=self.settings)

    def test_expired_token(self):
        now = int(self.now.timestamp())
        with self.assertRaises(ExpiredAccessToken):
            decode_access_token(self.sign({"iat": now-910, "nbf": now-910, "exp": now-10}),
                                settings=self.settings)

    def test_wrong_signing_key(self):
        with self.assertRaises(InvalidAccessToken):
            decode_access_token(self.issued.token, settings=settings())

    def test_tampered_signature(self):
        parts = self.issued.token.split(".")
        parts[2] = ("A" if parts[2][0] != "A" else "B") + parts[2][1:]
        self.reject(".".join(parts))

    def test_wrong_algorithm(self):
        self.reject(self.sign(algorithm="HS512", key=secrets.token_bytes(64)))

    def test_unsigned_token(self):
        self.reject(self.sign(algorithm="none", key=""))

    def test_wrong_issuer(self):
        self.reject(self.sign({"iss": "unknown"}))

    def test_wrong_audience(self):
        self.reject(self.sign({"aud": "other-api"}))
        self.reject(self.sign({"aud": [self.settings.jwt_audience]}))

    def test_required_claims(self):
        for claim in self.payload:
            with self.subTest(claim=claim):
                self.reject(self.sign(omit=claim))

    def test_wrong_type(self):
        self.reject(self.sign({"token_type": "refresh"}))
        self.reject(self.sign(headers={"typ": "JWT"}))

    def test_invalid_uuid_and_unexpected_claims(self):
        for field_name in ("sub", "sid", "jti"):
            self.reject(self.sign({field_name: "not-a-uuid"}))
        self.reject(self.sign({"role": "admin"}))

    def test_future_dates(self):
        later = int(self.now.timestamp()) + 180
        self.reject(self.sign({"iat": later, "nbf": later, "exp": later+900}))

    def test_invalid_numeric_dates(self):
        for value in (True, str(self.payload["iat"]), [], {}, None, 1.5):
            self.reject(self.sign({"iat": value}))

    def test_overlong_ttl(self):
        self.reject(self.sign({"exp": self.payload["iat"] + 901}))

    def test_malformed_and_oversize(self):
        for token in ("", "not-a-token", None, "A"*2049, " a.b.c"):
            self.reject(token)

    def test_header_key_references_rejected(self):
        self.reject(self.sign(headers={"typ": ACCESS_HEADER_TYPE, "kid": "external"}))
        self.reject(self.sign(headers={"typ": ACCESS_HEADER_TYPE, "jku": "https://example.invalid"}))

    def test_session_expiry_default(self):
        self.assertEqual((self.expiry - self.now).total_seconds(), 30*86400)

    def test_refresh_token_random_and_digest(self):
        a, b = generate_refresh_token(), generate_refresh_token()
        self.assertEqual(len(a.raw_token), 43)
        self.assertEqual(a.token_hash, hashlib.sha256(a.raw_token.encode("ascii")).hexdigest())
        self.assertEqual(len(a.token_hash), 64)
        self.assertNotEqual(a.raw_token, b.raw_token)
        self.assertNotEqual(a.token_hash, b.token_hash)
        self.assertNotIn(a.raw_token, repr(a))
        self.assertNotIn(self.issued.token, repr(self.issued))

    def test_refresh_invalid_and_type_separation(self):
        for token in ("", "A"*42, "A"*42+"B", self.issued.token, "x"*500, None):
            with self.assertRaises(InvalidRefreshToken):
                hash_refresh_token(token)
        self.reject(generate_refresh_token().raw_token)

    def test_weak_format_key_and_settings(self):
        for bad in ("password", "A"*42+"B"):
            with self.assertRaises(ValidationError):
                settings(jwt_secret=bad)
        with self.assertRaises(ValidationError):
            settings(access_token_minutes=0)
        with self.assertRaises(ValidationError):
            settings(session_days=91)

    def test_secret_repr_redacted(self):
        self.assertNotIn(self.settings.jwt_secret.get_secret_value(), repr(self.settings))


if __name__ == "__main__":
    unittest.main()
