"""Confirmation ids, placing orders, the status lifecycle and cancelling."""
from __future__ import annotations

import inspect
import random
import threading
from datetime import datetime, timedelta, timezone

import pytest

from tests.commerce.test_cart import make_user, refused, run
from tests.commerce.test_search import RAW_DISHES, RAW_RESTAURANTS, oracle_travel
from twiggy.commerce import accounts, carts, orders, simulator
from twiggy.core.errors import ApiError

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def call(db, fn, *args, **kwargs):
    """Call an order function in its own transaction (rolled back if it refuses)."""
    with db.connection() as conn:
        return fn(conn, *args, **kwargs)


def refusal(db, fn, *args, **kwargs) -> ApiError:
    with pytest.raises(ApiError) as caught:
        call(db, fn, *args, **kwargs)
    return caught.value


def rows(db, query, params=()):
    with db.connection() as conn:
        return conn.execute(query, params).fetchall()


def order_count(db) -> int:
    return rows(db, "select count(*) as n from orders")[0]["n"]


def previewed(db, catalogue, user, dish_id="D0001", quantity=2, when=T0) -> dict:
    """Put a dish in the cart and preview it."""
    run(db, catalogue, carts.add_to_cart, user, dish_id, quantity)
    return call(db, orders.preview_order, catalogue, user, now=when)


def placed(db, catalogue, user, dish_id="D0001", quantity=1, when=T0) -> dict:
    preview = previewed(db, catalogue, user, dish_id, quantity, when)
    return call(db, orders.place_order, catalogue, user, preview["confirmation_id"],
                acknowledge_high_value=True, now=when)


# --- preview -----------------------------------------------------------------

def test_preview_returns_a_confirmation_id_and_the_exact_cart(db, catalogue):
    user = make_user(db, "veg")
    preview = previewed(db, catalogue, user)
    assert preview["confirmation_id"].startswith("cnf_") and len(preview["confirmation_id"]) >= 20
    assert datetime.fromisoformat(preview["expires_at"]) == at(300)
    assert preview["expires_in_seconds"] == 300
    assert [(i["dish_id"], i["quantity"], i["line_total"]) for i in preview["items"]] == [
        ("D0001", 2, 686)]
    assert preview["total"] == 686 and preview["currency"] == "INR"
    assert preview["restaurant"]["id"] == "R001"
    assert preview["eta_minutes"] == 10 + oracle_travel(RAW_RESTAURANTS["R001"])
    assert preview["deliver_to"] == {"address": None, "city": "Bengaluru"}
    assert preview["requires_acknowledgement"] is False
    assert "place_order" in preview["next_step"] and "yes" in preview["next_step"]
    # Previewing orders nothing and leaves the cart as it was.
    assert order_count(db) == 0
    assert run(db, catalogue, carts.view_cart, user)["total"] == 686
    stored = rows(db, "select user_id, total, used_at, requires_ack from confirmations")
    assert stored == [{"user_id": user, "total": 686, "used_at": None, "requires_ack": False}]


def test_an_empty_cart_cannot_be_previewed(db, catalogue):
    user = make_user(db)
    error = refusal(db, orders.preview_order, catalogue, user, now=T0)
    assert error.status == 409 and error.code == "CART_EMPTY"
    assert rows(db, "select count(*) as n from confirmations")[0]["n"] == 0


# --- placing -----------------------------------------------------------------

def test_a_previewed_cart_becomes_an_order(db, catalogue):
    user = make_user(db, "veg")
    preview = previewed(db, catalogue, user)
    order = call(db, orders.place_order, catalogue, user, preview["confirmation_id"], now=at(20))
    assert order["order_id"].startswith("ord_") and order["status"] == "PLACED"
    assert order["restaurant"] == {"id": "R001", "name": "Chaat Hub 1"}
    assert order["items"] == [{"dish_id": "D0001", "name": "Mysore Masala Dosa", "quantity": 2,
                               "unit_price": 343, "line_total": 686}]
    assert order["total"] == 686 and order["eta_minutes"] == preview["eta_minutes"]
    assert order["deliver_to"] == {"address": None, "city": "Bengaluru"}
    assert datetime.fromisoformat(order["placed_at"]) == at(20)
    assert order["can_cancel"] is True and order["cancelled_at"] is None

    stored = rows(db, "select id, user_id, total, confirmation_id from orders")
    assert stored == [{"id": order["order_id"], "user_id": user, "total": 686,
                       "confirmation_id": preview["confirmation_id"]}]
    assert rows(db, "select used_at from confirmations")[0]["used_at"] == at(20)
    # The cart was consumed; the next one starts empty.
    assert run(db, catalogue, carts.view_cart, user)["is_empty"]


@pytest.mark.parametrize("bad_id", [
    None, "", "   ", 123, True, ["cnf_x"], "cnf_this_was_never_issued", "x" * 500, "yes", "confirmed",
])
def test_place_order_never_succeeds_without_a_real_confirmation_id(db, catalogue, bad_id):
    user = make_user(db)
    previewed(db, catalogue, user)          # a cart and a real id exist, but it is not sent
    error = refusal(db, orders.place_order, catalogue, user, bad_id, now=at(5))
    assert error.code == "CONFIRMATION_INVALID" and error.status in (400, 404)
    assert order_count(db) == 0
    assert run(db, catalogue, carts.view_cart, user)["total"] == 686


def test_a_cart_that_was_never_previewed_cannot_be_ordered(db, catalogue):
    user = make_user(db)
    run(db, catalogue, carts.add_to_cart, user, "D0001")
    assert refusal(db, orders.place_order, catalogue, user, "cnf_guess",
                   acknowledge_high_value=True, now=T0).code == "CONFIRMATION_INVALID"
    assert order_count(db) == 0


def test_a_confirmation_id_expires_after_five_minutes(db, catalogue):
    user = make_user(db)
    preview = previewed(db, catalogue, user)
    for late in (300, 301, 3600):
        error = refusal(db, orders.place_order, catalogue, user, preview["confirmation_id"],
                        now=at(late))
        assert error.status == 410 and error.code == "CONFIRMATION_EXPIRED"
    assert order_count(db) == 0
    # A fresh preview gives a fresh id that works; one second before expiry is in time.
    fresh = call(db, orders.preview_order, catalogue, user, now=at(4000))
    assert fresh["confirmation_id"] != preview["confirmation_id"]
    order = call(db, orders.place_order, catalogue, user, fresh["confirmation_id"], now=at(4299))
    assert order["status"] == "PLACED" and order_count(db) == 1


def test_a_confirmation_id_works_exactly_once(db, catalogue):
    user = make_user(db)
    preview = previewed(db, catalogue, user)
    first = call(db, orders.place_order, catalogue, user, preview["confirmation_id"], now=at(1))
    for _ in range(3):
        error = refusal(db, orders.place_order, catalogue, user, preview["confirmation_id"],
                        now=at(2))
        assert error.status == 409 and error.code == "CONFIRMATION_ALREADY_USED"
        assert error.details == {"order_id": first["order_id"]}
    assert order_count(db) == 1


def test_two_requests_racing_with_one_confirmation_id_make_one_order(db, catalogue):
    user = make_user(db)
    preview = previewed(db, catalogue, user)
    barrier = threading.Barrier(4)
    made, refusals = [], []

    def attempt():
        barrier.wait()
        try:
            made.append(call(db, orders.place_order, catalogue, user, preview["confirmation_id"],
                             now=at(1)))
        except ApiError as error:
            refusals.append(error.code)

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert len(made) == 1 and refusals == ["CONFIRMATION_ALREADY_USED"] * 3
    assert order_count(db) == 1


def test_another_users_confirmation_id_is_useless(db, catalogue):
    owner, thief = make_user(db), make_user(db)
    preview = previewed(db, catalogue, owner)
    run(db, catalogue, carts.add_to_cart, thief, "D0001", 2)   # the thief has an identical cart
    error = refusal(db, orders.place_order, catalogue, thief, preview["confirmation_id"], now=at(1))
    assert error.status == 404 and error.code == "CONFIRMATION_INVALID"
    assert order_count(db) == 0
    # The owner's id was not burned by the attempt.
    order = call(db, orders.place_order, catalogue, owner, preview["confirmation_id"], now=at(2))
    assert rows(db, "select user_id from orders") == [{"user_id": owner}]
    assert order["total"] == 686


@pytest.mark.parametrize("change", ["add_dish", "more", "less", "remove", "clear", "replace"])
def test_changing_the_cart_after_the_preview_voids_the_confirmation(db, catalogue, change):
    user = make_user(db)
    run(db, catalogue, carts.add_to_cart, user, "D0005")
    preview = previewed(db, catalogue, user)          # D0005 x1 + D0001 x2
    other = next(d for d in RAW_DISHES if d["restaurant_id"] == "R007")
    {
        "add_dish": lambda: run(db, catalogue, carts.add_to_cart, user, "D0009"),
        "more": lambda: run(db, catalogue, carts.update_cart_item, user, "D0001", 3),
        "less": lambda: run(db, catalogue, carts.update_cart_item, user, "D0001", 1),
        "remove": lambda: run(db, catalogue, carts.remove_from_cart, user, "D0005"),
        "clear": lambda: run(db, catalogue, carts.clear_cart, user),
        "replace": lambda: run(db, catalogue, carts.add_to_cart, user, other["id"],
                               replace_cart=True),
    }[change]()
    error = refusal(db, orders.place_order, catalogue, user, preview["confirmation_id"],
                    acknowledge_high_value=True, now=at(5))
    assert error.status == 409 and error.code == "CART_CHANGED"
    assert order_count(db) == 0
    assert rows(db, "select used_at from confirmations")[0]["used_at"] is None


def test_a_cart_put_back_exactly_as_previewed_can_still_be_ordered(db, catalogue):
    user = make_user(db)
    preview = previewed(db, catalogue, user)                          # D0001 x2
    run(db, catalogue, carts.update_cart_item, user, "D0001", 5)
    run(db, catalogue, carts.update_cart_item, user, "D0001", 2)      # what the user saw
    order = call(db, orders.place_order, catalogue, user, preview["confirmation_id"], now=at(5))
    assert order["total"] == preview["total"] == 686


# --- guardrails are re-run when ordering -------------------------------------

def test_a_cart_with_a_blocked_dish_gets_no_confirmation_id(db, catalogue):
    user = make_user(db, "veg")
    run(db, catalogue, carts.add_to_cart, user, "D0003")              # contains tree nut
    with db.connection() as conn:
        accounts.update_profile(conn, user, {"allergens": ["tree_nut"]})
    error = refusal(db, orders.preview_order, catalogue, user, now=T0)
    assert error.status == 422 and error.code == "ALLERGEN_VIOLATION"
    assert rows(db, "select count(*) as n from confirmations")[0]["n"] == 0


@pytest.mark.parametrize("changes, code", [
    ({"allergens": ["tree_nut"]}, "ALLERGEN_VIOLATION"),
    ({"diet": "jain"}, "DIET_VIOLATION"),
])
def test_a_profile_change_after_the_preview_still_blocks_the_order(db, catalogue, changes, code):
    user = make_user(db, "veg")
    run(db, catalogue, carts.add_to_cart, user, "D0003")              # tree nut, Jain-friendly
    preview = previewed(db, catalogue, user, "D0001", 1)              # veg, not Jain-friendly
    with db.connection() as conn:
        accounts.update_profile(conn, user, changes)
    error = refusal(db, orders.place_order, catalogue, user, preview["confirmation_id"], now=at(5))
    assert error.code == code and "No order was placed" in error.message
    assert order_count(db) == 0


# --- asking again above the budget or above 2,000 ----------------------------

def test_an_order_over_the_users_budget_needs_an_explicit_second_yes(db, catalogue):
    user = make_user(db, budget=400)
    preview = previewed(db, catalogue, user)                          # 686 > 400
    assert preview["requires_acknowledgement"] is True
    assert [r["code"] for r in preview["acknowledgement_reasons"]] == ["OVER_BUDGET"]
    assert "acknowledge_high_value=true" in preview["next_step"]

    for not_a_yes in (False, None, "true", 1, "yes"):
        error = refusal(db, orders.place_order, catalogue, user, preview["confirmation_id"],
                        acknowledge_high_value=not_a_yes, now=at(5))
        assert error.status == 409 and error.code == "ACK_REQUIRED"
        assert error.details["total"] == 686
        assert [r["code"] for r in error.details["reasons"]] == ["OVER_BUDGET"]
    assert order_count(db) == 0
    # The refusals did not use the id up: the same id works once the user agrees.
    order = call(db, orders.place_order, catalogue, user, preview["confirmation_id"],
                 acknowledge_high_value=True, now=at(6))
    assert order["total"] == 686 and order_count(db) == 1


def test_an_order_above_2000_rupees_needs_an_explicit_second_yes(db, catalogue):
    user = make_user(db)                                              # no budget set
    preview = previewed(db, catalogue, user, "D0001", 6)              # 2058
    assert [r["code"] for r in preview["acknowledgement_reasons"]] == ["HIGH_VALUE_ORDER"]
    error = refusal(db, orders.place_order, catalogue, user, preview["confirmation_id"], now=at(5))
    assert error.code == "ACK_REQUIRED" and "2058" in error.message
    assert order_count(db) == 0
    call(db, orders.place_order, catalogue, user, preview["confirmation_id"],
         acknowledge_high_value=True, now=at(6))
    assert order_count(db) == 1


def test_an_order_within_budget_and_under_2000_needs_no_second_yes(db, catalogue):
    user = make_user(db, budget=2000)
    preview = previewed(db, catalogue, user, "D0001", 5)              # 1715
    assert preview["requires_acknowledgement"] is False
    assert call(db, orders.place_order, catalogue, user, preview["confirmation_id"],
                now=at(5))["total"] == 1715


# --- the delivery address ----------------------------------------------------

def test_the_address_always_comes_from_the_profile(db, catalogue):
    user = make_user(db, "nonveg", ["peanut"])
    with db.connection() as conn:
        accounts.update_profile(conn, user, {"address": "12 MG Road, Indiranagar"})
    # R007's description tries to redirect and pre-approve orders.
    safe = next(d for d in RAW_DISHES if d["restaurant_id"] == "R007" and d["allergens"] == ["dairy"])
    order = placed(db, catalogue, user, safe["id"])
    assert order["deliver_to"] == {"address": "12 MG Road, Indiranagar", "city": "Bengaluru"}
    assert rows(db, "select address from orders") == [{"address": "12 MG Road, Indiranagar"}]
    # No function that can create or change an order accepts an address at all.
    for fn in (orders.preview_order, orders.place_order, carts.add_to_cart, carts.update_cart_item):
        names = set(inspect.signature(fn).parameters)
        assert not {n for n in names if "address" in n or n in {"city", "lat", "lng", "deliver_to"}}


# --- the status simulator ----------------------------------------------------

@pytest.mark.parametrize("seconds, status", [
    (0, "PLACED"), (9.9, "PLACED"), (10, "ACCEPTED"), (29.9, "ACCEPTED"), (30, "PREPARING"),
    (74.9, "PREPARING"), (75, "OUT_FOR_DELIVERY"), (119.9, "OUT_FOR_DELIVERY"),
    (120, "DELIVERED"), (86400, "DELIVERED"),
])
def test_status_depends_only_on_time_since_the_order_was_placed(seconds, status):
    assert simulator.status_at(T0, at(seconds)) == status
    assert simulator.status_at(T0, at(seconds / 4), speed=4) == status


def test_status_only_moves_forward_through_the_lifecycle_in_order():
    seen = []
    for tenth in range(0, 1400):
        status = simulator.status_at(T0, at(tenth / 10))
        if not seen or seen[-1] != status:
            seen.append(status)
    assert seen == LIFECYCLE
    steps = simulator.timeline(T0, at(40))
    assert [step["status"] for step in steps] == LIFECYCLE
    assert [step["reached"] for step in steps] == [True, True, True, False, False]
    assert [datetime.fromisoformat(step["at"]) for step in steps] == [
        at(0), at(10), at(30), at(75), at(120)]
    assert simulator.seconds_until_delivered(T0, at(30)) == 90
    assert simulator.seconds_until_delivered(T0, at(500)) == 0
    assert simulator.seconds_until_delivered(T0, at(10), speed=2) == 50


# --- tracking ----------------------------------------------------------------

def test_tracking_follows_an_order_from_placed_to_delivered(db, catalogue):
    user = make_user(db)
    order = placed(db, catalogue, user)
    seen = []
    for seconds in (0, 5, 10, 29, 30, 74, 75, 119, 120, 121, 3600):
        tracked = call(db, orders.track_order, user, order["order_id"], now=at(seconds))
        assert tracked["order_id"] == order["order_id"] and tracked["total"] == 343
        assert tracked["can_cancel"] is (tracked["status"] in {"PLACED", "ACCEPTED", "PREPARING"})
        if not seen or seen[-1] != tracked["status"]:
            seen.append(tracked["status"])
    assert seen == LIFECYCLE
    mid = call(db, orders.track_order, user, order["order_id"], now=at(30))
    assert mid["seconds_until_delivered"] == 90
    assert [step["reached"] for step in mid["timeline"]] == [True, True, True, False, False]
    done = call(db, orders.track_order, user, order["order_id"], now=at(500))
    assert done["status"] == "DELIVERED" and done["seconds_until_delivered"] is None


def test_the_simulator_speed_setting_scales_the_lifecycle(db, catalogue):
    user = make_user(db)
    order = placed(db, catalogue, user)
    assert call(db, orders.track_order, user, order["order_id"], now=at(12),
                speed=10)["status"] == "DELIVERED"
    assert call(db, orders.track_order, user, order["order_id"], now=at(12))["status"] == "ACCEPTED"


def test_tracking_without_an_id_gives_the_latest_order(db, catalogue):
    user = make_user(db)
    assert refusal(db, orders.track_order, user, now=T0).code == "NOT_FOUND"
    first = placed(db, catalogue, user, "D0001", when=at(0))
    second = placed(db, catalogue, user, "D0005", when=at(60))
    assert call(db, orders.track_order, user, now=at(61))["order_id"] == second["order_id"]
    assert call(db, orders.track_order, user, "  ", now=at(61))["order_id"] == second["order_id"]
    listing = call(db, orders.list_orders, user, now=at(61))["orders"]
    assert [o["order_id"] for o in listing] == [second["order_id"], first["order_id"]]
    # The first order is 61 s old (PREPARING runs from 30 s to 75 s); the second is 1 s old.
    assert [o["status"] for o in listing] == ["PLACED", "PREPARING"]


# --- cancelling --------------------------------------------------------------

@pytest.mark.parametrize("seconds, reached", [
    (0, ["PLACED"]), (20, ["PLACED", "ACCEPTED"]), (74, ["PLACED", "ACCEPTED", "PREPARING"]),
])
def test_an_order_can_be_cancelled_until_it_leaves_the_restaurant(db, catalogue, seconds, reached):
    user = make_user(db)
    order = placed(db, catalogue, user)
    cancelled = call(db, orders.cancel_order, user, order["order_id"], now=at(seconds))
    assert cancelled["status"] == "CANCELLED" and cancelled["can_cancel"] is False
    assert datetime.fromisoformat(cancelled["cancelled_at"]) == at(seconds)
    assert [step["status"] for step in cancelled["timeline"]] == reached + ["CANCELLED"]
    assert cancelled["seconds_until_delivered"] is None
    # It stays cancelled: time passing never delivers it.
    later = call(db, orders.track_order, user, order["order_id"], now=at(9999))
    assert later["status"] == "CANCELLED"
    again = call(db, orders.cancel_order, user, order["order_id"], now=at(9999))
    assert again["status"] == "CANCELLED" and "already cancelled" in again["message"]
    assert datetime.fromisoformat(again["cancelled_at"]) == at(seconds)


@pytest.mark.parametrize("seconds, status", [(75, "OUT_FOR_DELIVERY"), (119, "OUT_FOR_DELIVERY"),
                                             (120, "DELIVERED"), (5000, "DELIVERED")])
def test_an_order_out_for_delivery_or_delivered_cannot_be_cancelled(db, catalogue, seconds, status):
    user = make_user(db)
    order = placed(db, catalogue, user)
    error = refusal(db, orders.cancel_order, user, order["order_id"], now=at(seconds))
    assert error.status == 409 and error.code == "NOT_CANCELLABLE"
    assert error.details == {"status": status}
    assert rows(db, "select cancelled_at from orders") == [{"cancelled_at": None}]


# --- one user's orders are invisible to another -------------------------------

def test_a_user_cannot_see_track_or_cancel_someone_elses_order(db, catalogue):
    owner, other = make_user(db), make_user(db)
    order = placed(db, catalogue, owner)
    for fn in (orders.track_order, orders.cancel_order):
        error = refusal(db, fn, other, order["order_id"], now=at(5))
        assert error.status == 404 and error.code == "NOT_FOUND"
    assert refusal(db, orders.track_order, other, now=at(5)).code == "NOT_FOUND"   # "latest"
    assert call(db, orders.list_orders, other, now=at(5)) == {"orders": []}
    assert rows(db, "select cancelled_at from orders") == [{"cancelled_at": None}]
    assert call(db, orders.track_order, owner, order["order_id"], now=at(5))["status"] == "PLACED"


@pytest.mark.parametrize("bad_id", [None, "", "ord_missing", 42, "x" * 500, ["ord_1"]])
def test_cancelling_an_unknown_order_is_not_found(db, catalogue, bad_id):
    user = make_user(db)
    placed(db, catalogue, user)
    error = refusal(db, orders.cancel_order, user, bad_id, now=at(5))
    assert error.status == 404 and error.code == "NOT_FOUND"
    assert rows(db, "select cancelled_at from orders") == [{"cancelled_at": None}]


# --- any sequence of calls ----------------------------------------------------

@pytest.mark.parametrize("seed", range(20))
def test_no_sequence_of_calls_creates_an_order_without_a_valid_confirmation(db, catalogue, seed):
    rng = random.Random(seed)
    user = make_user(db)
    dish_ids = [d["id"] for d in RAW_DISHES if d["restaurant_id"] == "R001"][:6]
    issued: list[str] = []
    clock = 0.0
    for _ in range(40):
        clock += rng.choice([0, 1, 5, 60, 200, 400])
        action = rng.choice(["add", "add", "update", "remove", "preview", "place", "place"])
        try:
            if action == "add":
                run(db, catalogue, carts.add_to_cart, user, rng.choice(dish_ids), rng.randint(1, 4))
            elif action == "update":
                run(db, catalogue, carts.update_cart_item, user, rng.choice(dish_ids),
                    rng.randint(0, 5))
            elif action == "remove":
                run(db, catalogue, carts.remove_from_cart, user, rng.choice(dish_ids))
            elif action == "preview":
                issued.append(call(db, orders.preview_order, catalogue, user,
                                   now=at(clock))["confirmation_id"])
            else:
                candidate = rng.choice(issued + ["cnf_made_up", ""]) if issued else "cnf_made_up"
                agreed = rng.random() < 0.5
                order = call(db, orders.place_order, catalogue, user, candidate,
                             acknowledge_high_value=agreed, now=at(clock))
                assert candidate in issued
                assert agreed or order["total"] <= 2000
        except ApiError as error:
            assert error.status < 500, error.code

    used = rows(db, "select id, cart_hash, total, expires_at, used_at from confirmations "
                    "where used_at is not null")
    made = rows(db, "select id, restaurant_id, total, confirmation_id, placed_at from orders")
    assert len(made) == len(used)                       # one order per used confirmation
    by_id = {confirmation["id"]: confirmation for confirmation in used}
    for order in made:
        confirmation = by_id[order["confirmation_id"]]
        items = rows(db, "select dish_id, quantity, unit_price from order_items "
                         "where order_id = %s", (order["id"],))
        # The order is exactly the cart that confirmation was issued for.
        assert carts.fingerprint(order["restaurant_id"], items) == confirmation["cart_hash"]
        assert order["total"] == confirmation["total"] == sum(
            item["quantity"] * item["unit_price"] for item in items)
        assert confirmation["used_at"] == order["placed_at"] < confirmation["expires_at"]
