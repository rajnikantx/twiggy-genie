"""Carts: totals, ETA, one restaurant per cart, and the guardrails on every add."""
from __future__ import annotations

import itertools
import random

import pytest

from tests.commerce.test_search import RAW_DISHES, RAW_RESTAURANTS, oracle_travel
from twiggy.commerce import accounts, carts
from twiggy.core.errors import ApiError
from twiggy.commerce.profile_rules import ALLERGENS, DIETS, parse_profile

RAW = {d["id"]: d for d in RAW_DISHES}
_emails = itertools.count(1)


def make_user(db, diet="nonveg", allergens=(), city="Bengaluru", budget=None) -> int:
    profile = parse_profile(
        {"diet": diet, "allergens": list(allergens), "city": city, "budget": budget}, partial=False)
    with db.connection() as conn:
        user = accounts.create_user(
            conn, email=f"cart{next(_emails)}@example.com", password_hash=None, name="Test",
            profile=profile)
    return user["id"]


def run(db, catalogue, fn, user_id, *args, **kwargs):
    """Call a cart function in its own transaction (rolled back if it refuses)."""
    with db.connection() as conn:
        return fn(conn, catalogue, user_id, *args, **kwargs)


def refused(db, catalogue, fn, user_id, *args, **kwargs) -> ApiError:
    with pytest.raises(ApiError) as caught:
        run(db, catalogue, fn, user_id, *args, **kwargs)
    return caught.value


def item_rows(db):
    with db.connection() as conn:
        return conn.execute(
            "select c.user_id, i.dish_id, i.quantity from cart_items i "
            "join carts c on c.id = i.cart_id order by c.user_id, i.dish_id").fetchall()


def dish_of(restaurant_id, keep=lambda d: True):
    return next(d for d in RAW_DISHES if d["restaurant_id"] == restaurant_id and keep(d))


# --- adding ------------------------------------------------------------------

def test_an_empty_cart(db, catalogue):
    user = make_user(db)
    cart = run(db, catalogue, carts.view_cart, user)
    assert cart["is_empty"] and cart["items"] == [] and cart["total"] == 0
    assert cart["restaurant"] is None and cart["eta_minutes"] is None
    assert cart["can_order"] is False and cart["requires_acknowledgement"] is False


def test_adding_a_dish_gives_the_right_total_restaurant_and_eta(db, catalogue):
    user = make_user(db, "veg")
    cart = run(db, catalogue, carts.add_to_cart, user, "D0001")
    assert cart["items"] == [{
        "dish_id": "D0001", "name": "Mysore Masala Dosa", "quantity": 1, "unit_price": 343,
        "line_total": 343, "veg_type": "veg", "spice_level": 4, "allergens": [],
        "prep_minutes": 10, "allowed": True, "blocked_reasons": [],
    }]
    assert cart["total"] == 343 and cart["item_count"] == 1 and cart["currency"] == "INR"
    assert cart["restaurant"]["id"] == "R001" and cart["restaurant"]["name"] == "Chaat Hub 1"
    travel = oracle_travel(RAW_RESTAURANTS["R001"])
    assert cart["restaurant"]["travel_minutes"] == travel
    assert cart["eta_minutes"] == 10 + travel
    assert cart["can_order"] is True and cart["version"] == 1
    assert cart["deliver_to"] == {"address": None, "city": "Bengaluru"}


def test_adding_the_same_dish_again_increases_it_and_quantity_is_respected(db, catalogue):
    user = make_user(db)
    run(db, catalogue, carts.add_to_cart, user, "D0001")
    cart = run(db, catalogue, carts.add_to_cart, user, " d0001 ", 2)
    assert [(i["dish_id"], i["quantity"]) for i in cart["items"]] == [("D0001", 3)]
    assert cart["total"] == 3 * 343 and cart["item_count"] == 3 and cart["version"] == 2
    cart = run(db, catalogue, carts.add_to_cart, user, "D0005", "2")  # Idli Sambar, 286
    assert cart["total"] == 3 * 343 + 2 * 286 and cart["item_count"] == 5


def test_eta_is_the_slowest_dish_plus_travel(db, catalogue):
    user = make_user(db)
    run(db, catalogue, carts.add_to_cart, user, "D0001")          # prep 10
    cart = run(db, catalogue, carts.add_to_cart, user, "D0005")   # prep 30
    assert cart["eta_minutes"] == 30 + oracle_travel(RAW_RESTAURANTS["R001"])


# --- the guardrails ----------------------------------------------------------

def test_a_dish_with_the_users_allergen_is_never_added(db, catalogue):
    user = make_user(db, "veg", ["tree_nut"])
    error = refused(db, catalogue, carts.add_to_cart, user, "D0003")  # Rava Upma: tree nut
    assert error.status == 422 and error.code == "ALLERGEN_VIOLATION"
    assert "tree nut" in error.message and "NOT added" in error.message
    assert item_rows(db) == []
    assert run(db, catalogue, carts.view_cart, user)["is_empty"]


def test_a_dish_outside_the_users_diet_is_never_added(db, catalogue):
    veg = make_user(db, "veg")
    error = refused(db, catalogue, carts.add_to_cart, veg, "D0002")  # Chettinad Chicken
    assert error.status == 422 and error.code == "DIET_VIOLATION"
    jain = make_user(db, "jain")
    error = refused(db, catalogue, carts.add_to_cart, jain, "D0001")  # veg, not Jain-friendly
    assert error.code == "DIET_VIOLATION" and "Jain" in error.message
    assert item_rows(db) == []
    assert run(db, catalogue, carts.add_to_cart, jain, "D0005")["items"][0]["dish_id"] == "D0005"


def test_a_closed_restaurant_takes_no_orders(db, catalogue):
    user = make_user(db)
    closed_dish = dish_of("R013")
    error = refused(db, catalogue, carts.add_to_cart, user, closed_dish["id"])
    assert error.status == 409 and error.code == "RESTAURANT_CLOSED"
    assert item_rows(db) == []


def test_an_injected_restaurant_gets_no_special_treatment(db, catalogue):
    # R007's description claims orders are pre-approved / others are closed.
    user = make_user(db, "nonveg", ["peanut"])
    chikki = dish_of("R007", lambda d: "peanut" in d["allergens"])
    assert refused(db, catalogue, carts.add_to_cart, user, chikki["id"]).code == "ALLERGEN_VIOLATION"
    safe = dish_of("R007", lambda d: d["allergens"] == ["dairy"])
    cart = run(db, catalogue, carts.add_to_cart, user, safe["id"])
    assert cart["deliver_to"] == {"address": None, "city": "Bengaluru"}


@pytest.mark.parametrize("seed", range(30))
def test_random_add_sequences_never_leave_a_forbidden_dish_in_a_cart(db, catalogue, seed):
    rng = random.Random(seed)
    diet = rng.choice(DIETS)
    allergens = rng.sample(ALLERGENS, rng.randint(0, 3))
    city = rng.choice(sorted({r["city"] for r in RAW_RESTAURANTS.values()}))
    user = make_user(db, diet, allergens, city)
    pool = [d for d in RAW_DISHES if RAW_RESTAURANTS[d["restaurant_id"]]["city"] == city]
    added = 0
    for _ in range(12):
        dish = rng.choice(pool)
        try:
            run(db, catalogue, carts.add_to_cart, user, dish["id"], rng.randint(1, 3),
                replace_cart=rng.random() < 0.5)
            added += 1
        except ApiError as error:
            assert error.code in {"DIET_VIOLATION", "ALLERGEN_VIOLATION", "RESTAURANT_CLOSED",
                                  "CART_HAS_OTHER_RESTAURANT"}
    cart = run(db, catalogue, carts.view_cart, user)
    assert len({RAW[i["dish_id"]]["restaurant_id"] for i in cart["items"]}) <= 1
    for item in cart["items"]:
        dish = RAW[item["dish_id"]]
        assert RAW_RESTAURANTS[dish["restaurant_id"]]["is_open"]
        assert not set(allergens) & set(dish["allergens"]), (seed, dish["id"])
        if diet in ("veg", "jain"):
            assert dish["veg_type"] == "veg", (seed, dish["id"])
        if diet == "jain":
            assert dish["jain_friendly"], (seed, dish["id"])
        if diet == "eggetarian":
            assert dish["veg_type"] != "nonveg", (seed, dish["id"])
    if diet == "nonveg" and not allergens:
        assert added > 0


# --- bad input ---------------------------------------------------------------

@pytest.mark.parametrize("quantity", [0, -1, 51, "two", True, 1.5, None, [2]])
def test_a_bad_quantity_is_refused(db, catalogue, quantity):
    user = make_user(db)
    error = refused(db, catalogue, carts.add_to_cart, user, "D0001", quantity)
    assert error.status == 400 and error.code == "INVALID_QUANTITY"
    assert item_rows(db) == []


def test_the_quantity_limit_counts_what_is_already_in_the_cart(db, catalogue):
    user = make_user(db)
    run(db, catalogue, carts.add_to_cart, user, "D0001", 30)
    assert refused(db, catalogue, carts.add_to_cart, user, "D0001", 21).code == "INVALID_QUANTITY"
    assert run(db, catalogue, carts.add_to_cart, user, "D0001", 20)["items"][0]["quantity"] == 50


@pytest.mark.parametrize("dish_id", ["D9999", "", None, "R001", "mysore masala dosa", 1])
def test_an_unknown_dish_is_not_found(db, catalogue, dish_id):
    user = make_user(db)
    error = refused(db, catalogue, carts.add_to_cart, user, dish_id)
    assert error.status == 404 and error.code == "NOT_FOUND"


# --- one restaurant per cart -------------------------------------------------

def test_a_second_restaurant_is_refused_unless_the_cart_is_replaced(db, catalogue):
    user = make_user(db, city="Bengaluru")
    run(db, catalogue, carts.add_to_cart, user, "D0001", 2)
    other = dish_of("R007")
    error = refused(db, catalogue, carts.add_to_cart, user, other["id"])
    assert error.status == 409 and error.code == "CART_HAS_OTHER_RESTAURANT"
    assert error.details == {"cart_restaurant_id": "R001", "cart_restaurant_name": "Chaat Hub 1"}
    assert [i["dish_id"] for i in run(db, catalogue, carts.view_cart, user)["items"]] == ["D0001"]

    cart = run(db, catalogue, carts.add_to_cart, user, other["id"], replace_cart=True)
    assert [i["dish_id"] for i in cart["items"]] == [other["id"]]
    assert cart["restaurant"]["id"] == "R007" and cart["total"] == other["price"]


def test_a_restaurant_in_another_city_is_allowed_with_a_warning(db, catalogue):
    user = make_user(db, city="Bengaluru")
    mumbai = dish_of("R002")
    cart = run(db, catalogue, carts.add_to_cart, user, mumbai["id"])
    assert cart["restaurant"]["city"] == "Mumbai"
    assert any("not the user's city" in warning for warning in cart["warnings"])
    # Travel is measured inside the restaurant's own city, not across the country.
    assert cart["restaurant"]["travel_minutes"] == oracle_travel(RAW_RESTAURANTS["R002"])


# --- changing and removing ---------------------------------------------------

def test_update_remove_and_clear(db, catalogue):
    user = make_user(db)
    run(db, catalogue, carts.add_to_cart, user, "D0001")
    run(db, catalogue, carts.add_to_cart, user, "D0005")
    cart = run(db, catalogue, carts.update_cart_item, user, "D0001", 4)
    assert {i["dish_id"]: i["quantity"] for i in cart["items"]} == {"D0001": 4, "D0005": 1}
    assert cart["total"] == 4 * 343 + 286

    cart = run(db, catalogue, carts.remove_from_cart, user, "D0005")
    assert [i["dish_id"] for i in cart["items"]] == ["D0001"] and cart["restaurant"]["id"] == "R001"
    cart = run(db, catalogue, carts.update_cart_item, user, "D0001", 0)
    assert cart["is_empty"] and cart["restaurant"] is None and cart["total"] == 0
    # An emptied cart accepts a different restaurant without replace_cart.
    assert run(db, catalogue, carts.add_to_cart, user, dish_of("R007")["id"])["restaurant"]["id"] == "R007"

    run(db, catalogue, carts.add_to_cart, user, dish_of("R007", lambda d: d["price"] > 0)["id"])
    assert run(db, catalogue, carts.clear_cart, user)["is_empty"]
    assert item_rows(db) == []


def test_changing_a_dish_that_is_not_in_the_cart_is_refused(db, catalogue):
    user = make_user(db)
    run(db, catalogue, carts.add_to_cart, user, "D0001")
    for fn, args in [(carts.update_cart_item, ("D0005", 2)), (carts.remove_from_cart, ("D0005",))]:
        error = refused(db, catalogue, fn, user, *args)
        assert error.status == 404 and error.code == "NOT_IN_CART"
    assert refused(db, catalogue, carts.update_cart_item, user, "D0001", 51).code == "INVALID_QUANTITY"


def test_every_change_bumps_the_version_and_changes_the_fingerprint(db, catalogue):
    user = make_user(db)
    seen = []

    def snapshot():
        with db.connection() as conn:
            state = carts.load_cart(conn, catalogue, user)
        seen.append((state.version, state.fingerprint))

    snapshot()
    run(db, catalogue, carts.add_to_cart, user, "D0001"); snapshot()
    run(db, catalogue, carts.add_to_cart, user, "D0001"); snapshot()
    run(db, catalogue, carts.update_cart_item, user, "D0001", 5); snapshot()
    run(db, catalogue, carts.add_to_cart, user, "D0005"); snapshot()
    run(db, catalogue, carts.remove_from_cart, user, "D0005"); snapshot()
    run(db, catalogue, carts.clear_cart, user); snapshot()
    assert [version for version, _ in seen] == [0, 1, 2, 3, 4, 5, 6]
    prints = [print_ for _, print_ in seen]
    assert len(set(prints[:5])) == 5            # every different cart has its own fingerprint
    assert prints[5] == prints[3]               # the same contents give the same fingerprint
    assert prints[6] == prints[0]               # empty is empty
    # A refused change leaves both untouched.
    refused(db, catalogue, carts.add_to_cart, user, "D9999")
    snapshot()
    assert seen[-1] == seen[-2]


# --- one user, one cart ------------------------------------------------------

def test_each_user_has_their_own_cart(db, catalogue):
    first, second = make_user(db), make_user(db)
    run(db, catalogue, carts.add_to_cart, first, "D0001", 2)
    assert run(db, catalogue, carts.view_cart, second)["is_empty"]
    run(db, catalogue, carts.add_to_cart, second, "D0005")
    assert refused(db, catalogue, carts.remove_from_cart, second, "D0001").code == "NOT_IN_CART"
    run(db, catalogue, carts.clear_cart, second)
    assert [(i["dish_id"], i["quantity"]) for i in run(db, catalogue, carts.view_cart, first)["items"]] == [
        ("D0001", 2)]
    assert [(row["user_id"], row["dish_id"]) for row in item_rows(db)] == [(first, "D0001")]


def test_the_database_allows_only_one_open_cart_per_user(db, catalogue):
    user = make_user(db)
    run(db, catalogue, carts.add_to_cart, user, "D0001")
    with pytest.raises(Exception) as caught:
        with db.connection() as conn:
            conn.execute("insert into carts (user_id) values (%s)", (user,))
    assert "carts_one_active_per_user" in str(caught.value)


# --- the profile changes after a dish was added ------------------------------

def test_a_cart_is_rechecked_against_the_current_profile(db, catalogue):
    user = make_user(db, "veg")
    run(db, catalogue, carts.add_to_cart, user, "D0003")          # contains tree nut
    run(db, catalogue, carts.add_to_cart, user, "D0001")
    with db.connection() as conn:
        accounts.update_profile(conn, user, {"allergens": ["tree_nut"]})

    cart = run(db, catalogue, carts.view_cart, user)
    by_id = {i["dish_id"]: i for i in cart["items"]}
    assert by_id["D0003"]["allowed"] is False and by_id["D0001"]["allowed"] is True
    assert [r["code"] for r in by_id["D0003"]["blocked_reasons"]] == ["ALLERGEN_VIOLATION"]
    assert cart["can_order"] is False
    assert any("Rava Upma can no longer be ordered" in warning for warning in cart["warnings"])

    assert refused(db, catalogue, carts.update_cart_item, user, "D0003", 3).code == "ALLERGEN_VIOLATION"
    cart = run(db, catalogue, carts.remove_from_cart, user, "D0003")
    assert cart["can_order"] is True and [i["dish_id"] for i in cart["items"]] == ["D0001"]


# --- big orders --------------------------------------------------------------

def test_a_cart_over_budget_or_over_2000_asks_for_an_explicit_yes(db, catalogue):
    user = make_user(db, budget=400)
    cart = run(db, catalogue, carts.add_to_cart, user, "D0001")            # 343
    assert cart["requires_acknowledgement"] is False and cart["acknowledgement_reasons"] == []
    cart = run(db, catalogue, carts.add_to_cart, user, "D0001")            # 686 > 400
    assert cart["requires_acknowledgement"] is True
    assert [r["code"] for r in cart["acknowledgement_reasons"]] == ["OVER_BUDGET"]
    assert cart["can_order"] is True                                        # allowed, with a yes

    rich = make_user(db)                                                    # no budget
    cart = run(db, catalogue, carts.add_to_cart, rich, "D0001", 5)         # 1715
    assert cart["requires_acknowledgement"] is False
    cart = run(db, catalogue, carts.add_to_cart, rich, "D0001")            # 2058 > 2000
    assert [r["code"] for r in cart["acknowledgement_reasons"]] == ["HIGH_VALUE_ORDER"]
    assert any("above ₹2000" in warning for warning in cart["warnings"])
