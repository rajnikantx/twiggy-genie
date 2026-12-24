"""Time-of-day suggestions: what fits this user right now.

The meal is chosen from the clock in India (all six Twiggy cities share one
time zone). The dishes come from the ordinary search, so they already respect
the user's diet, allergens and city, and only open restaurants are listed.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from .catalogue import Catalogue, search_restaurants
from .errors import ApiError

IST = timezone(timedelta(hours=5, minutes=30), "IST")

# meal -> (first hour, greeting, cuisines to look in, in order of preference)
MEALS: dict[str, tuple[int, str, tuple[str, ...]]] = {
    "breakfast": (5, "Good morning", ("South Indian", "Healthy")),
    "lunch": (11, "Good afternoon", ("North Indian", "Biryani", "South Indian")),
    "snacks": (15, "Good evening", ("Street Food", "Desserts", "Fast Food")),
    "dinner": (19, "Good evening", ("North Indian", "Biryani", "Chinese", "Continental")),
    "late_night": (23, "Up late", ("Fast Food", "Desserts", "Chinese")),
}
LABELS = {"breakfast": "breakfast", "lunch": "lunch", "snacks": "an evening snack",
          "dinner": "dinner", "late_night": "a late-night bite"}
DEFAULT_COUNT, MAX_COUNT = 4, 8


def meal_at(now: datetime) -> str:
    """The meal for a moment in time, judged on the clock in India."""
    hour = now.astimezone(IST).hour
    current = "late_night"                      # 23:00 to 04:59
    for meal, (start, _, _) in MEALS.items():
        if hour >= start:
            current = meal
    return current


def suggest(catalogue: Catalogue, profile: Mapping[str, Any], *, meal: Any = None,
            count: Any = None, now: datetime | None = None) -> dict:
    """Up to `count` dishes for the current meal, at most one per restaurant."""
    now = now or datetime.now(timezone.utc)
    if meal in (None, ""):
        meal = meal_at(now)
    elif meal not in MEALS:
        raise ApiError(400, "INVALID_REQUEST", f"meal must be one of: {', '.join(MEALS)}.",
                       field="meal")
    try:
        wanted = DEFAULT_COUNT if count in (None, "") else int(count)
    except (TypeError, ValueError):
        raise ApiError(400, "INVALID_REQUEST", "count must be a number.", field="count") from None
    wanted = min(MAX_COUNT, max(1, wanted))
    _, greeting, cuisines = MEALS[meal]
    budget = profile.get("budget")

    picks: list[dict] = []
    seen: set[str] = set()
    for with_budget in ((True, False) if budget else (False,)):
        for cuisine in cuisines:
            found = search_restaurants(catalogue, profile, cuisine=cuisine, sort="rating", limit=5,
                                       max_price=budget if with_budget else None)
            for restaurant in found["restaurants"]:
                if restaurant["id"] in seen or not restaurant["matching_dishes"]:
                    continue
                seen.add(restaurant["id"])
                dish = restaurant["matching_dishes"][0]
                picks.append({**dish, "restaurant_id": restaurant["id"],
                              "restaurant_name": restaurant["name"], "cuisine": restaurant["cuisine"]})
        if len(picks) >= wanted:
            break
    picks.sort(key=lambda p: (-p["rating"], p["price"], p["id"]))
    picks = picks[:wanted]

    notes = []
    if not picks:
        notes.append("Nothing open in the user's city fits their diet and allergens for this meal.")
    elif budget and any(p["price"] > budget for p in picks):
        notes.append(f"Some suggestions cost more than the user's budget of ₹{budget}.")
    return {"meal": meal, "label": LABELS[meal], "greeting": greeting,
            "local_time": now.astimezone(IST).strftime("%H:%M"), "city": profile.get("city"),
            "suggestions": picks, "notes": notes}


def as_sentence(result: Mapping[str, Any]) -> str:
    """One line for the chat: "It's time for dinner. Popular picks near you: ..."."""
    if not result["suggestions"]:
        return ""
    names = "; ".join(f"{p['name']} from {p['restaurant_name']} (₹{p['price']})"
                      for p in result["suggestions"][:3])
    return f"It's time for {result['label']}. Popular picks that fit your profile: {names}."
