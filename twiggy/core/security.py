"""Password hashing and bearer tokens. Standard library only."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading

# scrypt cost: N=2**15, r=8, p=3 (one of the OWASP-recommended settings).
# Each hash needs about 32 MB of memory.
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 3
_SALT_BYTES = 16
_KEY_BYTES = 32
_MAX_N, _MAX_R, _MAX_P = 2**20, 32, 16

# At most two hashes at a time, so a burst of sign-ups or logins cannot use up
# the memory of a small host.
_HASH_SLOTS = threading.BoundedSemaphore(2)

TOKEN_PREFIX = "twg_"
MAX_TOKEN_LENGTH = 200


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _HASH_SLOTS:
        return hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=_KEY_BYTES,
            maxmem=128 * r * (n + p + 2) + 1024 * 1024,
        )


def hash_password(password: str) -> str:
    """Returns 'scrypt$N$r$p$salt$key'. The cost settings travel with the hash."""
    salt = secrets.token_bytes(_SALT_BYTES)
    key = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return "$".join([
        "scrypt", str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P),
        base64.b64encode(salt).decode("ascii"), base64.b64encode(key).decode("ascii"),
    ])


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, n, r, p, salt_b64, key_b64 = stored.split("$")
        if algorithm != "scrypt" or int(n) > _MAX_N or int(r) > _MAX_R or int(p) > _MAX_P:
            return False
        expected = base64.b64decode(key_b64)
        actual = _scrypt(password, base64.b64decode(salt_b64), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def new_token() -> str:
    """A 256-bit random bearer token. Shown to the user once, never stored."""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """What the database stores. A fast hash is enough here: the token is 256
    random bits, so it cannot be guessed, unlike a human-chosen password."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
