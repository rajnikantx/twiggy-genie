"""The Genie web page and the live order-status feed it listens to.

The page is plain HTML, CSS and JavaScript from the web/ folder: no build step.
It talks to the same JSON API as everything else, signed in by the session cookie.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from . import orders
from .config import ROOT_DIR
from .web import Caller, current_user

WEB_DIR = ROOT_DIR / "web"

router = APIRouter()

# The page loads only its own scripts and styles and talks only to this server.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")

_FINISHED = {"DELIVERED", "CANCELLED"}
MAX_STREAM_SECONDS = 15 * 60
KEEPALIVE_SECONDS = 15


@router.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html", media_type="text/html", headers={
        "Content-Security-Policy": CONTENT_SECURITY_POLICY, "Cache-Control": "no-cache"})


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/api/orders/{order_id}/events")
async def order_events(order_id: str, request: Request,
                       caller: Caller = Depends(current_user)) -> StreamingResponse:
    """Server-sent events for one of the caller's orders: a `status` event with
    the full order now and on every status change, then `end` once the order is
    delivered or cancelled."""
    state = request.app.state
    speed = state.settings.simulator_speed
    interval = min(2.0, max(0.2, 2.0 / speed))

    def read() -> dict:
        with state.db.connection() as conn:
            return orders.track_order(conn, caller.id, order_id, speed=speed)

    first = await run_in_threadpool(read)   # someone else's order is a 404 before any stream

    async def events() -> AsyncIterator[str]:
        order, last_status = first, None
        started = last_sent = time.monotonic()
        while True:
            now = time.monotonic()
            if order["status"] != last_status:
                last_status, last_sent = order["status"], now
                yield _sse("status", order)
            elif now - last_sent >= KEEPALIVE_SECONDS:   # keeps proxies from closing a quiet stream
                last_sent = now
                yield ": keepalive\n\n"
            if (order["status"] in _FINISHED or now - started > MAX_STREAM_SECONDS
                    or await request.is_disconnected()):
                break
            await asyncio.sleep(interval)
            order = await run_in_threadpool(read)
        yield _sse("end", {})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no"})
