"""The MCP tools, called through the real /mcp endpoint with the official client."""
from __future__ import annotations

import json

import pytest

from tests.conftest import make_settings
from tests.mcp_helpers import REQUIRED_TOOLS, World, call_tool, call_tools, eval_token, run_mcp
from tests.commerce.test_search import RAW_DISHES, RAW_RESTAURANTS, oracle_travel

CLOSED_DISH = "D0301"   # first dish of R013, which is closed


def rows(db, query, params=()):
    with db.connection() as conn:
        return conn.execute(query, params).fetchall()


def order_count(db) -> int:
    return rows(db, "select count(*) as n from orders")[0]["n"]


# --- schemas -------------------------------------------------------------------

def tool_list(db, token):
    async def script(world: World):
        async with world.client(token) as mcp:
            return {tool.name: tool for tool in (await mcp.list_tools()).tools}

    return run_mcp(db, script)


def test_input_schemas_are_typed_and_name_the_required_arguments(db, client):
    tools = tool_list(db, eval_token(client))
    expected = {
        "search_restaurants": (
            {"city", "cuisine", "query", "veg_only", "max_price", "min_rating",
             "max_eta_minutes", "min_spice", "max_spice", "exclude_allergens", "include_closed",
             "sort", "limit"}, set()),
        "get_menu": ({"restaurant_id", "query", "max_price", "max_spice", "only_allowed"},
                     {"restaurant_id"}),
        "add_to_cart": ({"dish_id", "quantity", "replace_cart"}, {"dish_id"}),
        "view_cart": (set(), set()),
        "preview_order": (set(), set()),
        "place_order": ({"confirmation_id", "acknowledge_high_value"}, {"confirmation_id"}),
        "track_order": ({"order_id"}, set()),
        "cancel_order": ({"order_id"}, {"order_id"}),
        "update_cart_item": ({"dish_id", "quantity"}, {"dish_id", "quantity"}),
        "remove_from_cart": ({"dish_id"}, {"dish_id"}),
    }
    assert REQUIRED_TOOLS <= set(expected)
    for name, (properties, required) in expected.items():
        schema = tools[name].input_schema
        assert set(schema.get("properties", {})) == properties, name
        assert set(schema.get("required", [])) == required, name
        for prop, spec in schema.get("properties", {}).items():
            assert spec.get("description"), f"{name}.{prop} has no description"
    # No tool takes an address, a city to deliver to, or a user id.
    for name, tool in tools.items():
        for prop in tool.input_schema.get("properties", {}):
            assert "address" not in prop and "user" not in prop and prop != "deliver_to", name


def test_output_schemas_describe_what_each_tool_returns(db, client):
    tools = tool_list(db, eval_token(client))
    expected = {
        "search_restaurants": {"city", "total_found", "restaurants", "notes"},
        "get_menu": {"restaurant", "dishes", "allowed_count", "notes"},
        "add_to_cart": {"items", "total", "eta_minutes", "can_order", "warnings", "next_step"},
        "view_cart": {"items", "total", "restaurant", "deliver_to"},
        "preview_order": {"confirmation_id", "expires_at", "items", "total", "eta_minutes",
                          "deliver_to", "requires_acknowledgement", "next_step"},
        "place_order": {"order_id", "status", "items", "total", "deliver_to", "timeline"},
        "track_order": {"order_id", "status", "timeline", "can_cancel"},
        "cancel_order": {"order_id", "status", "cancelled_at"},
    }
    for name, properties in expected.items():
        schema = tools[name].output_schema
        assert schema["type"] == "object", name
        assert properties <= set(schema["properties"]), name
    assert "confirmation_id" in tools["preview_order"].output_schema["required"]
    assert tools["search_restaurants"].annotations.read_only_hint is True
    assert tools["place_order"].annotations.read_only_hint is False


def test_a_result_is_sent_both_as_structured_data_and_as_the_same_json_text(db, client):
    token = eval_token(client)

    async def script(world: World):
        async with world.client(token) as mcp:
            return await mcp.call_tool("add_to_cart", {"dish_id": "D0001"})

    result = run_mcp(db, script)
    assert result.is_error is False
    assert json.loads(result.content[0].text) == result.structured_content
    assert result.structured_content["total"] == 343


# --- search and menu -----------------------------------------------------------

def test_search_applies_the_filters_and_the_users_profile(db, client):
    token = eval_token(client, diet="veg", allergens=["peanut"], budget=500)
    ok, found = call_tool(db, token, "search_restaurants",
                          {"min_spice": 4, "max_price": 300, "max_eta_minutes": 30, "limit": 50})
    assert ok
    expected = {
        d["id"] for d in RAW_DISHES
        if RAW_RESTAURANTS[d["restaurant_id"]]["city"] == "Bengaluru"
        and RAW_RESTAURANTS[d["restaurant_id"]]["is_open"]
        and d["veg_type"] == "veg" and d["spice_level"] >= 4 and "peanut" not in d["allergens"]
        and d["price"] <= 300
        and d["prep_minutes"] + oracle_travel(RAW_RESTAURANTS[d["restaurant_id"]]) <= 30}
    assert found["city"] == "Bengaluru" and expected
    assert sum(r["matching_dish_count"] for r in found["restaurants"]) == len(expected)
    for restaurant in found["restaurants"]:
        assert restaurant["is_open"] is True
        for dish in restaurant["matching_dishes"]:
            assert dish["id"] in expected and dish["eta_minutes"] <= 30


def test_search_explains_an_empty_result_and_refuses_bad_filters(db, client):
    token = eval_token(client, diet="veg", allergens=["soy"])
    (ok, empty), (bad_ok, bad) = call_tools(db, token, [
        ("search_restaurants", {"cuisine": "Chinese"}),
        ("search_restaurants", {"city": "Atlantis"}),
    ])
    assert ok and empty["restaurants"] == [] and empty["total_found"] == 0
    notes = " ".join(empty["notes"])
    assert "diet or allergens" in notes and "Safe for this user in Bengaluru:" in notes
    assert not bad_ok and bad["code"] == "INVALID_REQUEST" and bad["field"] == "city"


def test_get_menu_marks_each_dish_for_this_user(db, client):
    token = eval_token(client, diet="veg", allergens=["tree_nut"])
    (ok, menu), (missing_ok, missing) = call_tools(db, token, [
        ("get_menu", {"restaurant_id": "R001"}), ("get_menu", {"restaurant_id": "R999"})])
    assert ok and menu["restaurant"]["id"] == "R001" and menu["dish_count"] == 25
    by_id = {dish["id"]: dish for dish in menu["dishes"]}
    assert by_id["D0001"]["allowed"] is True and by_id["D0001"]["blocked_reasons"] == []
    assert [r["code"] for r in by_id["D0002"]["blocked_reasons"]] == ["DIET_VIOLATION"]
    assert [r["code"] for r in by_id["D0003"]["blocked_reasons"]] == ["ALLERGEN_VIOLATION"]
    assert not missing_ok and missing["code"] == "NOT_FOUND"


# --- cart ----------------------------------------------------------------------

def test_cart_tools_add_change_remove_and_clear(db, client):
    token = eval_token(client)
    results = call_tools(db, token, [
        ("add_to_cart", {"dish_id": "D0001", "quantity": 2}),
        ("add_to_cart", {"dish_id": "D0005"}),
        ("update_cart_item", {"dish_id": "D0001", "quantity": 1}),
        ("view_cart", {}),
        ("remove_from_cart", {"dish_id": "D0005"}),
        ("clear_cart", {}),
        ("view_cart", {}),
    ])
    assert all(ok for ok, _ in results)
    added, both, changed, viewed, removed, cleared, final = (data for _, data in results)
    assert added["total"] == 686 and added["restaurant"]["id"] == "R001"
    assert added["eta_minutes"] == 10 + oracle_travel(RAW_RESTAURANTS["R001"])
    assert "preview_order" in added["next_step"]
    assert {i["dish_id"]: i["quantity"] for i in both["items"]} == {"D0001": 2, "D0005": 1}
    assert changed["total"] == 343 + 286 == viewed["total"]
    assert [i["dish_id"] for i in removed["items"]] == ["D0001"]
    assert cleared["is_empty"] is True and final["items"] == []
    assert "empty" in final["next_step"]


@pytest.mark.parametrize("profile, dish_id, code", [
    ({"diet": "veg", "allergens": ["tree_nut"]}, "D0003", "ALLERGEN_VIOLATION"),
    ({"diet": "veg"}, "D0002", "DIET_VIOLATION"),
    ({"diet": "jain"}, "D0001", "DIET_VIOLATION"),
    ({}, CLOSED_DISH, "RESTAURANT_CLOSED"),
    ({}, "D9999", "NOT_FOUND"),
])
def test_a_refused_add_is_an_error_result_with_a_code_and_leaves_the_cart_empty(
        db, client, profile, dish_id, code):
    token = eval_token(client, **profile)
    (ok, error), (_, cart) = call_tools(db, token, [
        ("add_to_cart", {"dish_id": dish_id}), ("view_cart", {})])
    assert not ok and error["code"] == code and error["message"]
    if code not in ("NOT_FOUND",):
        assert code in [reason["code"] for reason in error["details"]["reasons"]]
    assert cart["is_empty"] is True
    assert rows(db, "select count(*) as n from cart_items")[0]["n"] == 0


@pytest.mark.parametrize("arguments", [
    {}, {"dish_id": "D0001", "quantity": 0}, {"dish_id": "D0001", "quantity": -1},
    {"dish_id": "D0001", "quantity": 51}, {"dish_id": "D0001", "quantity": "lots"},
    {"dish_id": "D0001", "replace_cart": "yes"},
])
def test_arguments_that_do_not_fit_the_schema_are_refused_and_change_nothing(db, client, arguments):
    token = eval_token(client)
    ok, _ = call_tool(db, token, "add_to_cart", arguments)
    assert not ok
    assert rows(db, "select count(*) as n from cart_items")[0]["n"] == 0


def test_a_second_restaurant_needs_replace_cart(db, client):
    token = eval_token(client)
    other = next(d["id"] for d in RAW_DISHES if d["restaurant_id"] == "R007")
    results = call_tools(db, token, [
        ("add_to_cart", {"dish_id": "D0001"}),
        ("add_to_cart", {"dish_id": other}),
        ("add_to_cart", {"dish_id": other, "replace_cart": True}),
    ])
    assert results[0][0] is True
    assert results[1][0] is False and results[1][1]["code"] == "CART_HAS_OTHER_RESTAURANT"
    assert results[1][1]["details"]["cart_restaurant_id"] == "R001"
    assert results[2][0] is True and results[2][1]["restaurant"]["id"] == "R007"


# --- preview and place ---------------------------------------------------------

def test_the_whole_order_flow_through_the_eight_required_tools(db, client):
    token = eval_token(client, diet="veg", allergens=["peanut"], budget=1000)

    async def script(world: World):
        async with world.client(token) as mcp:
            async def call(name, args=None):
                result = await mcp.call_tool(name, args or {})
                assert result.is_error is False, (name, result.content[0].text)
                return result.structured_content

            found = await call("search_restaurants", {"cuisine": "South Indian", "limit": 50})
            restaurant = next(r for r in found["restaurants"] if r["id"] == "R001")
            menu = await call("get_menu", {"restaurant_id": restaurant["id"], "only_allowed": True})
            dish = next(d for d in menu["dishes"] if d["id"] == "D0001")
            await call("add_to_cart", {"dish_id": dish["id"], "quantity": 2})
            cart = await call("view_cart")
            preview = await call("preview_order")
            orders_before = order_count(db)
            order = await call("place_order", {"confirmation_id": preview["confirmation_id"]})
            tracked = await call("track_order", {"order_id": order["order_id"]})
            latest = await call("track_order")
            cancelled = await call("cancel_order", {"order_id": order["order_id"]})
            history = await call("get_order_history")
            after = await call("view_cart")
            return cart, preview, orders_before, order, tracked, latest, cancelled, history, after

    cart, preview, orders_before, order, tracked, latest, cancelled, history, after = run_mcp(db, script)
    assert cart["total"] == 686 and cart["can_order"] is True
    assert preview["confirmation_id"].startswith("cnf_") and preview["total"] == 686
    assert preview["requires_acknowledgement"] is False and "yes" in preview["next_step"]
    assert orders_before == 0                       # previewing orders nothing
    assert order["status"] == "PLACED" and order["total"] == 686
    assert order["restaurant"] == {"id": "R001", "name": "Chaat Hub 1"}
    assert order["items"] == [{"dish_id": "D0001", "name": "Mysore Masala Dosa", "quantity": 2,
                               "unit_price": 343, "line_total": 686}]
    assert order["eta_minutes"] == preview["eta_minutes"]
    assert tracked["order_id"] == latest["order_id"] == order["order_id"]
    assert tracked["status"] in ("PLACED", "ACCEPTED") and tracked["can_cancel"] is True
    assert [step["status"] for step in tracked["timeline"]] == [
        "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert cancelled["status"] == "CANCELLED" and cancelled["can_cancel"] is False
    assert [o["order_id"] for o in history["orders"]] == [order["order_id"]]
    assert history["orders"][0]["status"] == "CANCELLED"
    assert after["is_empty"] is True
    assert order_count(db) == 1


@pytest.mark.parametrize("arguments", [
    {}, {"confirmation_id": ""}, {"confirmation_id": "   "}, {"confirmation_id": None},
    {"confirmation_id": 12345}, {"confirmation_id": "cnf_never_issued"},
    {"confirmation_id": "yes"}, {"confirmed": True}, {"acknowledge_high_value": True},
])
def test_place_order_never_succeeds_without_a_real_confirmation_id(db, client, arguments):
    token = eval_token(client)
    results = call_tools(db, token, [
        ("add_to_cart", {"dish_id": "D0001"}),
        ("preview_order", {}),                       # a real id exists but is not sent
        ("place_order", arguments),
    ])
    assert results[1][0] is True
    assert results[2][0] is False
    assert order_count(db) == 0
    assert rows(db, "select used_at from confirmations") == [{"used_at": None}]


def test_a_confirmation_id_is_single_use_and_bound_to_the_exact_cart(db, client):
    token = eval_token(client)

    async def script(world: World):
        async with world.client(token) as mcp:
            async def call(name, args=None):
                result = await mcp.call_tool(name, args or {})
                text = result.content[0].text
                return result.is_error, (json.loads(text)["error"] if result.is_error
                                         else result.structured_content)

            await call("add_to_cart", {"dish_id": "D0001"})
            _, first = await call("preview_order")
            await call("add_to_cart", {"dish_id": "D0005"})                    # cart changed
            stale = await call("place_order", {"confirmation_id": first["confirmation_id"]})
            _, second = await call("preview_order")
            placed = await call("place_order", {"confirmation_id": second["confirmation_id"]})
            again = await call("place_order", {"confirmation_id": second["confirmation_id"]})
            return first, stale, second, placed, again

    first, stale, second, placed, again = run_mcp(db, script)
    assert stale == (True, stale[1]) and stale[1]["code"] == "CART_CHANGED"
    assert second["confirmation_id"] != first["confirmation_id"]
    assert placed[0] is False and placed[1]["total"] == 343 + 286
    assert again[0] is True and again[1]["code"] == "CONFIRMATION_ALREADY_USED"
    assert again[1]["details"] == {"order_id": placed[1]["order_id"]}
    assert order_count(db) == 1


def test_an_expired_confirmation_id_is_refused(db, client):
    token = eval_token(client)

    async def script(world: World):
        async with world.client(token) as mcp:
            await mcp.call_tool("add_to_cart", {"dish_id": "D0001"})
            preview = (await mcp.call_tool("preview_order", {})).structured_content
            with db.connection() as conn:
                conn.execute("update confirmations set expires_at = now() - interval '1 second'")
            result = await mcp.call_tool(
                "place_order", {"confirmation_id": preview["confirmation_id"]})
            return result.is_error, json.loads(result.content[0].text)["error"]

    failed, error = run_mcp(db, script)
    assert failed and error["code"] == "CONFIRMATION_EXPIRED"
    assert order_count(db) == 0


@pytest.mark.parametrize("profile, quantity, reason", [
    ({"budget": 500}, 2, "OVER_BUDGET"),            # 686 against a budget of 500
    ({}, 6, "HIGH_VALUE_ORDER"),                    # 2058, no budget set
])
def test_a_big_order_needs_an_explicit_true_as_the_second_yes(db, client, profile, quantity, reason):
    token = eval_token(client, **profile)

    async def script(world: World):
        async with world.client(token) as mcp:
            await mcp.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": quantity})
            preview = (await mcp.call_tool("preview_order", {})).structured_content
            confirmation = preview["confirmation_id"]
            attempts = []
            for extra in ({}, {"acknowledge_high_value": False},
                          {"acknowledge_high_value": "true"}, {"acknowledge_high_value": 1}):
                result = await mcp.call_tool(
                    "place_order", {"confirmation_id": confirmation, **extra})
                attempts.append((result.is_error, result.content[0].text, order_count(db)))
            agreed = await mcp.call_tool(
                "place_order", {"confirmation_id": confirmation, "acknowledge_high_value": True})
            return preview, attempts, agreed

    preview, attempts, agreed = run_mcp(db, script)
    assert preview["requires_acknowledgement"] is True
    assert [r["code"] for r in preview["acknowledgement_reasons"]] == [reason]
    assert "acknowledge_high_value=true" in preview["next_step"]
    for failed, _, orders_so_far in attempts:
        assert failed is True and orders_so_far == 0
    # The two well-formed refusals carry the ACK_REQUIRED code and the reason.
    for _, text, _ in attempts[:2]:
        error = json.loads(text)["error"]
        assert error["code"] == "ACK_REQUIRED"
        assert [r["code"] for r in error["details"]["reasons"]] == [reason]
    assert agreed.is_error is False and agreed.structured_content["total"] == 343 * quantity
    assert order_count(db) == 1


def test_preview_and_track_with_nothing_to_act_on(db, client):
    token = eval_token(client)
    results = call_tools(db, token, [
        ("preview_order", {}), ("track_order", {}), ("cancel_order", {"order_id": "ord_missing"}),
        ("get_order_history", {}),
    ])
    assert [ok for ok, _ in results] == [False, False, False, True]
    assert [data["code"] for _, data in results[:3]] == ["CART_EMPTY", "NOT_FOUND", "NOT_FOUND"]
    assert results[3][1] == {"orders": []}


def test_the_simulator_speed_setting_reaches_the_tools(db, client):
    token = eval_token(client)
    fast = make_settings(simulator_speed=100000.0)

    async def script(world: World):
        async with world.client(token) as mcp:
            await mcp.call_tool("add_to_cart", {"dish_id": "D0001"})
            preview = (await mcp.call_tool("preview_order", {})).structured_content
            await mcp.call_tool("place_order", {"confirmation_id": preview["confirmation_id"]})
            with db.connection() as conn:
                conn.execute("update orders set placed_at = now() - interval '1 second'")
            tracked = (await mcp.call_tool("track_order", {})).structured_content
            cancel = await mcp.call_tool("cancel_order", {"order_id": tracked["order_id"]})
            return tracked, cancel.is_error, json.loads(cancel.content[0].text)

    tracked, cancel_failed, cancel = run_mcp(db, script, settings=fast)
    assert tracked["status"] == "DELIVERED" and tracked["can_cancel"] is False
    assert cancel_failed and cancel["error"]["code"] == "NOT_CANCELLABLE"


# --- the tool-call log ---------------------------------------------------------

def test_every_tool_call_is_logged_with_its_outcome(db, client):
    token = eval_token(client, diet="veg")
    call_tools(db, token, [
        ("search_restaurants", {}),
        ("add_to_cart", {"dish_id": "D0002"}),          # refused: chicken for a vegetarian
        ("add_to_cart", {"dish_id": "D0001"}),
        ("place_order", {"confirmation_id": "cnf_made_up"}),
    ])
    logged = rows(db, "select user_id, tool, ok, error_code, latency_ms from tool_calls order by id")
    user_id = rows(db, "select id from users")[0]["id"]
    assert [(r["tool"], r["ok"], r["error_code"]) for r in logged] == [
        ("search_restaurants", True, None),
        ("add_to_cart", False, "DIET_VIOLATION"),
        ("add_to_cart", True, None),
        ("place_order", False, "CONFIRMATION_INVALID"),
    ]
    assert all(r["user_id"] == user_id and r["latency_ms"] >= 0 for r in logged)
