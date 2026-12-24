"""Drive the real /mcp endpoint with the official MCP client, in-process.

Nothing is mocked: requests go through the app's routing, the bearer check, the
MCP SDK's Streamable HTTP transport and the tools, down to the test database.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from tests.conftest import bearer, make_settings
from twiggy.main import create_app

BASE = "http://testserver"
JSON_RPC_HEADERS = {"Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json"}

REQUIRED_TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
                  "place_order", "track_order", "cancel_order"}
EXTRA_TOOLS = {"update_cart_item", "remove_from_cart", "clear_cart", "get_order_history",
               "get_profile", "get_suggestions"}


class World:
    """A running app. Opens plain HTTP clients and MCP clients against it."""

    def __init__(self, app: Any) -> None:
        self.app = app

    def http(self, token: str | None = None, headers: dict[str, str] | None = None):
        all_headers = {**(bearer(token) if token else {}), **(headers or {})}
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app), base_url=BASE, headers=all_headers)

    @asynccontextmanager
    async def client(self, token: str | None):
        """An initialised MCP client that sends `token` as its bearer token."""
        async with self.http(token) as http:
            async with Client(streamable_http_client(BASE + "/mcp", http_client=http)) as client:
                yield client


def run_mcp(db, script: Callable[[World], Awaitable[Any]], *, settings=None) -> Any:
    """Start a fresh app on `db` (with its MCP session manager) and run `script(world)`."""
    app = create_app(settings or make_settings(), db=db)

    async def main() -> Any:
        async with app.router.lifespan_context(app):
            return await script(World(app))

    return asyncio.run(main())


def unpack(result) -> tuple[bool, Any]:
    """(True, structured result) for a success, (False, error body) for a refusal."""
    if result.is_error:
        text = result.content[0].text
        try:
            return False, json.loads(text)["error"]
        except (ValueError, KeyError, TypeError):
            return False, {"code": "NOT_JSON", "message": text}
    return True, result.structured_content


def call_tools(db, token: str | None, calls: list[tuple[str, dict]], *, settings=None
               ) -> list[tuple[bool, Any]]:
    """Run several tool calls, in order, as one user. Returns one (ok, data) per call."""
    async def script(world: World) -> list[tuple[bool, Any]]:
        async with world.client(token) as client:
            return [unpack(await client.call_tool(name, args)) for name, args in calls]

    return run_mcp(db, script, settings=settings)


def call_tool(db, token: str | None, name: str, args: dict | None = None, *, settings=None
              ) -> tuple[bool, Any]:
    return call_tools(db, token, [(name, args or {})], settings=settings)[0]


def eval_token(client, **profile) -> str:
    """A fresh user's token from POST /api/eval/token, as the organisers' tests get it."""
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", **profile}
    response = client.post("/api/eval/token", json=body)
    assert response.status_code == 200, response.text
    return response.json()["token"]
