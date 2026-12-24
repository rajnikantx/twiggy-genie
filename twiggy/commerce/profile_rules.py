"""Turns profile input into the exact values the rest of the system relies on.

Used by sign-up, profile edits and the eval token endpoint, so a diet or an
allergen means the same thing everywhere.

Rule: spelling variants are accepted ("non-veg", "peanuts", "Bangalore"), but a
value that cannot be understood is refused. Guessing could silently weaken a
safety rule.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

from twiggy.core.errors import ApiError

DIETS = ("veg", "jain", "eggetarian", "nonveg")
CITIES = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai")
#: The allergen labels used in the dataset.
ALLERGENS = ("gluten", "tree_nut", "peanut", "soy", "dairy", "egg", "shellfish")

MAX_ALLERGENS = 20
MAX_BUDGET = 1_000_000

_DIET_ALIASES = {
    "veg": "veg", "vegetarian": "veg", "pure veg": "veg", "pure vegetarian": "veg",
    "jain": "jain", "jain veg": "jain", "jain vegetarian": "jain",
    "eggetarian": "eggetarian", "eggitarian": "eggetarian", "egg": "eggetarian",
    "ovo vegetarian": "eggetarian", "veg egg": "eggetarian",
    "nonveg": "nonveg", "non veg": "nonveg", "non vegetarian": "nonveg",
    "nonvegetarian": "nonveg", "omnivore": "nonveg", "any": "nonveg",
    "none": "nonveg", "no restriction": "nonveg",
}

_CITY_ALIASES = {
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru", "blr": "Bengaluru",
    "mumbai": "Mumbai", "bombay": "Mumbai",
    "delhi": "Delhi", "new delhi": "Delhi", "delhi ncr": "Delhi",
    "hyderabad": "Hyderabad", "hyd": "Hyderabad",
    "pune": "Pune", "poona": "Pune",
    "chennai": "Chennai", "madras": "Chennai",
}

MAX_ALLERGEN_NAME = 40

_ALLERGEN_GROUPS = {
    "peanut": ("peanut", "peanuts", "groundnut", "groundnuts", "ground nut", "ground nuts",
               "peanut butter", "mungfali", "moongfali", "moongphali", "mungphali"),
    "tree_nut": ("tree nut", "tree nuts", "treenut", "treenuts", "cashew", "cashews",
                 "almond", "almonds", "walnut", "walnuts", "pistachio", "pistachios",
                 "hazelnut", "hazelnuts", "kaju", "badam", "pista"),
    "dairy": ("dairy", "milk", "lactose", "paneer", "cheese", "butter", "curd", "ghee",
              "cream", "yogurt", "yoghurt", "milk products", "dairy products",
              "doodh", "dudh", "dahi", "malai", "khoya", "mawa"),
    "gluten": ("gluten", "wheat", "maida", "atta", "gehu", "gehun"),
    "soy": ("soy", "soya", "soybean", "soybeans", "tofu", "soy sauce"),
    "egg": ("egg", "eggs", "anda", "ande", "anday"),
    "shellfish": ("shellfish", "shell fish", "prawn", "prawns", "shrimp", "shrimps",
                  "crab", "crabs", "lobster", "lobsters", "crustacean", "crustaceans",
                  "jhinga"),
}
_ALLERGEN_ALIASES: dict[str, tuple[str, ...]] = {
    alias: (canonical,) for canonical, aliases in _ALLERGEN_GROUPS.items() for alias in aliases
}
# "nuts" does not say which kind, so it blocks both. The dataset has no label
# for fish, so "seafood" also keeps "fish", which is matched on dish names.
_GENERIC_NUT = {"nut", "nuts"}
_ALLERGEN_ALIASES.update({
    "nut": ("peanut", "tree_nut"), "nuts": ("peanut", "tree_nut"),
    "seafood": ("shellfish", "fish"), "sea food": ("shellfish", "fish"),
})
_NO_ALLERGEN = {"none", "no", "nil", "na", "n a", "nothing",
                "no allergy", "no allergies", "no allergens"}


_FIELD_NAMES = {
    "diet": ("diet", "diet_type", "dietary_preference"),
    "allergens": ("allergens", "allergies", "allergy"),
    "city": ("city", "location"),
    "address": ("address",),
    "lat": ("lat", "latitude"),
    "lng": ("lng", "lon", "long", "longitude"),
    "budget": ("budget", "default_budget", "max_budget"),
}
_DEFAULTS: dict[str, Any] = {
    "diet": "nonveg", "allergens": [], "city": None, "address": "",
    "lat": None, "lng": None, "budget": None,
}


def _bad(field: str, message: str) -> ApiError:
    return ApiError(400, "INVALID_PROFILE", message, field=field)


def _key(text: str) -> str:
    """'Non-Veg ' -> 'non veg', 'tree_nut' -> 'tree nut'."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def normalize_diet(value: Any) -> str:
    if isinstance(value, str) and _key(value) in _DIET_ALIASES:
        return _DIET_ALIASES[_key(value)]
    raise _bad("diet", f"diet must be one of: {', '.join(DIETS)}.")


def _match_allergen(key: str) -> tuple[str, ...]:
    """Dataset labels for one phrase, or () when nothing in it is recognised.

    Looks at the whole phrase first, then at its words, so "cashew nuts" and
    "lactose intolerance" are understood. Matching too much is the safe side.
    """
    if key in _ALLERGEN_ALIASES:
        return _ALLERGEN_ALIASES[key]
    words = key.split()
    found: list[str] = []
    for size in (2, 1):
        for start in range(len(words) - size + 1):
            part = " ".join(words[start:start + size])
            if part not in _GENERIC_NUT:
                found.extend(_ALLERGEN_ALIASES.get(part, ()))
    if not found and _GENERIC_NUT & set(words):
        found.extend(("peanut", "tree_nut"))
    return tuple(found)


def normalize_allergens(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        if not value.strip() or _key(value) in _NO_ALLERGEN:  # "", "none", "N/A"
            return []
        items: list[Any] = re.split(r"[,;|\n&]|\band\b", value)
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise _bad("allergens", "allergens must be a list of names, e.g. [\"peanut\", \"dairy\"].")

    found: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            raise _bad("allergens", "Each allergen must be text, e.g. \"peanut\".")
        key = _key(item)
        if not key:
            if item.strip():
                # Text we cannot read (another script, symbols). Dropping it
                # silently would remove a safety rule, so refuse instead.
                raise _bad("allergens", "Could not understand an allergen. Use names such as "
                                        "peanut, dairy, gluten, egg, soy, tree nut, shellfish.")
            continue
        if key in _NO_ALLERGEN:
            continue
        matched = _match_allergen(key)
        if matched:
            found.update(matched)
            continue
        # Not one of the dataset's labels (e.g. "sesame"): keep it so it is
        # never lost. Dishes are checked against it by name.
        custom = key.replace(" ", "_")
        if len(custom) > MAX_ALLERGEN_NAME:
            raise _bad("allergens", f"An allergen name can be at most {MAX_ALLERGEN_NAME} characters.")
        found.add(custom)
    if len(found) > MAX_ALLERGENS:
        raise _bad("allergens", f"At most {MAX_ALLERGENS} allergens are supported.")
    order = {name: index for index, name in enumerate(ALLERGENS)}
    return sorted(found, key=lambda name: (order.get(name, len(order)), name))



def known_allergens(phrase: str) -> tuple[str, ...]:
    """Dataset allergen labels named in a short phrase ("peanuts", "tree nuts").

    Returns () when the phrase names none, so free text such as "no rush" never
    becomes an allergen.
    """
    return tuple(dict.fromkeys(_match_allergen(_key(phrase))))


def normalize_city(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        if not value.strip():
            return None
        if _key(value) in _CITY_ALIASES:
            return _CITY_ALIASES[_key(value)]
    raise _bad("city", f"Twiggy delivers in: {', '.join(CITIES)}.")


def _in_range(value: Any, low: float, high: float) -> bool:
    """True for a real, finite number within [low, high].

    Whole numbers are compared directly: JSON can carry one too large to turn
    into a float, and that must be refused, not crash.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return low <= value <= high


def normalize_budget(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = re.sub(r"(?i)₹|rs\.?|inr|/-|,|\s", "", value)
        if not cleaned:
            return None
        try:
            value = float(cleaned)
        except ValueError:
            raise _bad("budget", "budget must be a number of rupees, e.g. 500.") from None
    if not _in_range(value, 1, MAX_BUDGET):
        raise _bad("budget", f"budget must be a number between 1 and {MAX_BUDGET} rupees.")
    return int(value)


def normalize_address(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > 300 or "\x00" in value:
        raise _bad("address", "address must be text of at most 300 characters.")
    return value.strip()


def _coordinate(field: str, limit: float):
    def parse(value: Any) -> float | None:
        if value is None:
            return None
        if not _in_range(value, -limit, limit):
            raise _bad(field, f"{field} must be a number between {-limit:g} and {limit:g}.")
        return float(value)
    return parse


_PARSERS = {
    "diet": normalize_diet,
    "allergens": normalize_allergens,
    "city": normalize_city,
    "address": normalize_address,
    "lat": _coordinate("lat", 90),
    "lng": _coordinate("lng", 180),
    "budget": normalize_budget,
}


def parse_profile(raw: Any, *, partial: bool) -> dict[str, Any]:
    """Validate profile input.

    partial=False (new user): every field is returned, missing ones get defaults.
    partial=True (profile edit): only the fields that were sent are returned.
    """
    if not isinstance(raw, Mapping):
        raise ApiError(400, "INVALID_PROFILE", "The profile must be a JSON object.")
    out: dict[str, Any] = {}
    for field, names in _FIELD_NAMES.items():
        for name in names:
            if name in raw:
                if field == "diet" and raw[name] is None:
                    break  # "diet": null means "not stated"
                out[field] = _PARSERS[field](raw[name])
                break
    if ("lat" in out) != ("lng" in out) or (out.get("lat") is None) != (out.get("lng") is None):
        raise _bad("lat", "lat and lng must be sent together.")
    if not partial:
        out = {**_DEFAULTS, **out}
    return out
