"""Password primitives. No database, network, API or logging dependency."""

from functools import lru_cache
import secrets
import unicodedata

from argon2 import Type, extract_parameters
from argon2.exceptions import InvalidHashError
from pwdlib import PasswordHash
from pwdlib.exceptions import HashVerificationError, UnknownHashError
from pwdlib.hashers.argon2 import Argon2Hasher


MIN_PASSWORD_LENGTH = 15
MAX_PASSWORD_LENGTH = 128
# Pre-normalization resource bound; the actual policy applies after NFC.
MAX_RAW_PASSWORD_LENGTH = 512

ARGON2_MEMORY_COST = 65536  # KiB = 64 MiB total per operation
ARGON2_TIME_COST = 3
ARGON2_PARALLELISM = 1
ARGON2_HASH_LENGTH = 32
ARGON2_SALT_LENGTH = 16

_HASHER = PasswordHash((
    Argon2Hasher(
        memory_cost=ARGON2_MEMORY_COST,
        time_cost=ARGON2_TIME_COST,
        parallelism=ARGON2_PARALLELISM,
        hash_len=ARGON2_HASH_LENGTH,
        salt_len=ARGON2_SALT_LENGTH,
        type=Type.ID,
    ),
))


class PasswordPolicyError(ValueError):
    """Safe message: never include submitted password content."""


def _normalize(password: str) -> str:
    if not isinstance(password, str):
        raise PasswordPolicyError("Password must be a string.")
    if len(password) > MAX_RAW_PASSWORD_LENGTH:
        raise PasswordPolicyError("Password is too long.")
    result = unicodedata.normalize("NFC", password)
    if not 1 <= len(result) <= MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError("Password must contain 1 to 128 characters.")
    try:
        result.encode("utf-8")
    except UnicodeEncodeError:
        raise PasswordPolicyError("Password contains invalid Unicode.") from None
    # Do not trim whitespace, change case or truncate passwords.
    return result


def validate_new_password(password: str) -> str:
    """Validate length/encoding and return the canonical NFC password.

    The registration/password-change layer must also apply a maintained
    compromised-password blocklist before public deployment.
    """
    value = _normalize(password)
    if len(value) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError("Password must contain at least 15 characters.")
    return value


def hash_password(password: str) -> str:
    """Create an encoded Argon2id password hash with a fresh random salt."""
    return _HASHER.hash(validate_new_password(password))


def _acceptable_hash(stored_hash: str) -> bool:
    # Only accept our supported Argon2id PHC format, not arbitrary algorithms.
    # Bounds guard against corrupted hashes requesting excessive resources.
    if not isinstance(stored_hash, str) or len(stored_hash) > 512:
        return False
    if not stored_hash.startswith("$argon2id$v=19$"):
        return False
    try:
        params = extract_parameters(stored_hash)
    except (InvalidHashError, ValueError, OverflowError):
        return False
    return (
        params.type == Type.ID
        and params.version == 19
        and 8192 <= params.memory_cost <= 262144
        and 1 <= params.time_cost <= 10
        and 1 <= params.parallelism <= 8
        and 8 <= params.salt_len <= 64
        and 16 <= params.hash_len <= 64
    )


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a stored hash without automatically changing it.

    A malformed or unsupported hash fails closed. Unexpected exceptions
    (e.g. programming errors) are not silently swallowed.
    """
    try:
        value = _normalize(password)
    except PasswordPolicyError:
        return False
    if not _acceptable_hash(stored_hash):
        return False
    try:
        return _HASHER.verify(value, stored_hash)
    except (UnknownHashError, HashVerificationError):
        return False


def verify_and_rehash_password(
    password: str, stored_hash: str,
) -> tuple[bool, str | None]:
    """Return (valid, replacement_hash).

    Replace only after successful verification; caller persists the new
    hash conditionally against the old value in its database transaction.
    Login does not apply the new-password minimum to legacy credentials.
    """
    try:
        value = _normalize(password)
    except PasswordPolicyError:
        return False, None
    if not _acceptable_hash(stored_hash):
        return False, None
    try:
        return _HASHER.verify_and_update(value, stored_hash)
    except (UnknownHashError, HashVerificationError):
        return False, None


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    # Random per-process secret, never an actual user's password.
    return _HASHER.hash(secrets.token_urlsafe(32))


def initialize_password_security() -> None:
    """Warm the dummy hash at startup (integration in later phase)."""
    _dummy_hash()


def verify_missing_user_password(password: str) -> bool:
    """Spend password-verification work but NEVER authenticate a user.

    Use on unknown email addresses or other non-authenticating paths.
    Does not guarantee identical network/DB timing; rate limiting and
    generic credential errors are still required.
    """
    try:
        value = _normalize(password)
    except PasswordPolicyError:
        # Still perform a bounded verification for malformed inputs.
        value = "invalid-input-placeholder"
    _HASHER.verify(value, _dummy_hash())
    return False
