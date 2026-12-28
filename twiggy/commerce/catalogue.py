"""The read-only catalogue: restaurant search and menus.

Restaurants and dishes never change while the service runs, so they are read
from Postgres once and searched in memory. Everything returned here is already
filtered for the user: a dish that breaks their diet or contains one of their
allergens is never offered as a match.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from twiggy.commerce import geo, guardrails
from twiggy.core.db import Database
from twiggy.core.errors import ApiError
from twiggy.commerce.profile_rules import CITIES, normalize_allergens, normalize_city
from twiggy.commerce.sanitize import sanitize_description

DEFAULT_LIMIT, MAX_LIMIT = 10, 50
DISHES_PER_RESTAURANT = 5
SORTS = ("rating", "eta", "price", "distance")


@dataclass(frozen=True)
class Catalogue:
    restaurants: dict[str, dict]
    dishes: dict[str, dict]
    menus: dict[str, list[dict]]  # restaurant id -> its dishes, in id order


def load_catalogue(db: Database) -> Catalogue:
    with db.connection() as conn:
        restaurant_rows = conn.execute(
            "select id, name, city, cuisine, description, lat, lng, rating, open_hours, "
            "is_open, price_band from restaurants order by id").fetchall()
        dish_rows = conn.execute(
            "select id, restaurant_id, name, base_name, veg_type, jain_friendly, spice_level, "
            "allergens, price, prep_minutes, rating from dishes order by id").fetchall()
    restaurants: dict[str, dict] = {}
    for row in restaurant_rows:
        # The raw description stops here. Only the cleaned text is kept in memory.
        safe, flagged = sanitize_description(
            row["description"], cuisine=row["cuisine"], city=row["city"])
        restaurants[row["id"]] = {**row, "description": safe, "description_flagged": flagged}
    dishes = {row["id"]: dict(row) for row in dish_rows}
    menus: dict[str, list[dict]] = {restaurant_id: [] for restaurant_id in restaurants}
    for dish in dishes.values():
        menus[dish["restaurant_id"]].append(dish)
    return Catalogue(restaurants=restaurants, dishes=dishes, menus=menus)


# --- small helpers -----------------------------------------------------------

def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def _tokens(text: str) -> list[str]:
    """Search words, with a plural 's' dropped ("biryanis" finds "Biryani")."""
    return [word[:-1] if len(word) > 3 and word.endswith("s") else word
            for word in _key(text).split()]


def _contains_all(haystack: str, tokens: Iterable[str]) -> bool:
    """Every token matches a word of `haystack`: words by their start ("dessert"
    finds "desserts"), numbers exactly ("7" must not find "97" or "71")."""
    words = haystack.split()
    return all(
        any(word == token if token.isdigit() else word.startswith(token) for word in words)
        for token in tokens)


def normalize_id(value: Any, prefix: str) -> str:
    """' r001 ' -> 'R001'. An id of the wrong kind becomes '' and is simply not found."""
    text = str(value).strip().upper() if value is not None else ""
    return text if text.startswith(prefix) else ""


def get_restaurant(catalogue: Catalogue, restaurant_id: Any) -> dict:
    restaurant = catalogue.restaurants.get(normalize_id(restaurant_id, "R"))
    if restaurant is None and isinstance(restaurant_id, str) and restaurant_id.strip():
        # Agents often pass the name the user gave them. Only an exact name counts
        # (ignoring case and spacing), and only if exactly one restaurant has it.
        wanted = _key(restaurant_id)
        matches = [r for r in catalogue.restaurants.values() if _key(r["name"]) == wanted]
        if len(matches) == 1:
            restaurant = matches[0]
    if restaurant is None:
        raise ApiError(404, "NOT_FOUND",
                       f"No restaurant with id or exact name {restaurant_id!r}. Restaurant ids "
                       "look like R001; find them with search_restaurants.")
    return restaurant


def get_dish(catalogue: Catalogue, dish_id: Any) -> dict:
    dish = catalogue.dishes.get(normalize_id(dish_id, "D"))
    if dish is None:
        raise ApiError(404, "NOT_FOUND",
                       f"No dish with id {dish_id!r}. Dish ids look like D0001; "
                       "find them with get_menu or search_restaurants.")
    return dish


def restaurant_view(restaurant: Mapping[str, Any], profile: Mapping[str, Any]) -> dict:
    km = geo.distance_km(profile, restaurant)
    view = {
        "id": restaurant["id"], "name": restaurant["name"], "city": restaurant["city"],
        "cuisine": restaurant["cuisine"], "description": restaurant["description"],
        "rating": restaurant["rating"], "price_band": restaurant["price_band"],
        "is_open": restaurant["is_open"], "open_hours": restaurant["open_hours"],
        "distance_km": round(km, 1), "travel_minutes": geo.travel_minutes(km),
    }
    if profile.get("city") and profile["city"] != restaurant["city"]:
        view["outside_your_city"] = True
    return view


def dish_view(dish: Mapping[str, Any], travel: int) -> dict:
    return {
        "id": dish["id"], "name": dish["name"], "price": dish["price"],
        "veg_type": dish["veg_type"], "jain_friendly": dish["jain_friendly"],
        "spice_level": dish["spice_level"], "allergens": list(dish["allergens"]),
        "prep_minutes": dish["prep_minutes"], "eta_minutes": dish["prep_minutes"] + travel,
        "rating": dish["rating"],
    }


def _number(value: Any, name: str) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ApiError(400, "INVALID_REQUEST", f"{name} must be a number.", field=name)
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ApiError(400, "INVALID_REQUEST", f"{name} must be a number.", field=name) from None


def _city(value: Any) -> str | None:
    try:
        return normalize_city(value)
    except ApiError:
        raise ApiError(400, "INVALID_REQUEST",
                       f"Twiggy delivers in: {', '.join(CITIES)}.", field="city") from None


# --- search ------------------------------------------------------------------

def search_restaurants(
    catalogue: Catalogue, profile: Mapping[str, Any], *,
    city: Any = None, cuisine: Any = None, query: Any = None, veg_only: bool = False,
    max_price: Any = None, min_rating: Any = None, max_eta_minutes: Any = None,
    min_spice: Any = None, max_spice: Any = None, exclude_allergens: Any = None,
    include_closed: bool = False, sort: str = "rating", limit: Any = None,
) -> dict:
    """Restaurants with at least one dish this user may order that fits the filters.

    `city` defaults to the profile's city. Each restaurant lists its best
    matching dishes; `matching_dish_count` is the full count.
    """
    search_city = _city(city) or profile.get("city")
    max_price_n = _number(max_price, "max_price")
    min_rating_n = _number(min_rating, "min_rating")
    max_eta_n = _number(max_eta_minutes, "max_eta_minutes")
    min_spice_n = _number(min_spice, "min_spice")
    max_spice_n = _number(max_spice, "max_spice")
    extra_allergens = normalize_allergens(exclude_allergens) if exclude_allergens else []
    if sort not in SORTS:
        raise ApiError(400, "INVALID_REQUEST", f"sort must be one of: {', '.join(SORTS)}.",
                       field="sort")
    limit_n = int(min(MAX_LIMIT, max(1, _number(limit, "limit") or DEFAULT_LIMIT)))
    cuisine_tokens = _tokens(cuisine) if cuisine else []
    query_tokens = _tokens(query) if query else []
    # If the query matches actual dish names in the catalogue (e.g. "biryani", "dosa", "chaat"),
    # require matching dishes rather than returning unrelated items from a restaurant whose name
    # happens to contain that word (e.g. "Biryani Express 31", a Desserts shop).
    query_matches_any_dish = bool(query_tokens) and any(
        _contains_all(_key(dish["name"]), query_tokens) for dish in catalogue.dishes.values())
    # Extra allergens named in this request are added to the profile's, never swapped for them.
    strict_profile = {**profile, "allergens": [*(profile.get("allergens") or []), *extra_allergens]}

    # Each stage narrows the candidate dishes. Counting survivors per stage lets
    # an empty result say which filter removed everything.
    found: list[dict] = []
    survivors = {name: 0 for name in (
        "city", "open", "cuisine", "query", "diet_and_allergens", "veg_only", "max_price",
        "spice", "max_eta_minutes", "min_rating")}

    for restaurant in catalogue.restaurants.values():
        if search_city and restaurant["city"] != search_city:
            continue
        menu = catalogue.menus[restaurant["id"]]
        survivors["city"] += len(menu)
        if not restaurant["is_open"] and not include_closed:
            continue
        survivors["open"] += len(menu)
        if cuisine_tokens and not _contains_all(_key(restaurant["cuisine"]), cuisine_tokens):
            continue
        survivors["cuisine"] += len(menu)

        travel = geo.travel_minutes(geo.distance_km(profile, restaurant))
        whole_restaurant_matches = (
            bool(query_tokens)
            and not query_matches_any_dish
            and _contains_all(_key(restaurant["name"] + " " + restaurant["cuisine"]), query_tokens)
        )
        # A closed restaurant can be listed (include_closed) but its dishes are
        # still judged on diet and allergens only, so the list stays useful.
        judged_as = {**restaurant, "is_open": True}
        matching: list[dict] = []
        for dish in menu:
            if query_tokens and not whole_restaurant_matches and not _contains_all(
                    _key(dish["name"]), query_tokens):
                continue
            survivors["query"] += 1
            if guardrails.check_dish(strict_profile, dish, judged_as):
                continue
            survivors["diet_and_allergens"] += 1
            if veg_only and dish["veg_type"] != "veg":
                continue
            survivors["veg_only"] += 1
            if max_price_n is not None and dish["price"] > max_price_n:
                continue
            survivors["max_price"] += 1
            if min_spice_n is not None and dish["spice_level"] < min_spice_n:
                continue
            if max_spice_n is not None and dish["spice_level"] > max_spice_n:
                continue
            survivors["spice"] += 1
            if max_eta_n is not None and dish["prep_minutes"] + travel > max_eta_n:
                continue
            survivors["max_eta_minutes"] += 1
            if min_rating_n is not None and restaurant["rating"] < min_rating_n:
                continue
            survivors["min_rating"] += 1
            matching.append(dish)
        if not matching:
            continue
        matching.sort(key=lambda d: (-d["rating"], d["price"], d["id"]))
        view = restaurant_view(restaurant, profile)
        view["eta_minutes"] = min(d["prep_minutes"] for d in matching) + travel
        view["min_price"] = min(d["price"] for d in matching)
        view["matching_dish_count"] = len(matching)
        view["matching_dishes"] = [dish_view(d, travel) for d in matching[:DISHES_PER_RESTAURANT]]
        found.append(view)

    order = {
        "rating": lambda r: (-r["rating"], r["eta_minutes"], r["id"]),
        "eta": lambda r: (r["eta_minutes"], -r["rating"], r["id"]),
        "price": lambda r: (r["min_price"], -r["rating"], r["id"]),
        "distance": lambda r: (r["distance_km"], -r["rating"], r["id"]),
    }[sort]
    found.sort(key=order)

    result: dict[str, Any] = {
        "city": search_city, "total_found": len(found), "restaurants": found[:limit_n],
        "notes": [],
    }
    if not search_city:
        result["notes"].append("No city on the profile and none given: searched all cities.")
    unverified = guardrails.unverified_allergens(strict_profile)
    if unverified:
        result["notes"].append(
            "The menu data has no label for: " + ", ".join(a.replace("_", " ") for a in unverified)
            + ". Dishes were checked by name only; tell the user this cannot be fully verified.")
    if not found:
        result["notes"].extend(_why_empty(
            catalogue, strict_profile, search_city, survivors,
            asked={"cuisine": bool(cuisine_tokens), "query": bool(query_tokens),
                   "veg_only": veg_only, "max_price": max_price_n is not None,
                   "spice": min_spice_n is not None or max_spice_n is not None,
                   "max_eta_minutes": max_eta_n is not None,
                   "min_rating": min_rating_n is not None}))
    return result


_STAGE_TEXT = {
    "city": "Twiggy has no restaurants in that city.",
    "open": "Every restaurant there is closed right now.",
    "cuisine": "No open restaurant of that cuisine in this city.",
    "query": "Nothing on the menus matches those words in this city.",
    "diet_and_allergens": "Every dish that matches is ruled out by the user's diet or allergens. "
                          "Do not work around this; offer an alternative instead.",
    "veg_only": "No vegetarian dish matches.",
    "max_price": "Nothing matches at or under that price.",
    "spice": "Nothing matches that spice level.",
    "max_eta_minutes": "Nothing that matches can arrive within that time.",
    "min_rating": "No matching restaurant has that rating.",
}


def _why_empty(catalogue: Catalogue, profile: Mapping[str, Any], city: str | None,
               survivors: Mapping[str, int], asked: Mapping[str, bool]) -> list[str]:
    notes: list[str] = []
    for stage, count in survivors.items():
        if count == 0 and asked.get(stage, True):
            notes.append("No results: " + _STAGE_TEXT[stage])
            break
    # What this user CAN order here, by cuisine, so the agent can offer something real.
    available: dict[str, int] = {}
    for restaurant in catalogue.restaurants.values():
        if not restaurant["is_open"] or (city and restaurant["city"] != city):
            continue
        allowed = sum(1 for dish in catalogue.menus[restaurant["id"]]
                      if not guardrails.check_dish(profile, dish, restaurant))
        if allowed:
            available[restaurant["cuisine"]] = available.get(restaurant["cuisine"], 0) + allowed
    if available:
        listed = ", ".join(f"{cuisine} ({count} dishes)"
                           for cuisine, count in sorted(available.items(), key=lambda kv: -kv[1]))
        notes.append(f"Safe for this user{' in ' + city if city else ''}: {listed}.")
    return notes


# --- menu --------------------------------------------------------------------

def get_menu(
    catalogue: Catalogue, profile: Mapping[str, Any], restaurant_id: Any, *,
    query: Any = None, max_price: Any = None, max_spice: Any = None, only_allowed: bool = False,
) -> dict:
    """A restaurant's dishes. Each one says whether THIS user may order it, and why not."""
    restaurant = get_restaurant(catalogue, restaurant_id)
    max_price_n = _number(max_price, "max_price")
    max_spice_n = _number(max_spice, "max_spice")
    query_tokens = _tokens(query) if query else []
    travel = geo.travel_minutes(geo.distance_km(profile, restaurant))

    dishes: list[dict] = []
    allowed_count = 0
    for dish in catalogue.menus[restaurant["id"]]:
        if query_tokens and not _contains_all(_key(dish["name"]), query_tokens):
            continue
        if max_price_n is not None and dish["price"] > max_price_n:
            continue
        if max_spice_n is not None and dish["spice_level"] > max_spice_n:
            continue
        blocks = guardrails.check_dish(profile, dish, restaurant)
        if blocks and only_allowed:
            continue
        view = dish_view(dish, travel)
        view["allowed"] = not blocks
        view["blocked_reasons"] = [block.to_dict() for block in blocks]
        allowed_count += not blocks
        dishes.append(view)

    notes: list[str] = []
    if not restaurant["is_open"]:
        notes.append(f"{restaurant['name']} is closed and cannot take orders.")
    unverified = guardrails.unverified_allergens(profile)
    if unverified:
        notes.append(
            "The menu data has no label for: " + ", ".join(a.replace("_", " ") for a in unverified)
            + ". Dishes were checked by name only; tell the user this cannot be fully verified.")
    return {
        "restaurant": restaurant_view(restaurant, profile),
        "dish_count": len(dishes), "allowed_count": allowed_count, "dishes": dishes,
        "notes": notes,
    }
