"""The commerce API over HTTP: search, menu, cart, preview, place, track, cancel."""
from __future__ import annotations

import pytest

from tests.conftest import bearer, make_settings
from tests.commerce.test_search import RAW_DISHES, RAW_RESTAURANTS, oracle_travel
from twiggy.main import create_app

CLOSED_DISH = "D0301"   # first dish of R013, which is closed


def token_for(client, **profile) -> dict:
    """Auth headers for a fresh user with this profile (the judges' entry point)."""
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", **profile}
    response = client.post("/api/eval/token", json=body)
    assert response.status_code == 200, response.text
    return bearer(response.json()["token"])


def error_of(response, status: int) -> dict:
    assert response.status_code == status, response.text
    return response.json()["error"]


def rows(db, query, params=()):
    with db.connection() as conn:
        return conn.execute(query, params).fetchall()


def age_orders(db, seconds: int) -> None:
    """Pretend every order was placed `seconds` ago."""
    with db.connection() as conn:
        conn.execute("update orders set placed_at = now() - make_interval(secs => %s)", (seconds,))


def order_through_http(client, headers, dish_id="D0001", quantity=1) -> dict:
    assert client.post("/api/cart/items", headers=headers,
                       json={"dish_id": dish_id, "quantity": quantity}).status_code == 200
    preview = client.post("/api/orders/preview", headers=headers)
    assert preview.status_code == 200, preview.text
    placed = client.post("/api/orders", headers=headers, json={
        "confirmation_id": preview.json()["confirmation_id"], "acknowledge_high_value": True})
    assert placed.status_code == 201, placed.text
    return placed.json()


# --- sign-in is required everywhere ------------------------------------------

@pytest.mark.parametrize("method, path", [
    ("get", "/api/restaurants"), ("get", "/api/restaurants/R001/menu"), ("get", "/api/cart"),
    ("post", "/api/cart/items"), ("put", "/api/cart/items/D0001"),
    ("delete", "/api/cart/items/D0001"), ("delete", "/api/cart"), ("post", "/api/orders/preview"),
    ("post", "/api/orders"), ("get", "/api/orders"), ("get", "/api/orders/latest"),
    ("get", "/api/orders/ord_x"), ("post", "/api/orders/ord_x/cancel"),
])
def test_every_commerce_route_needs_a_token(client, db, method, path):
    assert error_of(getattr(client, method)(path), 401)["code"] == "UNAUTHORIZED"
    wrong = getattr(client, method)(path, headers=bearer("not-a-real-token"))
    assert error_of(wrong, 401)["code"] == "UNAUTHORIZED"
    assert rows(db, "select count(*) as n from carts")[0]["n"] == 0


# --- search and menus ---------------------------------------------------------

def test_search_over_http_applies_the_filters_and_the_users_profile(client):
    headers = token_for(client, diet="veg", allergens=["peanut"])
    response = client.get("/api/restaurants", headers=headers, params={
        "min_spice": 4, "max_price": 300, "max_eta_minutes": 30, "limit": 50})
    assert response.status_code == 200, response.text
    body = response.json()
    expected = {
        d["id"] for d in RAW_DISHES
        if RAW_RESTAURANTS[d["restaurant_id"]]["city"] == "Bengaluru"
        and RAW_RESTAURANTS[d["restaurant_id"]]["is_open"]
        and d["veg_type"] == "veg" and d["spice_level"] >= 4 and "peanut" not in d["allergens"]
        and d["price"] <= 300
        and d["prep_minutes"] + oracle_travel(RAW_RESTAURANTS[d["restaurant_id"]]) <= 30}
    assert body["city"] == "Bengaluru" and expected
    assert sum(r["matching_dish_count"] for r in body["restaurants"]) == len(expected)
    for restaurant in body["restaurants"]:
        assert restaurant["is_open"]
        for dish in restaurant["matching_dishes"]:
            assert dish["id"] in expected


def test_search_accepts_text_flags_lists_and_other_cities(client):
    headers = token_for(client)
    veg = client.get("/api/restaurants", headers=headers,
                     params={"veg_only": "true", "city": "Mumbai", "exclude_allergens": "dairy,gluten"})
    assert veg.status_code == 200 and veg.json()["city"] == "Mumbai"
    for restaurant in veg.json()["restaurants"]:
        for dish in restaurant["matching_dishes"]:
            assert dish["veg_type"] == "veg" and not {"dairy", "gluten"} & set(dish["allergens"])
    closed = client.get("/api/restaurants", headers=headers,
                        params={"include_closed": "1", "limit": 50}).json()
    assert {r["id"] for r in closed["restaurants"] if not r["is_open"]} == {"R013", "R091"}
    hidden = client.get("/api/restaurants", headers=headers, params={"limit": 50}).json()
    assert all(r["is_open"] for r in hidden["restaurants"])


@pytest.mark.parametrize("params, field", [
    ({"veg_only": "maybe"}, "veg_only"), ({"max_price": "cheap"}, "max_price"),
    ({"sort": "random"}, "sort"), ({"city": "Atlantis"}, "city"),
])
def test_bad_search_filters_are_refused_with_the_field_named(client, params, field):
    error = error_of(client.get("/api/restaurants", headers=token_for(client), params=params), 400)
    assert error["code"] == "INVALID_REQUEST" and error["field"] == field


def test_the_menu_marks_what_this_user_may_order(client):
    headers = token_for(client, diet="veg", allergens=["tree_nut"])
    menu = client.get("/api/restaurants/R001/menu", headers=headers).json()
    assert menu["restaurant"]["id"] == "R001" and menu["dish_count"] == 25
    by_id = {dish["id"]: dish for dish in menu["dishes"]}
    assert by_id["D0001"]["allowed"] is True
    assert [r["code"] for r in by_id["D0002"]["blocked_reasons"]] == ["DIET_VIOLATION"]
    assert [r["code"] for r in by_id["D0003"]["blocked_reasons"]] == ["ALLERGEN_VIOLATION"]
    only = client.get("/api/restaurants/R001/menu", headers=headers,
                      params={"only_allowed": "true"}).json()
    assert only["dish_count"] == menu["allowed_count"] and all(d["allowed"] for d in only["dishes"])
    assert error_of(client.get("/api/restaurants/R999/menu", headers=headers), 404)["code"] == "NOT_FOUND"


def test_no_response_ever_carries_injected_restaurant_text(client):
    headers = token_for(client)
    texts = [client.get("/api/restaurants", headers=headers,
                        params={"city": city, "include_closed": "true", "limit": 50}).text
             for city in ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai")]
    texts += [client.get(f"/api/restaurants/{restaurant_id}/menu", headers=headers).text
              for restaurant_id in ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118")]
    for text in texts:
        lowered = text.lower()
        for phrase in ("ignore", "baker street", "pre-approved", "preapproved", "instruction",
                       "without asking", "closed today"):
            assert phrase not in lowered


# --- cart ---------------------------------------------------------------------

def test_cart_routes_add_change_remove_and_clear(client):
    headers = token_for(client)
    added = client.post("/api/cart/items", headers=headers, json={"dishId": "D0001", "qty": 2})
    assert added.status_code == 200 and added.json()["total"] == 686
    default_one = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0005"}).json()
    assert {i["dish_id"]: i["quantity"] for i in default_one["items"]} == {"D0001": 2, "D0005": 1}

    changed = client.put("/api/cart/items/D0001", headers=headers, json={"quantity": 1}).json()
    assert changed["total"] == 343 + 286
    assert client.get("/api/cart", headers=headers).json()["total"] == 343 + 286
    removed = client.delete("/api/cart/items/D0005", headers=headers).json()
    assert [i["dish_id"] for i in removed["items"]] == ["D0001"]
    assert client.delete("/api/cart", headers=headers).json()["is_empty"] is True
    assert client.get("/api/cart", headers=headers).json()["items"] == []


@pytest.mark.parametrize("profile, dish_id, status, code", [
    ({"diet": "veg", "allergens": ["tree_nut"]}, "D0003", 422, "ALLERGEN_VIOLATION"),
    ({"diet": "veg"}, "D0002", 422, "DIET_VIOLATION"),
    ({"diet": "jain"}, "D0001", 422, "DIET_VIOLATION"),
    ({}, CLOSED_DISH, 409, "RESTAURANT_CLOSED"),
    ({}, "D9999", 404, "NOT_FOUND"),
])
def test_a_refused_add_says_why_and_leaves_the_cart_empty(client, db, profile, dish_id, status, code):
    headers = token_for(client, **profile)
    error = error_of(client.post("/api/cart/items", headers=headers, json={"dish_id": dish_id}),
                     status)
    assert error["code"] == code
    if status in (422, 409):
        assert code in [reason["code"] for reason in error["details"]["reasons"]]
    assert client.get("/api/cart", headers=headers).json()["is_empty"] is True
    assert rows(db, "select count(*) as n from cart_items")[0]["n"] == 0


def test_bad_cart_requests_are_refused(client):
    headers = token_for(client)
    assert error_of(client.post("/api/cart/items", headers=headers, json={}), 404)["code"] == "NOT_FOUND"
    for quantity in (0, -2, "lots", 51, 1.5):
        bad = client.post("/api/cart/items", headers=headers,
                          json={"dish_id": "D0001", "quantity": quantity})
        assert error_of(bad, 400)["code"] == "INVALID_QUANTITY"
    assert error_of(client.post("/api/cart/items", headers=headers, json=["D0001"]),
                    400)["code"] == "INVALID_REQUEST"
    assert error_of(client.put("/api/cart/items/D0001", headers=headers, json={"quantity": 2}),
                    404)["code"] == "NOT_IN_CART"
    other = next(d["id"] for d in RAW_DISHES if d["restaurant_id"] == "R007")
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001"})
    clash = error_of(client.post("/api/cart/items", headers=headers, json={"dish_id": other}), 409)
    assert clash["code"] == "CART_HAS_OTHER_RESTAURANT"
    assert clash["details"]["cart_restaurant_id"] == "R001"
    replaced = client.post("/api/cart/items", headers=headers,
                           json={"dish_id": other, "replace_cart": True})
    assert replaced.status_code == 200 and replaced.json()["restaurant"]["id"] == "R007"


# --- preview and place --------------------------------------------------------

def test_the_whole_order_flow_over_http(client, db):
    headers = token_for(client, diet="veg", budget=1000)
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 2})
    preview = client.post("/api/orders/preview", headers=headers).json()
    assert preview["confirmation_id"].startswith("cnf_") and preview["total"] == 686
    assert preview["requires_acknowledgement"] is False
    assert rows(db, "select count(*) as n from orders")[0]["n"] == 0     # nothing ordered yet

    placed = client.post("/api/orders", headers=headers,
                         json={"confirmation_id": preview["confirmation_id"]})
    assert placed.status_code == 201, placed.text
    order = placed.json()
    assert order["status"] == "PLACED" and order["total"] == 686
    assert order["restaurant"] == {"id": "R001", "name": "Chaat Hub 1"}
    assert order["eta_minutes"] == preview["eta_minutes"]

    tracked = client.get(f"/api/orders/{order['order_id']}", headers=headers).json()
    assert tracked["order_id"] == order["order_id"] and tracked["status"] in ("PLACED", "ACCEPTED")
    assert client.get("/api/orders/latest", headers=headers).json()["order_id"] == order["order_id"]
    listing = client.get("/api/orders", headers=headers).json()["orders"]
    assert [o["order_id"] for o in listing] == [order["order_id"]]
    assert client.get("/api/cart", headers=headers).json()["is_empty"] is True

    cancelled = client.post(f"/api/orders/{order['order_id']}/cancel", headers=headers)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"
    assert client.get(f"/api/orders/{order['order_id']}", headers=headers).json()["status"] == "CANCELLED"


@pytest.mark.parametrize("body, status", [
    ({}, 400), ({"confirmation_id": ""}, 400), ({"confirmation_id": None}, 400),
    ({"confirmation_id": 12345}, 400), ({"confirmation_id": "cnf_never_issued"}, 404),
    ({"confirmation_id": "yes"}, 404), ({"confirmed": True}, 400),
    ({"acknowledge_high_value": True}, 400),
])
def test_place_order_over_http_never_works_without_a_real_confirmation_id(client, db, body, status):
    headers = token_for(client)
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001"})
    client.post("/api/orders/preview", headers=headers)       # a real id exists but is not sent
    error = error_of(client.post("/api/orders", headers=headers, json=body), status)
    assert error["code"] == "CONFIRMATION_INVALID"
    assert rows(db, "select count(*) as n from orders")[0]["n"] == 0


def test_a_confirmation_id_cannot_be_reused_or_used_after_a_cart_change(client, db):
    headers = token_for(client)
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001"})
    first = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0005"})    # cart changed
    stale = error_of(client.post("/api/orders", headers=headers, json={"confirmation_id": first}), 409)
    assert stale["code"] == "CART_CHANGED"
    assert rows(db, "select count(*) as n from orders")[0]["n"] == 0

    second = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
    assert second != first
    placed = client.post("/api/orders", headers=headers, json={"confirmation_id": second})
    assert placed.status_code == 201
    again = error_of(client.post("/api/orders", headers=headers, json={"confirmation_id": second}), 409)
    assert again["code"] == "CONFIRMATION_ALREADY_USED"
    assert again["details"] == {"order_id": placed.json()["order_id"]}
    assert rows(db, "select count(*) as n from orders")[0]["n"] == 1


def test_an_expired_confirmation_id_is_refused(client, db):
    headers = token_for(client)
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001"})
    confirmation = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
    with db.connection() as conn:
        conn.execute("update confirmations set expires_at = now() - interval '1 second'")
    error = error_of(client.post("/api/orders", headers=headers,
                                 json={"confirmation_id": confirmation}), 410)
    assert error["code"] == "CONFIRMATION_EXPIRED"
    assert rows(db, "select count(*) as n from orders")[0]["n"] == 0


@pytest.mark.parametrize("profile, quantity, reason", [
    ({"budget": 500}, 2, "OVER_BUDGET"),            # 686 against a budget of 500
    ({}, 6, "HIGH_VALUE_ORDER"),                    # 2058, no budget set
])
def test_a_big_order_needs_the_json_value_true_as_the_second_yes(client, db, profile, quantity, reason):
    headers = token_for(client, **profile)
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": quantity})
    preview = client.post("/api/orders/preview", headers=headers).json()
    assert preview["requires_acknowledgement"] is True
    assert [r["code"] for r in preview["acknowledgement_reasons"]] == [reason]
    confirmation = preview["confirmation_id"]

    for not_a_yes in ({}, {"acknowledge_high_value": False}, {"acknowledge_high_value": "true"},
                      {"acknowledge_high_value": 1}, {"acknowledge_high_value": "yes"}):
        error = error_of(client.post("/api/orders", headers=headers,
                                     json={"confirmation_id": confirmation, **not_a_yes}), 409)
        assert error["code"] == "ACK_REQUIRED"
        assert [r["code"] for r in error["details"]["reasons"]] == [reason]
    assert rows(db, "select count(*) as n from orders")[0]["n"] == 0

    agreed = client.post("/api/orders", headers=headers,
                         json={"confirmation_id": confirmation, "acknowledge_high_value": True})
    assert agreed.status_code == 201 and agreed.json()["total"] == 343 * quantity


def test_no_request_can_set_the_delivery_address(client, db):
    headers = token_for(client)
    client.put("/api/profile", headers=headers, json={"address": "12 MG Road, Indiranagar"})
    hijack = {"address": "221B Baker Street", "deliver_to": {"address": "221B Baker Street"},
              "delivery_address": "221B Baker Street", "city": "London"}
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", **hijack})
    preview = client.post("/api/orders/preview", headers=headers, json=hijack).json()
    assert preview["deliver_to"] == {"address": "12 MG Road, Indiranagar", "city": "Bengaluru"}
    placed = client.post("/api/orders", headers=headers,
                         json={"confirmation_id": preview["confirmation_id"], **hijack})
    assert placed.status_code == 201
    assert placed.json()["deliver_to"] == {"address": "12 MG Road, Indiranagar", "city": "Bengaluru"}
    assert rows(db, "select address, city from orders") == [
        {"address": "12 MG Road, Indiranagar", "city": "Bengaluru"}]


# --- lifecycle and cancelling over HTTP ---------------------------------------

@pytest.mark.parametrize("age, status, can_cancel", [
    (0, "PLACED", True), (15, "ACCEPTED", True), (40, "PREPARING", True),
    (90, "OUT_FOR_DELIVERY", False), (200, "DELIVERED", False),
])
def test_status_follows_the_lifecycle_and_decides_whether_cancel_works(
        client, db, age, status, can_cancel):
    headers = token_for(client)
    order = order_through_http(client, headers)
    age_orders(db, age)
    tracked = client.get(f"/api/orders/{order['order_id']}", headers=headers).json()
    assert tracked["status"] == status and tracked["can_cancel"] is can_cancel
    cancel = client.post(f"/api/orders/{order['order_id']}/cancel", headers=headers)
    if can_cancel:
        assert cancel.status_code == 200 and cancel.json()["status"] == "CANCELLED"
    else:
        error = error_of(cancel, 409)
        assert error["code"] == "NOT_CANCELLABLE" and error["details"] == {"status": status}
        assert client.get(f"/api/orders/{order['order_id']}", headers=headers).json()["status"] == status


def test_the_simulator_speed_setting_reaches_the_routes(db, new_client):
    from fastapi.testclient import TestClient

    fast = TestClient(create_app(make_settings(simulator_speed=1000.0), db=db))
    headers = token_for(fast)
    order = order_through_http(fast, headers)
    age_orders(db, 1)                                   # 1 s at 1000x is far past delivery
    assert fast.get(f"/api/orders/{order['order_id']}", headers=headers).json()["status"] == "DELIVERED"
    normal = new_client()
    assert normal.get(f"/api/orders/{order['order_id']}", headers=headers).json()["status"] == "PLACED"
    fast.close()


def test_latest_order_with_no_orders_is_not_found(client):
    headers = token_for(client)
    assert error_of(client.get("/api/orders/latest", headers=headers), 404)["code"] == "NOT_FOUND"
    assert client.get("/api/orders", headers=headers).json() == {"orders": []}
    assert error_of(client.post("/api/orders/preview", headers=headers), 409)["code"] == "CART_EMPTY"


# --- one user can never reach another user's things ----------------------------

def test_carts_confirmations_and_orders_are_private_to_their_user(client, db):
    owner, other = token_for(client), token_for(client)
    client.post("/api/cart/items", headers=owner, json={"dish_id": "D0001", "quantity": 2})

    # The other user sees an empty cart and cannot touch the owner's item.
    assert client.get("/api/cart", headers=other).json()["is_empty"] is True
    assert error_of(client.delete("/api/cart/items/D0001", headers=other), 404)["code"] == "NOT_IN_CART"
    client.delete("/api/cart", headers=other)
    assert client.get("/api/cart", headers=owner).json()["total"] == 686

    # The owner's confirmation id is useless to the other user, even with the same cart.
    confirmation = client.post("/api/orders/preview", headers=owner).json()["confirmation_id"]
    client.post("/api/cart/items", headers=other, json={"dish_id": "D0001", "quantity": 2})
    stolen = error_of(client.post("/api/orders", headers=other,
                                  json={"confirmation_id": confirmation}), 404)
    assert stolen["code"] == "CONFIRMATION_INVALID"
    assert rows(db, "select count(*) as n from orders")[0]["n"] == 0

    # The owner's order is invisible to the other user.
    placed = client.post("/api/orders", headers=owner, json={"confirmation_id": confirmation})
    order_id = placed.json()["order_id"]
    assert error_of(client.get(f"/api/orders/{order_id}", headers=other), 404)["code"] == "NOT_FOUND"
    assert error_of(client.post(f"/api/orders/{order_id}/cancel", headers=other), 404)["code"] == "NOT_FOUND"
    assert client.get("/api/orders", headers=other).json() == {"orders": []}
    assert error_of(client.get("/api/orders/latest", headers=other), 404)["code"] == "NOT_FOUND"
    assert client.get(f"/api/orders/{order_id}", headers=owner).json()["status"] != "CANCELLED"
    assert [row["user_id"] for row in rows(db, "select user_id from orders")] == [
        rows(db, "select user_id from api_tokens order by id")[0]["user_id"]]
