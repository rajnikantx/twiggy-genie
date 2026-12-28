"""Time-of-day suggestions: what fits this user right now.

The meal is chosen from the clock in India (all six Twiggy cities share one
time zone). The dishes come from the ordinary search, so they already respect
the user's diet, allergens and city, and only open restaurants are listed.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from twiggy.commerce.catalogue import Catalogue, search_restaurants
from twiggy.core.errors import ApiError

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

# weather -> (cuisines to look in, extra search filters). "pleasant" changes nothing.
WEATHER_PICKS: dict[str, tuple[tuple[str, ...], dict[str, int]]] = {
    "rainy": (("Street Food", "Chinese", "North Indian"), {"min_spice": 2}),   # hot and spicy
    "hot": (("Healthy", "Desserts", "South Indian"), {"max_spice": 2}),        # light and mild
    "cold": (("Biryani", "North Indian", "Chinese"), {"min_spice": 3}),        # warming
}
WEATHER_WHY = {"rainy": "Good for a rainy day", "hot": "Light for a hot day",
               "cold": "Warming for a chilly day"}


def meal_at(now: datetime) -> str:
    """The meal for a moment in time, judged on the clock in India."""
    hour = now.astimezone(IST).hour
    current = "late_night"                      # 23:00 to 04:59
    for meal, (start, _, _) in MEALS.items():
        if hour >= start:
            current = meal
    return current


def suggest(catalogue: Catalogue, profile: Mapping[str, Any], *, meal: Any = None,
            count: Any = None, now: datetime | None = None,
            weather: Mapping[str, Any] | None = None,
            usual: Mapping[str, Any] | None = None) -> dict:
    """Up to `count` dishes for the current meal, at most one per restaurant.

    With `weather` (from `Weather.for_city`), up to half of them are chosen for
    the weather: spicy street food in the rain, light dishes in the heat.
    """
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

    seen: set[str] = set()

    def gather(in_cuisines: tuple[str | None, ...], how_many: int, why: str, **filters: int) -> list[dict]:
        found_picks: list[dict] = []
        for with_budget in ((True, False) if budget else (False,)):
            for cuisine in in_cuisines:
                found = search_restaurants(
                    catalogue, profile, cuisine=cuisine, sort="rating", limit=5,
                    max_price=budget if with_budget else None, **filters)
                for restaurant in found["restaurants"]:
                    if restaurant["id"] in seen or not restaurant["matching_dishes"]:
                        continue
                    seen.add(restaurant["id"])
                    dish = restaurant["matching_dishes"][0]
                    found_picks.append({
                        **dish, "restaurant_id": restaurant["id"],
                        "restaurant_name": restaurant["name"], "cuisine": restaurant["cuisine"],
                        "why": why})
            if len(found_picks) >= how_many:
                break
        found_picks.sort(key=lambda p: (-p["rating"], p["price"], p["id"]))
        return found_picks[:how_many]

    picks: list[dict] = []
    condition = (weather or {}).get("condition")
    if condition in WEATHER_PICKS and wanted > 1:
        weather_cuisines, filters = WEATHER_PICKS[condition]
        picks += gather(weather_cuisines, (wanted + 1) // 2, WEATHER_WHY[condition], **filters)
    picks += gather(cuisines, wanted - len(picks), f"Popular for {LABELS[meal]}")
    if not picks:
        # Some cities don't have restaurants in a meal's preferred cuisines (e.g. Hyderabad late night).
        # Fall back to top-rated open dishes across all cuisines in the user's city.
        picks += gather((None,), wanted, "Top-rated open near you")

    notes = []
    if not picks:
        notes.append("Nothing open in the user's city fits their diet and allergens for this meal.")
    elif budget and any(p["price"] > budget for p in picks):
        notes.append(f"Some suggestions cost more than the user's budget of ₹{budget}.")
    return {"meal": meal, "label": LABELS[meal], "greeting": greeting,
            "local_time": now.astimezone(IST).strftime("%H:%M"), "city": profile.get("city"),
            "weather": dict(weather) if weather else None,
            "usual": dict(usual) if usual else None,
            "suggestions": picks, "notes": notes}


def as_sentence(result: Mapping[str, Any]) -> str:
    """One line for the chat: "It's time for dinner. Popular picks near you: ..."."""
    usual = result.get("usual")
    usual_lead = (f"Want your usual ({usual['dish_name']} from {usual['restaurant_name']}, "
                  f"₹{usual['price']})? " if usual else "")
    if not result["suggestions"]:
        return usual_lead.strip()
    names = "; ".join(f"{p['name']} from {p['restaurant_name']} (₹{p['price']})"
                      for p in result["suggestions"][:3])
    weather = result.get("weather")
    lead = f"It's time for {result['label']}."
    if weather and weather["condition"] in WEATHER_PICKS:
        lead = f"{weather['summary']}, and it's time for {result['label']}."
    return f"{usual_lead}{lead} Popular picks that fit your profile: {names}."
