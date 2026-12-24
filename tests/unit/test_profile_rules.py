"""Profile input rules. Pure functions: no database needed."""
from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from twiggy.core.errors import ApiError
from twiggy.commerce.profile_rules import (
    ALLERGENS, normalize_allergens, normalize_budget, normalize_city, normalize_diet,
    parse_profile,
)


@pytest.mark.parametrize("raw, expected", [
    ("veg", "veg"), ("Vegetarian", "veg"), ("pure veg", "veg"),
    ("jain", "jain"), ("Jain", "jain"),
    ("eggetarian", "eggetarian"), ("Eggitarian", "eggetarian"),
    ("nonveg", "nonveg"), ("non-veg", "nonveg"), ("Non Veg", "nonveg"),
    ("non_veg", "nonveg"), ("non-vegetarian", "nonveg"),
])
def test_diet_spelling_variants(raw, expected):
    assert normalize_diet(raw) == expected


@pytest.mark.parametrize("raw", ["keto", "", "vegan-ish", 5, None, ["veg"]])
def test_unknown_diet_is_refused_not_guessed(raw):
    with pytest.raises(ApiError) as error:
        normalize_diet(raw)
    assert error.value.status == 400 and error.value.field == "diet"


@pytest.mark.parametrize("raw, expected", [
    (["peanut"], ["peanut"]),
    (["Peanuts"], ["peanut"]),
    (["groundnut"], ["peanut"]),
    (["tree_nut"], ["tree_nut"]),
    (["tree nuts"], ["tree_nut"]),
    (["cashew nuts"], ["tree_nut"]),
    (["nuts"], ["tree_nut", "peanut"]),
    (["milk"], ["dairy"]),
    (["lactose intolerance"], ["dairy"]),
    (["wheat"], ["gluten"]),
    (["soya"], ["soy"]),
    (["eggs"], ["egg"]),
    (["prawns"], ["shellfish"]),
    (["peanut butter"], ["peanut"]),
    (["mungfali", "doodh"], ["peanut", "dairy"]),
    (["seafood"], ["shellfish", "fish"]),
    (["dairy", "peanut", "dairy", "PEANUT"], ["peanut", "dairy"]),
    ("peanuts, dairy and gluten", ["gluten", "peanut", "dairy"]),
    ([], []), (None, []), ("none", []), ("N/A", []), ("", []), (["none"], []),
    (["sesame"], ["sesame"]),
    (["Sesame Seeds"], ["sesame_seeds"]),
])
def test_allergen_synonyms(raw, expected):
    assert normalize_allergens(raw) == expected


def test_allergens_come_back_in_a_stable_order():
    shuffled = ["shellfish", "egg", "dairy", "soy", "peanut", "tree_nut", "gluten"]
    assert normalize_allergens(shuffled) == list(ALLERGENS)


@pytest.mark.parametrize("raw", [5, {"peanut": True}, ["peanut", 5], [None]])
def test_allergens_of_the_wrong_type_are_refused(raw):
    with pytest.raises(ApiError) as error:
        normalize_allergens(raw)
    assert error.value.field == "allergens"


def test_an_unreadable_allergen_is_refused_not_dropped():
    # Dropping it silently would remove a safety rule.
    with pytest.raises(ApiError):
        normalize_allergens(["मूंगफली"])
    with pytest.raises(ApiError):
        normalize_allergens(["x" * 60])


def test_too_many_allergens_are_refused():
    with pytest.raises(ApiError):
        normalize_allergens([f"thing{i}" for i in range(25)])


@given(st.lists(st.text(max_size=30), max_size=8))
def test_allergen_normalising_is_stable(items):
    try:
        once = normalize_allergens(items)
    except ApiError:
        return
    assert len(once) == len(set(once))
    assert normalize_allergens(once) == once


@pytest.mark.parametrize("raw, expected", [
    ("Bengaluru", "Bengaluru"), ("bangalore", "Bengaluru"), ("MUMBAI", "Mumbai"),
    ("Bombay", "Mumbai"), ("New Delhi", "Delhi"), (" pune ", "Pune"),
    ("Madras", "Chennai"), ("hyderabad", "Hyderabad"), (None, None), ("", None),
])
def test_city_aliases(raw, expected):
    assert normalize_city(raw) == expected


@pytest.mark.parametrize("raw", ["Kolkata", "Paris", 7, ["Pune"]])
def test_a_city_twiggy_does_not_serve_is_refused(raw):
    with pytest.raises(ApiError) as error:
        normalize_city(raw)
    assert error.value.field == "city"


@pytest.mark.parametrize("raw, expected", [
    (500, 500), (500.0, 500), ("500", 500), ("₹500", 500), ("Rs. 1,200", 1200),
    (None, None), ("", None), (1, 1),
])
def test_budget_forms(raw, expected):
    assert normalize_budget(raw) == expected


@pytest.mark.parametrize("raw", [0, -5, True, "lots", [500], 10**400, float("nan"),
                                 float("inf"), 5_000_000])
def test_a_budget_that_makes_no_sense_is_refused(raw):
    with pytest.raises(ApiError) as error:
        normalize_budget(raw)
    assert error.value.field == "budget"


def test_a_new_profile_gets_defaults_for_missing_fields():
    assert parse_profile({}, partial=False) == {
        "diet": "nonveg", "allergens": [], "city": None, "address": "",
        "lat": None, "lng": None, "budget": None,
    }


def test_the_contract_profile_shape():
    profile = parse_profile(
        {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
        partial=False)
    assert profile["diet"] == "veg"
    assert profile["allergens"] == ["peanut"]
    assert profile["city"] == "Bengaluru"
    assert profile["budget"] == 500


def test_a_profile_edit_returns_only_what_was_sent():
    assert parse_profile({"budget": 300}, partial=True) == {"budget": 300}
    assert parse_profile({"allergies": ["milk"]}, partial=True) == {"allergens": ["dairy"]}


def test_unknown_fields_are_ignored():
    assert parse_profile({"favourite_colour": "blue"}, partial=True) == {}


@pytest.mark.parametrize("raw", [[], "veg", 5, None])
def test_a_profile_must_be_an_object(raw):
    with pytest.raises(ApiError):
        parse_profile(raw, partial=False)


def test_lat_and_lng_must_come_together():
    with pytest.raises(ApiError):
        parse_profile({"lat": 12.9}, partial=True)
    with pytest.raises(ApiError):
        parse_profile({"lat": 12.9, "lng": None}, partial=True)
    assert parse_profile({"lat": 12.9, "lng": 77.6}, partial=True) == {"lat": 12.9, "lng": 77.6}
    with pytest.raises(ApiError):
        parse_profile({"lat": 120, "lng": 77.6}, partial=True)
