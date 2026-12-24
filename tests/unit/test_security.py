"""Password hashing, tokens and the rate limiter. No database needed."""
from __future__ import annotations

import pytest

from tests.conftest import PRODUCTION_SCRYPT
from twiggy.core import security
from twiggy.core.errors import ApiError
from twiggy.core.ratelimit import RateLimiter


def test_a_password_round_trips_and_a_wrong_one_fails():
    stored = security.hash_password("correct-horse-9")
    assert security.verify_password("correct-horse-9", stored)
    assert not security.verify_password("correct-horse-8", stored)
    assert "correct-horse-9" not in stored


def test_the_same_password_hashes_differently_each_time():
    assert security.hash_password("same-password") != security.hash_password("same-password")


def test_production_password_cost_is_strong_and_works(monkeypatch):
    n, r, p = PRODUCTION_SCRYPT
    assert n >= 2**15 and r >= 8 and p >= 3
    monkeypatch.setattr(security, "SCRYPT_N", n)
    monkeypatch.setattr(security, "SCRYPT_R", r)
    monkeypatch.setattr(security, "SCRYPT_P", p)
    stored = security.hash_password("a-real-strength-hash")
    assert stored.startswith(f"scrypt${n}${r}${p}$")
    assert security.verify_password("a-real-strength-hash", stored)
    assert not security.verify_password("something-else", stored)


@pytest.mark.parametrize("stored", [
    "", "plaintext", "scrypt$abc$8$1$AAAA$AAAA", "md5$1$1$1$AAAA$AAAA",
    "scrypt$1024$8$1$AAAA", "scrypt$1024$8$1$!!!$!!!",
    # absurd cost settings must be refused without being computed
    f"scrypt${2**30}$8$1$AAAA$AAAA", "scrypt$1024$9999$1$AAAA$AAAA",
])
def test_a_malformed_stored_hash_never_verifies(stored):
    assert security.verify_password("anything", stored) is False


def test_tokens_are_long_random_and_unique():
    tokens = {security.new_token() for _ in range(200)}
    assert len(tokens) == 200
    for token in tokens:
        assert token.startswith("twg_") and len(token) >= 40
        assert len(token) <= security.MAX_TOKEN_LENGTH


def test_a_token_hash_is_stable_and_does_not_contain_the_token():
    token = security.new_token()
    digest = security.hash_token(token)
    assert digest == security.hash_token(token)
    assert len(digest) == 64 and token not in digest


def test_rate_limiter_blocks_over_the_limit_and_recovers():
    limiter = RateLimiter()
    for second in range(3):
        limiter.check("k", limit=3, window_seconds=60, now=float(second))
    with pytest.raises(ApiError) as error:
        limiter.check("k", limit=3, window_seconds=60, now=3.0)
    assert error.value.status == 429
    assert error.value.headers == {"Retry-After": "57"}
    # another key is unaffected, and the first key recovers when the window passes
    limiter.check("other", limit=3, window_seconds=60, now=3.0)
    limiter.check("k", limit=3, window_seconds=60, now=61.0)
