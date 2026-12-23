"""The order-status simulator.

An order's status is a pure function of how long ago it was placed. Nothing is
stored as it advances, so there is no background job to lose: a restart, a
second instance or a sleeping free-tier host all give the same answer.
"""
from __future__ import annotations

from datetime import datetime, timedelta

#: Status and the number of seconds after placing at which it starts (at speed 1).
STAGES: tuple[tuple[str, int], ...] = (
    ("PLACED", 0),
    ("ACCEPTED", 10),
    ("PREPARING", 30),
    ("OUT_FOR_DELIVERY", 75),
    ("DELIVERED", 120),
)
CANCELLED = "CANCELLED"
#: An order can be cancelled until the food has left the restaurant.
CANCELLABLE = frozenset({"PLACED", "ACCEPTED", "PREPARING"})


def _starts(placed_at: datetime, speed: float) -> list[tuple[str, datetime]]:
    return [(status, placed_at + timedelta(seconds=seconds / speed)) for status, seconds in STAGES]


def status_at(placed_at: datetime, now: datetime, *, speed: float = 1.0,
              cancelled_at: datetime | None = None) -> str:
    if cancelled_at is not None:
        return CANCELLED
    current = STAGES[0][0]
    for status, start in _starts(placed_at, speed):
        if now >= start:
            current = status
    return current


def timeline(placed_at: datetime, now: datetime, *, speed: float = 1.0,
             cancelled_at: datetime | None = None) -> list[dict]:
    """Every stage with its time and whether it has been reached.

    A cancelled order keeps the stages it reached and ends with CANCELLED.
    """
    if cancelled_at is not None:
        steps = [{"status": status, "at": start.isoformat(), "reached": True}
                 for status, start in _starts(placed_at, speed) if start <= cancelled_at]
        steps.append({"status": CANCELLED, "at": cancelled_at.isoformat(), "reached": True})
        return steps
    return [{"status": status, "at": start.isoformat(), "reached": now >= start}
            for status, start in _starts(placed_at, speed)]


def seconds_until_delivered(placed_at: datetime, now: datetime, *, speed: float = 1.0) -> int:
    delivered_at = placed_at + timedelta(seconds=STAGES[-1][1] / speed)
    return max(0, round((delivered_at - now).total_seconds()))
