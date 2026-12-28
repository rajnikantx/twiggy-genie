"""Previewing, placing, tracking and cancelling orders.

The rule that matters most lives here: an order can only be created from a
confirmation id that `preview_order` issued for this user and this exact cart,
that has not expired and has not been used. That is enforced by one conditional
UPDATE inside the order's transaction, not by anything an agent is told.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg

from twiggy.commerce import accounts, guardrails, simulator
from twiggy.commerce.carts import load_cart
from twiggy.commerce.catalogue import Catalogue
from twiggy.core.errors import ApiError

#: How long a confirmation id stays valid.
CONFIRMATION_TTL_SECONDS = 300
MAX_ID_LENGTH = 100


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


# --- preview -----------------------------------------------------------------

def preview_order(conn: psycopg.Connection, catalogue: Catalogue, user_id: int, *,
                  now: datetime | None = None) -> dict:
    """Check the cart and issue a confirmation id for exactly this cart."""
    now = _now(now)
    cart = load_cart(conn, catalogue, user_id, lock=True)
    if cart.is_empty:
        raise ApiError(409, "CART_EMPTY",
                       "The cart is empty, so there is nothing to preview. Add a dish first.")
    if cart.blocks:
        raise guardrails.violation_error(
            cart.blocks,
            advice="No confirmation id was issued. Remove the blocked item(s) and preview again.")

    confirmation_id = "cnf_" + secrets.token_urlsafe(18)
    expires_at = now + timedelta(seconds=CONFIRMATION_TTL_SECONDS)
    conn.execute(
        "insert into confirmations (id, user_id, cart_id, cart_version, cart_hash, total, "
        "requires_ack, created_at, expires_at) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (confirmation_id, user_id, cart.cart_id, cart.version, cart.fingerprint, cart.total,
         bool(cart.ack_reasons), now, expires_at))

    view = cart.view()
    next_step = ("Show the user this exact cart, total, delivery time and address, and wait for "
                 "their explicit yes. Only then call place_order with this confirmation_id.")
    if cart.ack_reasons:
        next_step += (" This order also needs a second, explicit go-ahead: tell the user why "
                      "(see acknowledgement_reasons) and, only if they agree, call place_order "
                      "with acknowledge_high_value=true.")
    return {
        "confirmation_id": confirmation_id,
        "expires_at": expires_at.isoformat(),
        "expires_in_seconds": CONFIRMATION_TTL_SECONDS,
        "restaurant": view["restaurant"], "items": view["items"],
        "item_count": view["item_count"], "total": view["total"], "currency": "INR",
        "eta_minutes": view["eta_minutes"], "deliver_to": view["deliver_to"],
        "requires_acknowledgement": view["requires_acknowledgement"],
        "acknowledgement_reasons": view["acknowledgement_reasons"],
        "warnings": view["warnings"],
        "next_step": next_step,
    }


# --- place -------------------------------------------------------------------

_PREVIEW_AGAIN = "Call preview_order again, show the user the result and get their yes."


def _why_not_usable(conn: psycopg.Connection, user_id: int, confirmation_id: str,
                    now: datetime) -> ApiError:
    """The confirmation could not be claimed: say exactly why."""
    row = conn.execute(
        "select c.used_at, c.expires_at, o.id as order_id from confirmations c "
        "left join orders o on o.confirmation_id = c.id "
        "where c.id = %s and c.user_id = %s", (confirmation_id, user_id)).fetchone()
    if row is None:  # unknown, or it belongs to someone else: the answer is the same
        return ApiError(404, "CONFIRMATION_INVALID",
                        "That confirmation id is not valid for this user. " + _PREVIEW_AGAIN)
    if row["used_at"] is not None:
        return ApiError(409, "CONFIRMATION_ALREADY_USED",
                        "That confirmation id was already used; an order was placed with it. "
                        "No second order was created.",
                        details={"order_id": row["order_id"]})
    return ApiError(410, "CONFIRMATION_EXPIRED",
                    "That confirmation id has expired. " + _PREVIEW_AGAIN)


def place_order(conn: psycopg.Connection, catalogue: Catalogue, user_id: int,
                confirmation_id: Any, *, acknowledge_high_value: bool = False,
                now: datetime | None = None, speed: float = 1.0) -> dict:
    """Turn the previewed cart into an order. Every refusal leaves the id unused."""
    now = _now(now)
    if not isinstance(confirmation_id, str) or not confirmation_id.strip():
        raise ApiError(400, "CONFIRMATION_INVALID",
                       "place_order needs the confirmation_id returned by preview_order. "
                       + _PREVIEW_AGAIN)
    confirmation_id = confirmation_id.strip()
    if len(confirmation_id) > MAX_ID_LENGTH:
        raise ApiError(404, "CONFIRMATION_INVALID",
                       "That confirmation id is not valid for this user. " + _PREVIEW_AGAIN)

    # The gate. One statement claims the id only if it is this user's, unused and
    # unexpired; two requests racing with the same id cannot both get a row back.
    # If any check below fails, the transaction rolls back and the id is unclaimed.
    claimed = conn.execute(
        "update confirmations set used_at = %s "
        "where id = %s and user_id = %s and used_at is null and expires_at > %s "
        "returning cart_id, cart_hash",
        (now, confirmation_id, user_id, now)).fetchone()
    if claimed is None:
        raise _why_not_usable(conn, user_id, confirmation_id, now)

    cart = load_cart(conn, catalogue, user_id, lock=True)
    if cart.cart_id != claimed["cart_id"] or cart.fingerprint != claimed["cart_hash"]:
        raise ApiError(409, "CART_CHANGED",
                       "The cart changed after that preview, so it no longer matches what the "
                       "user saw. No order was placed. " + _PREVIEW_AGAIN)
    if cart.blocks:  # e.g. the profile gained an allergen, or the restaurant closed
        raise guardrails.violation_error(
            cart.blocks, advice="No order was placed. Remove the blocked item(s) and preview again.")
    if cart.ack_reasons and acknowledge_high_value is not True:
        raise ApiError(
            409, "ACK_REQUIRED",
            " ".join(reason.message for reason in cart.ack_reasons)
            + " No order was placed. Tell the user this and ask again; only if they explicitly "
              "agree, call place_order with the same confirmation_id and "
              "acknowledge_high_value=true.",
            details={"reasons": [reason.to_dict() for reason in cart.ack_reasons],
                     "total": cart.total})

    order_id = "ord_" + secrets.token_hex(8)
    restaurant = cart.restaurant
    # The address comes from the stored profile. No caller can supply one.
    conn.execute(
        "insert into orders (id, user_id, restaurant_id, restaurant_name, total, address, city, "
        "eta_minutes, confirmation_id, placed_at) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (order_id, user_id, restaurant["id"], restaurant["name"], cart.total,
         cart.profile.get("address") or "", cart.profile.get("city"), cart.eta_minutes,
         confirmation_id, now))
    with conn.cursor() as cur:
        cur.executemany(
            "insert into order_items (order_id, dish_id, name, quantity, unit_price) "
            "values (%s, %s, %s, %s, %s)",
            [(order_id, line["dish"]["id"], line["dish"]["name"], line["quantity"],
              line["unit_price"]) for line in cart.lines])
    conn.execute("delete from cart_invites where cart_id = %s", (cart.cart_id,))
    conn.execute("update carts set status = 'ORDERED', updated_at = %s where id = %s",
                 (now, cart.cart_id))
    return {**_load_order(conn, user_id, order_id, now, speed),
            "message": "Order placed. Use track_order to follow it."}


# --- track, cancel, list ------------------------------------------------------

def _order_view(order: dict, items: list[dict], now: datetime, speed: float) -> dict:
    status = simulator.status_at(order["placed_at"], now, speed=speed,
                                 cancelled_at=order["cancelled_at"])
    active = status not in (simulator.CANCELLED, "DELIVERED")
    return {
        "order_id": order["id"], "status": status,
        "restaurant": {"id": order["restaurant_id"], "name": order["restaurant_name"]},
        "items": [{"dish_id": item["dish_id"], "name": item["name"], "quantity": item["quantity"],
                   "unit_price": item["unit_price"],
                   "line_total": item["quantity"] * item["unit_price"]} for item in items],
        "total": order["total"], "currency": "INR",
        "deliver_to": {"address": order["address"] or None, "city": order["city"]},
        "eta_minutes": order["eta_minutes"],
        "placed_at": order["placed_at"].isoformat(),
        "cancelled_at": order["cancelled_at"].isoformat() if order["cancelled_at"] else None,
        "can_cancel": status in simulator.CANCELLABLE,
        "seconds_until_delivered": simulator.seconds_until_delivered(
            order["placed_at"], now, speed=speed) if active else None,
        "timeline": simulator.timeline(order["placed_at"], now, speed=speed,
                                       cancelled_at=order["cancelled_at"]),
    }


_ORDER_COLUMNS = ("id, restaurant_id, restaurant_name, total, address, city, eta_minutes, "
                  "placed_at, cancelled_at")


def _items(conn: psycopg.Connection, order_id: str) -> list[dict]:
    return conn.execute(
        "select dish_id, name, quantity, unit_price from order_items where order_id = %s "
        "order by dish_id", (order_id,)).fetchall()


def _items_by_order(conn: psycopg.Connection, order_ids: list[str]) -> dict[str, list[dict]]:
    """Load items for many orders in a single query (avoids N+1 DB round trips)."""
    if not order_ids:
        return {}
    rows = conn.execute(
        "select order_id, dish_id, name, quantity, unit_price from order_items "
        "where order_id = any(%s) order by order_id, dish_id",
        (order_ids,)).fetchall()
    grouped: dict[str, list[dict]] = {oid: [] for oid in order_ids}
    for row in rows:
        grouped[row["order_id"]].append(row)
    return grouped


def _find_order(conn: psycopg.Connection, user_id: int, order_id: Any, *,
                lock: bool = False) -> dict:
    """One of THIS user's orders. Someone else's order looks exactly like a missing one."""
    row = None
    if isinstance(order_id, str) and 0 < len(order_id.strip()) <= MAX_ID_LENGTH:
        row = conn.execute(
            f"select {_ORDER_COLUMNS} from orders where id = %s and user_id = %s"
            + (" for update" if lock else ""), (order_id.strip(), user_id)).fetchone()
    if row is None:
        raise ApiError(404, "NOT_FOUND",
                       f"No order with id {order_id!r} for this user. Call track_order without "
                       "an id for the latest order.")
    return row


def _load_order(conn: psycopg.Connection, user_id: int, order_id: str, now: datetime,
                speed: float) -> dict:
    order = _find_order(conn, user_id, order_id)
    return _order_view(order, _items(conn, order["id"]), now, speed)


def track_order(conn: psycopg.Connection, user_id: int, order_id: Any = None, *,
                now: datetime | None = None, speed: float = 1.0) -> dict:
    """Status of one order; with no id, the user's most recent order."""
    now = _now(now)
    if order_id is None or (isinstance(order_id, str) and not order_id.strip()):
        latest = conn.execute(
            "select id from orders where user_id = %s order by placed_at desc, id desc limit 1",
            (user_id,)).fetchone()
        if latest is None:
            raise ApiError(404, "NOT_FOUND", "This user has not placed any order yet.")
        order_id = latest["id"]
    return _load_order(conn, user_id, order_id, now, speed)


def cancel_order(conn: psycopg.Connection, user_id: int, order_id: Any, *,
                 now: datetime | None = None, speed: float = 1.0) -> dict:
    """Cancel an order that has not left the restaurant yet."""
    now = _now(now)
    order = _find_order(conn, user_id, order_id, lock=True)
    status = simulator.status_at(order["placed_at"], now, speed=speed,
                                 cancelled_at=order["cancelled_at"])
    if status == simulator.CANCELLED:
        return {**_order_view(order, _items(conn, order["id"]), now, speed),
                "message": "This order was already cancelled."}
    if status not in simulator.CANCELLABLE:
        raise ApiError(
            409, "NOT_CANCELLABLE",
            f"This order is {status} and can no longer be cancelled. An order can be cancelled "
            "until it is out for delivery.", details={"status": status})
    conn.execute("update orders set cancelled_at = %s where id = %s and user_id = %s",
                 (now, order["id"], user_id))
    return {**_load_order(conn, user_id, order["id"], now, speed),
            "message": "Order cancelled."}


def list_orders(conn: psycopg.Connection, user_id: int, *, limit: int = 20,
                now: datetime | None = None, speed: float = 1.0) -> dict:
    """The user's orders, newest first."""
    now = _now(now)
    rows = conn.execute(
        f"select {_ORDER_COLUMNS} from orders where user_id = %s "
        "order by placed_at desc, id desc limit %s", (user_id, max(1, min(50, limit)))).fetchall()
    items_map = _items_by_order(conn, [row["id"] for row in rows])
    return {"orders": [_order_view(row, items_map.get(row["id"], []), now, speed) for row in rows]}


def usual_order(conn: psycopg.Connection, catalogue: Catalogue, user_id: int) -> dict | None:
    """The user's most frequently ordered safe dish from past non-cancelled orders.

    Re-checks the user's current profile and restaurant open status, so a dish
    that no longer fits their diet/allergens or a closed restaurant is skipped.
    """
    rows = conn.execute(
        "select o.restaurant_id, i.dish_id, count(*) as times, max(o.placed_at) as last_at "
        "from orders o join order_items i on i.order_id = o.id "
        "where o.user_id = %s and o.cancelled_at is null "
        "group by o.restaurant_id, i.dish_id "
        "order by times desc, last_at desc limit 10",
        (user_id,)).fetchall()
    if not rows:
        return None
    profile = accounts.get_profile(conn, user_id)
    for row in rows:
        dish = catalogue.dishes.get(row["dish_id"])
        restaurant = catalogue.restaurants.get(row["restaurant_id"])
        if dish is None or restaurant is None:
            continue
        if guardrails.check_dish(profile, dish, restaurant):
            continue
        return {
            "restaurant_id": restaurant["id"],
            "restaurant_name": restaurant["name"],
            "dish_id": dish["id"],
            "dish_name": dish["name"],
            "price": dish["price"],
            "times_ordered": int(row["times"]),
        }
    return None
