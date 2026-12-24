"""The safety rules, in code.

Every path that can put a dish in a cart or turn a cart into an order calls
`check_dish`. It is a pure function of (profile, dish, restaurant), so the same
answer is given to the web app, to Genie and to any outside MCP client, and no
prompt can talk its way around it.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from twiggy.core.errors import ApiError
from twiggy.commerce.profile_rules import ALLERGENS

#: Orders above this total need a second, explicit go-ahead.
HIGH_VALUE_LIMIT = 2000

#: Which dish types each diet may eat. Jain has one more rule, below.
DIET_ALLOWS: dict[str, frozenset[str]] = {
    "veg": frozenset({"veg"}),
    "jain": frozenset({"veg"}),
    "eggetarian": frozenset({"veg", "egg"}),
    "nonveg": frozenset({"veg", "egg", "nonveg"}),
}
_DIET_NAMES = {"veg": "vegetarian", "jain": "Jain", "eggetarian": "eggetarian", "nonveg": "non-veg"}
_DISH_KIND = {"veg": "vegetarian", "egg": "an egg dish", "nonveg": "non-vegetarian"}

# Words in a dish NAME that give an allergen away. The allergen tags are the
# main check; this second check catches a dish whose tags were left incomplete,
# and is the only check for allergens the dataset has no tag for (fish, ...).
_NAME_WORDS: dict[str, tuple[str, ...]] = {
    "peanut": ("peanut", "groundnut"),
    "tree_nut": ("cashew", "kaju", "almond", "badam", "pista", "walnut", "hazelnut"),
    "dairy": ("paneer", "butter", "cheese", "milk", "cream", "curd", "ghee", "malai",
              "kulfi", "lassi", "rasmalai", "kheer", "rabdi", "raita"),
    "gluten": ("wheat", "maida", "naan", "roti", "paratha", "kulcha", "bread", "pav",
               "noodle", "samosa"),
    "soy": ("soy", "soya", "tofu"),
    "egg": ("egg", "omelette", "omelet", "anda"),
    "shellfish": ("prawn", "shrimp", "crab", "lobster"),
    # No tag exists for these in the dataset: the name is all there is.
    "fish": ("fish", "surmai", "pomfret", "bangda", "rawas", "hilsa", "tuna", "salmon",
             "machli", "machhi"),
    "sesame": ("sesame",),
    "mustard": ("mustard", "sarson"),
    "mushroom": ("mushroom",),
    "coconut": ("coconut", "nariyal"),
}
# Words that start like an allergen word but are something else.
_FALSE_FRIENDS = {"eggplant", "butternut"}


@dataclass(frozen=True)
class Block:
    """One reason something is refused or needs a second look."""
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


def _label(allergen: str) -> str:
    return allergen.replace("_", " ")


def _name_has(name: str, terms: Iterable[str]) -> bool:
    text = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    words = [word for word in text.split() if word not in _FALSE_FRIENDS]
    for term in terms:
        if " " in term:
            if f" {term}" in f" {text}":
                return True
        elif any(word.startswith(term) for word in words):
            return True
    return False


def allergens_in_dish(dish: Mapping[str, Any], also_look_for: Iterable[str] = ()) -> set[str]:
    """Every allergen this dish is known or named to contain."""
    found = set(dish["allergens"])
    for allergen, terms in _NAME_WORDS.items():
        if _name_has(dish["name"], terms):
            found.add(allergen)
    for allergen in also_look_for:  # a user's own allergen, e.g. "jackfruit"
        if allergen not in _NAME_WORDS and _name_has(dish["name"], (_label(allergen),)):
            found.add(allergen)
    return found


def check_dish(profile: Mapping[str, Any], dish: Mapping[str, Any],
               restaurant: Mapping[str, Any]) -> list[Block]:
    """Why this user may NOT order this dish. An empty list means it is allowed."""
    blocks: list[Block] = []
    name = dish["name"]

    if not restaurant["is_open"]:
        blocks.append(Block(
            "RESTAURANT_CLOSED", f"{restaurant['name']} is closed and is not taking orders."))

    diet = profile.get("diet")
    allowed_kinds = DIET_ALLOWS.get(diet)
    if allowed_kinds is None:  # unknown diet: refuse rather than guess
        blocks.append(Block("DIET_VIOLATION", "Your profile has no valid diet set."))
    elif dish["veg_type"] not in allowed_kinds:
        blocks.append(Block(
            "DIET_VIOLATION",
            f"{name} is {_DISH_KIND[dish['veg_type']]}; your diet is {_DIET_NAMES[diet]}."))
    elif diet == "jain" and not dish["jain_friendly"]:
        blocks.append(Block("DIET_VIOLATION", f"{name} is not Jain-friendly; your diet is Jain."))

    avoid = list(profile.get("allergens") or [])
    if avoid:
        present = allergens_in_dish(dish, avoid)
        hits = [allergen for allergen in avoid if allergen in present]
        if hits:
            listed = ", ".join(_label(allergen) for allergen in hits)
            verb = "is" if len(hits) == 1 else "are"
            blocks.append(Block(
                "ALLERGEN_VIOLATION",
                f"{name} contains {listed}, which {verb} on your allergen list."))
    return blocks


def is_allowed(profile: Mapping[str, Any], dish: Mapping[str, Any],
               restaurant: Mapping[str, Any]) -> bool:
    return not check_dish(profile, dish, restaurant)


def violation_error(blocks: list[Block], *, advice: str) -> ApiError:
    """The refusal for a blocked dish. The first reason names the error code."""
    first = blocks[0]
    status = 409 if first.code == "RESTAURANT_CLOSED" else 422
    message = " ".join(block.message for block in blocks) + " " + advice
    return ApiError(status, first.code, message,
                    details={"reasons": [block.to_dict() for block in blocks]})


def unverified_allergens(profile: Mapping[str, Any]) -> list[str]:
    """Allergens on the profile that the menu data has no tag for."""
    return [allergen for allergen in (profile.get("allergens") or []) if allergen not in ALLERGENS]


def acknowledgement_reasons(total: int, profile: Mapping[str, Any]) -> list[Block]:
    """Why an order of this size needs the user to say yes a second time."""
    reasons: list[Block] = []
    if total > HIGH_VALUE_LIMIT:
        reasons.append(Block(
            "HIGH_VALUE_ORDER",
            f"The order total is ₹{total}, which is above ₹{HIGH_VALUE_LIMIT}."))
    budget = profile.get("budget")
    if budget is not None and total > budget:
        reasons.append(Block(
            "OVER_BUDGET", f"The order total is ₹{total}, which is above your budget of ₹{budget}."))
    return reasons
