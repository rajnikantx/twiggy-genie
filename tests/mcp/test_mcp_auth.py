"""The /mcp endpoint: who is let in, and that each token only ever acts for its own user."""
from __future__ import annotations

import pytest

from tests.mcp_helpers import (
    EXTRA_TOOLS, JSON_RPC_HEADERS, REQUIRED_TOOLS, World, call_tool, eval_token, run_mcp,
)
from twiggy.api.deps import SESSION_COOKIE

LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def raw(db, send):
    """Run `await send(world)` and return what it returns."""
    return run_mcp(db, send)


def assert_unauthorized(response) -> None:
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert response.headers["www-authenticate"] == "Bearer"
    assert "/api/eval/token" in response.json()["error"]["message"]


# --- refused ------------------------------------------------------------------

@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_a_request_without_a_token_is_refused(db, method, path):
    async def send(world: World):
        async with world.http(headers=JSON_RPC_HEADERS) as http:
            return await http.request(method, path, json=LIST_TOOLS if method == "POST" else None)

    assert_unauthorized(raw(db, send))


@pytest.mark.parametrize("authorization", [
    "Bearer not-a-real-token", "Bearer ", "Bearer", "Basic dXNlcjpwYXNz", "not-a-real-token",
    "Token abc", "Bearer " + "x" * 5000,
])
def test_a_wrong_or_malformed_authorization_header_is_refused(db, authorization):
    async def send(world: World):
        async with world.http(headers={**JSON_RPC_HEADERS, "Authorization": authorization}) as http:
            return await http.post("/mcp", json=LIST_TOOLS)

    assert_unauthorized(raw(db, send))


def test_the_websites_session_cookie_is_not_accepted_at_mcp(db, client):
    # Only the Authorization header counts, so another website cannot make a
    # signed-in browser call the tools.
    token = eval_token(client)

    async def send(world: World):
        async with world.http(headers={**JSON_RPC_HEADERS,
                                       "Cookie": f"{SESSION_COOKIE}={token}"}) as http:
            return await http.post("/mcp", json=LIST_TOOLS)

    assert_unauthorized(raw(db, send))


@pytest.mark.parametrize("how", ["expired", "revoked"])
def test_an_expired_or_revoked_token_is_refused(db, client, how):
    token = eval_token(client)
    with db.connection() as conn:
        if how == "expired":
            conn.execute("update api_tokens set expires_at = now() - interval '1 minute'")
        else:
            conn.execute("update api_tokens set revoked_at = now()")

    async def send(world: World):
        async with world.http(token, JSON_RPC_HEADERS) as http:
            return await http.post("/mcp", json=LIST_TOOLS)

    assert_unauthorized(raw(db, send))


def test_a_refused_request_never_reaches_a_tool(db, client):
    async def send(world: World):
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "add_to_cart", "arguments": {"dish_id": "D0001"}}}
        async with world.http("not-a-real-token", JSON_RPC_HEADERS) as http:
            return await http.post("/mcp", json=call)

    assert_unauthorized(raw(db, send))
    with db.connection() as conn:
        assert conn.execute("select count(*) as n from carts").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from tool_calls").fetchone()["n"] == 0


# --- let in -------------------------------------------------------------------

def test_a_valid_token_connects_and_lists_the_tools(db, client):
    token = eval_token(client)

    async def script(world: World):
        async with world.client(token) as mcp:
            return mcp.server_info, mcp.instructions, (await mcp.list_tools()).tools

    info, instructions, tools = run_mcp(db, script)
    assert info.name == "Twiggy"
    assert "preview_order" in instructions and "place_order" in instructions
    names = {tool.name for tool in tools}
    assert REQUIRED_TOOLS <= names
    assert names == REQUIRED_TOOLS | EXTRA_TOOLS
    for tool in tools:
        assert tool.description and len(tool.description) > 20, tool.name
        assert tool.input_schema["type"] == "object", tool.name
        assert tool.output_schema and tool.output_schema["type"] == "object", tool.name


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_a_plain_json_rpc_post_works_with_or_without_a_trailing_slash(db, client, path):
    token = eval_token(client)

    async def send(world: World):
        async with world.http(token, JSON_RPC_HEADERS) as http:
            return await http.post(path, json=LIST_TOOLS)

    response = raw(db, send)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["cache-control"] == "no-store"
    assert {tool["name"] for tool in response.json()["result"]["tools"]} >= REQUIRED_TOOLS


def test_a_token_from_sign_up_works_as_the_bearer_token(db, signup):
    account = signup(diet="jain", city="Pune")
    ok, profile = call_tool(db, account["token"], "get_profile")
    assert ok and profile["diet"] == "jain" and profile["city"] == "Pune"


def test_a_browser_preflight_is_answered_without_a_token(db):
    async def send(world: World):
        async with world.http(headers={"Origin": "https://inspector.example",
                                       "Access-Control-Request-Method": "POST"}) as http:
            return await http.request("OPTIONS", "/mcp")

    response = raw(db, send)
    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == "*"
    assert "authorization" in response.headers["access-control-allow-headers"]
    assert "POST" in response.headers["access-control-allow-methods"]


# --- each token is one user ---------------------------------------------------

def test_every_call_acts_for_the_user_the_token_belongs_to(db, client):
    veg = eval_token(client, diet="veg", allergens=["peanut"], city="Pune", budget=400)
    meat = eval_token(client, diet="nonveg", city="Delhi")

    async def script(world: World):
        async with world.client(veg) as first, world.client(meat) as second:
            # Interleaved on purpose: nothing may leak from one connection to the other.
            a1 = await first.call_tool("get_profile", {})
            b1 = await second.call_tool("get_profile", {})
            await first.call_tool("add_to_cart", {"dish_id": "D0001"})
            b2 = await second.call_tool("view_cart", {})
            a2 = await first.call_tool("view_cart", {})
            return (a1.structured_content, b1.structured_content, a2.structured_content,
                    b2.structured_content)

    veg_profile, meat_profile, veg_cart, meat_cart = run_mcp(db, script)
    assert veg_profile == {"diet": "veg", "allergens": ["peanut"], "city": "Pune",
                           "address": None, "budget": 400, "unverified_allergens": []}
    assert meat_profile["diet"] == "nonveg" and meat_profile["city"] == "Delhi"
    assert [item["dish_id"] for item in veg_cart["items"]] == ["D0001"]
    assert meat_cart["is_empty"] is True and meat_cart["items"] == []
    with db.connection() as conn:
        owners = conn.execute("select distinct c.user_id from cart_items i "
                              "join carts c on c.id = i.cart_id").fetchall()
        veg_user = conn.execute("select user_id from profiles where city = 'Pune'").fetchone()
    assert owners == [{"user_id": veg_user["user_id"]}]


def test_a_token_revoked_between_calls_stops_working(db, client):
    token = eval_token(client)

    async def script(world: World):
        async with world.client(token) as mcp:
            before = await mcp.call_tool("view_cart", {})
            with db.connection() as conn:
                conn.execute("update api_tokens set revoked_at = now()")
            try:
                after = await mcp.call_tool("add_to_cart", {"dish_id": "D0001"})
                return before.is_error, ("result", after.is_error)
            except Exception as error:  # the transport reports the 401
                return before.is_error, ("raised", type(error).__name__)

    before_failed, after = run_mcp(db, script)
    assert before_failed is False
    assert after[0] == "raised" or after == ("result", True)
    with db.connection() as conn:
        assert conn.execute("select count(*) as n from cart_items").fetchone()["n"] == 0
