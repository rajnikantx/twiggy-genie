"""A small in-memory rate limiter (sliding window).

It lives in one process, so it resets on restart and is not shared between
instances. That is enough for a single free-tier instance.
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque

from twiggy.core.errors import ApiError

_MAX_KEYS = 20_000


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, *, limit: int, window_seconds: float, now: float | None = None) -> None:
        """Record one attempt for `key`; raise 429 if it is over the limit."""
        now = time.monotonic() if now is None else now
        with self._lock:
            if len(self._hits) > _MAX_KEYS:
                self._hits.clear()  # crude memory cap; forgetting counters is harmless
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - window_seconds:
                hits.popleft()
            if len(hits) >= limit:
                retry_after = max(1, math.ceil(hits[0] + window_seconds - now))
                raise ApiError(
                    429, "RATE_LIMITED", "Too many attempts. Please wait and try again.",
                    headers={"Retry-After": str(retry_after)},
                )
            hits.append(now)
