import unittest
from unittest.mock import patch

from argon2 import extract_parameters, Type
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core import passwords as p


class PasswordSecurityTests(unittest.TestCase):
    PASSWORD = "Example passphrase for testing only!"

    @classmethod
    def setUpClass(cls):
        cls.current_hash = p.hash_password(cls.PASSWORD)

    def test_correct_password(self):
        self.assertTrue(p.verify_password(self.PASSWORD, self.current_hash))

    def test_wrong_password(self):
        self.assertFalse(p.verify_password("incorrect passphrase", self.current_hash))

    def test_hash_is_not_plaintext(self):
        self.assertNotEqual(self.PASSWORD, self.current_hash)
        self.assertNotIn(self.PASSWORD, self.current_hash)

    def test_argon2_parameters(self):
        parameters = extract_parameters(self.current_hash)
        self.assertEqual(parameters.type, Type.ID)
        self.assertEqual(parameters.version, 19)
        self.assertEqual(parameters.memory_cost, 65536)
        self.assertEqual(parameters.time_cost, 3)
        self.assertEqual(parameters.parallelism, 1)
        self.assertEqual(parameters.salt_len, 16)
        self.assertEqual(parameters.hash_len, 32)

    def test_random_salt(self):
        second_hash = p.hash_password(self.PASSWORD)
        self.assertNotEqual(self.current_hash, second_hash)
        self.assertTrue(p.verify_password(self.PASSWORD, second_hash))

    def test_minimum_length(self):
        with self.assertRaises(p.PasswordPolicyError):
            p.hash_password("a" * 14)
        self.assertEqual(p.validate_new_password("a" * 15), "a" * 15)

    def test_maximum_length(self):
        self.assertEqual(p.validate_new_password("a" * 128), "a" * 128)
        with self.assertRaises(p.PasswordPolicyError):
            p.hash_password("a" * 129)
        with self.assertRaises(p.PasswordPolicyError):
            p.hash_password("a" * 513)

    def test_empty_and_invalid_type(self):
        for invalid in ("", None, 123):
            with self.subTest(invalid_type=type(invalid)):
                with self.assertRaises(p.PasswordPolicyError):
                    p.hash_password(invalid)
                self.assertFalse(p.verify_password(invalid, self.current_hash))

    def test_invalid_unicode(self):
        invalid = "a" * 15 + "\ud800"
        with self.assertRaises(p.PasswordPolicyError):
            p.hash_password(invalid)
        self.assertFalse(p.verify_password(invalid, self.current_hash))

    def test_preserve_whitespace_and_case(self):
        secret = "  Test passphrase with spaces  "
        digest = p.hash_password(secret)
        self.assertTrue(p.verify_password(secret, digest))
        self.assertFalse(p.verify_password(secret.strip(), digest))
        self.assertFalse(p.verify_password(secret.lower(), digest))

    def test_unicode_normalization(self):
        composed = "Caf\u00e9 password for testing"
        decomposed = "Cafe\u0301 password for testing"
        digest = p.hash_password(composed)
        self.assertTrue(p.verify_password(decomposed, digest))

    def test_invalid_hashes_fail_closed(self):
        for digest in ("", None, "plaintext", "$argon2id$v=19$m=65536,t=3,p=1$bad$bad",
                       "$argon2i$v=19$m=65536,t=3,p=1$bad$bad"):
            with self.subTest(hash_type=type(digest)):
                self.assertFalse(p.verify_password(self.PASSWORD, digest))
                self.assertEqual(p.verify_and_rehash_password(self.PASSWORD, digest), (False, None))

    def test_excessive_hash_cost_rejected_before_verification(self):
        excessive = self.current_hash.replace("m=65536", "m=999999999")
        with patch.object(p._HASHER, "verify") as verify:
            self.assertFalse(p.verify_password(self.PASSWORD, excessive))
            verify.assert_not_called()

    def test_current_hash_needs_no_upgrade(self):
        self.assertEqual(p.verify_and_rehash_password(self.PASSWORD, self.current_hash), (True, None))

    def test_outdated_hash_is_upgraded(self):
        old_hasher = PasswordHash((Argon2Hasher(memory_cost=19456, time_cost=2, parallelism=1),))
        old_hash = old_hasher.hash(self.PASSWORD)
        valid, new_hash = p.verify_and_rehash_password(self.PASSWORD, old_hash)
        self.assertTrue(valid)
        self.assertIsNotNone(new_hash)
        self.assertNotEqual(old_hash, new_hash)
        self.assertEqual(p.verify_and_rehash_password(self.PASSWORD, new_hash), (True, None))

    def test_wrong_password_never_rehashes(self):
        self.assertEqual(p.verify_and_rehash_password("wrong password", self.current_hash), (False, None))

    def test_legacy_short_password_can_verify(self):
        legacy = PasswordHash((Argon2Hasher(memory_cost=19456, time_cost=2, parallelism=1),))
        digest = legacy.hash("oldsecret")
        valid, upgraded = p.verify_and_rehash_password("oldsecret", digest)
        self.assertTrue(valid)
        self.assertIsNotNone(upgraded)
        self.assertTrue(p.verify_password("oldsecret", upgraded))
        with self.assertRaises(p.PasswordPolicyError):
            p.hash_password("oldsecret")

    def test_dummy_verification_never_authenticates(self):
        p.initialize_password_security()
        self.assertFalse(p.verify_missing_user_password(self.PASSWORD))
        self.assertFalse(p.verify_missing_user_password(""))
        with patch.object(p._HASHER, "verify", return_value=True) as verify:
            self.assertFalse(p.verify_missing_user_password(self.PASSWORD))
            verify.assert_called_once()


if __name__ == "__main__":
    unittest.main()
