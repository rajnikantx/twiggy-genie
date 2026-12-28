"""Shareable group-order invite links attached directly to a host's active cart.

Instead of a separate group cart, a host's normal cart becomes a shared group
order as soon as they create a 30-minute invite link (`#join=<secret>`). Only
the SHA-256 hash of the secret is stored in Postgres. Friends can open the link
without signing in and add eligible dishes straight into the host's cart; host
diet/allergen/budget guardrails (plus the friend's own profile if signed in) are
enforced in code, and only the host can review and place the order.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg

from twiggy.commerce import accounts, carts, guardrails
from twiggy.commerce.catalogue import Catalogue, get_dish
from twiggy.core.errors import ApiError

INVITE_TTL_SECONDS = 30 * 60   # 30 minutes
_INACTIVE_MSG = "This invitation is no longer active."


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _clean_secret(value: Any) -> str:
    if not isinstance(value, str):
        raise ApiError(404, "INVITE_INACTIVE", _INACTIVE_MSG)
    secret = value.strip()
    if len(secret) < 16 or len(secret) > 128:
        raise ApiError(404, "INVITE_INACTIVE", _INACTIVE_MSG)
    return secret


def is_active_for_cart(conn: psycopg.Connection, cart_id: int | None, *,
                       now: datetime | None = None) -> bool:
    if cart_id is None:
        return False
    row = conn.execute(
        "select 1 from cart_invites where cart_id = %s and expires_at > %s",
        (cart_id, _now(now))).fetchone()
    return row is not None


def revoke_for_cart(conn: psycopg.Connection, cart_id: int | None) -> bool:
    if cart_id is None:
        return False
    cur = conn.execute("delete from cart_invites where cart_id = %s", (cart_id,))
    return bool(cur.rowcount)


def create_invite(conn: psycopg.Connection, catalogue: Catalogue, user_id: int, *,
                  now: datetime | None = None) -> dict:
    """Create or rotate a 30-minute invite link for the caller's active cart."""
    now = _now(now)
    cart = carts.load_cart(conn, catalogue, user_id, lock=True)
    if cart.is_empty or cart.cart_id is None or cart.restaurant is None:
        raise ApiError(409, "CART_EMPTY",
                       "Add at least one dish to your cart before inviting friends.")
    if not cart.restaurant["is_open"]:
        raise ApiError(409, "RESTAURANT_CLOSED",
                       f"{cart.restaurant['name']} is closed and is not taking orders.")

    secret = secrets.token_hex(32)
    expires_at = now + timedelta(seconds=INVITE_TTL_SECONDS)
    conn.execute(
        "insert into cart_invites (cart_id, token_hash, expires_at, created_at) "
        "values (%s, %s, %s, %s) "
        "on conflict (cart_id) do update set token_hash = excluded.token_hash, "
        "expires_at = excluded.expires_at, created_at = excluded.created_at",
        (cart.cart_id, _hash(secret), expires_at, now))
    return {
        "secret": secret,
        "expires_at": expires_at.isoformat(),
        "expires_in_seconds": INVITE_TTL_SECONDS,
        "restaurant": {
            "id": cart.restaurant["id"],
            "name": cart.restaurant["name"],
            "city": cart.restaurant["city"],
            "cuisine": cart.restaurant["cuisine"],
        },
    }


def revoke_invite(conn: psycopg.Connection, user_id: int) -> dict:
    """Stop sharing the caller's active cart; all cart items remain untouched."""
    row = conn.execute(
        "select id from carts where user_id = %s and status = 'ACTIVE'", (user_id,)).fetchone()
    revoked = revoke_for_cart(conn, row["id"] if row else None)
    return {"revoked": revoked, "group_active": False}


def _resolve_invite(conn: psycopg.Connection, catalogue: Catalogue, secret: Any, *,
                    now: datetime | None = None, lock: bool = False) -> tuple[dict, carts.CartState, str]:
    now = _now(now)
    cleaned = _clean_secret(secret)
    row = conn.execute(
        "select i.cart_id, i.expires_at, c.user_id, u.name as host_name "
        "from cart_invites i "
        "join carts c on c.id = i.cart_id "
        "join users u on u.id = c.user_id "
        "where i.token_hash = %s and c.status = 'ACTIVE' and i.expires_at > %s"
        + (" for update of c" if lock else ""),
        (_hash(cleaned), now)).fetchone()
    if row is None:
        raise ApiError(404, "INVITE_INACTIVE", _INACTIVE_MSG)
    cart = carts.load_cart(conn, catalogue, row["user_id"], lock=lock)
    if cart.is_empty or cart.restaurant is None or not cart.restaurant["is_open"]:
        raise ApiError(404, "INVITE_INACTIVE", _INACTIVE_MSG)
    host_name = (row["host_name"] or "Your friend").strip()
    return row, cart, host_name


def _remaining_budget(cart: carts.CartState) -> int | None:
    budget = cart.profile.get("budget")
    if budget is None:
        return None
    return max(0, int(budget) - int(cart.total))


def _dish_allowed(dish: dict, restaurant: dict, host_profile: dict,
                  guest_profile: dict | None, remaining_budget: int | None) -> bool:
    if remaining_budget is not None and dish["price"] > remaining_budget:
        return False
    if guardrails.check_dish(host_profile, dish, restaurant):
        return False
    if guest_profile is not None and guardrails.check_dish(guest_profile, dish, restaurant):
        return False
    return True


def read_invite(conn: psycopg.Connection, catalogue: Catalogue, secret: Any, *,
                guest_user_id: int | None = None, now: datetime | None = None) -> dict:
    """Return the shared restaurant and eligible dishes for a friend opening `#join=...`."""
    row, cart, host_name = _resolve_invite(conn, catalogue, secret, now=now, lock=False)
    restaurant = cart.restaurant
    assert restaurant is not None
    guest_profile = (accounts.get_profile(conn, guest_user_id)
                     if guest_user_id is not None and guest_user_id != row["user_id"] else None)
    remaining = _remaining_budget(cart)

    items = []
    for dish in catalogue.menus.get(restaurant["id"], ()):
        if not _dish_allowed(dish, restaurant, cart.profile, guest_profile, remaining):
            continue
        items.append({
            "dish_id": dish["id"],
            "name": dish["name"],
            "price": dish["price"],
            "veg_type": dish["veg_type"],
            "spice_level": dish["spice_level"],
            "allergens": list(dish["allergens"]),
            "prep_minutes": dish["prep_minutes"],
        })
    return {
        "host_name": host_name,
        "is_host": guest_user_id == row["user_id"],
        "restaurant": {
            "id": restaurant["id"],
            "name": restaurant["name"],
            "city": restaurant["city"],
            "cuisine": restaurant["cuisine"],
        },
        "cart_total": cart.total,
        "item_count": sum(line["quantity"] for line in cart.lines),
        "remaining_budget": remaining,
        "expires_at": row["expires_at"].isoformat(),
        "items": items,
    }


def _clean_friend_name(value: Any, fallback: str = "A friend") -> str:
    if isinstance(value, str):
        cleaned = " ".join(value.strip().split())[:40]
        if cleaned:
            return cleaned
    return fallback


def add_via_invite(conn: psycopg.Connection, catalogue: Catalogue, secret: Any, dish_id: Any, *,
                   quantity: Any = 1, friend_name: Any = None,
                   guest_user_id: int | None = None, guest_user_name: str | None = None,
                   now: datetime | None = None) -> dict:
    """Add `quantity` of an eligible dish directly into the host's shared cart."""
    row, cart, _ = _resolve_invite(conn, catalogue, secret, now=now, lock=True)
    restaurant = cart.restaurant
    assert restaurant is not None and cart.cart_id is not None

    dish = get_dish(catalogue, dish_id)
    count = carts.parse_quantity(1 if quantity is None else quantity)
    if dish["restaurant_id"] != restaurant["id"]:
        raise ApiError(409, "GROUP_OTHER_RESTAURANT",
                       f"This shared cart is for {restaurant['name']}. Pick a dish from its menu.")

    blocks = guardrails.check_dish(cart.profile, dish, restaurant)
    if blocks:
        raise guardrails.violation_error(
            blocks, advice="This dish does not fit the host's dietary or allergen limits.")

    if guest_user_id is not None and guest_user_id != row["user_id"]:
        guest_blocks = guardrails.check_dish(
            accounts.get_profile(conn, guest_user_id), dish, restaurant)
        if guest_blocks:
            raise guardrails.violation_error(
                guest_blocks, advice="This dish does not fit your dietary or allergen limits.")

    added_cost = dish["price"] * count
    remaining = _remaining_budget(cart)
    if remaining is not None and added_cost > remaining:
        raise ApiError(
            422, "OVER_BUDGET",
            f"{count} × {dish['name']} (₹{added_cost}) exceeds the remaining ₹{remaining} budget for this shared cart.")

    rows = conn.execute(
        "select dish_id, quantity from cart_items where cart_id = %s", (cart.cart_id,)).fetchall()
    already = next((r["quantity"] for r in rows if r["dish_id"] == dish["id"]), 0)
    if already + count > carts.MAX_QUANTITY:
        raise ApiError(400, "INVALID_QUANTITY",
                       f"The cart already has {already} of this dish; the most is {carts.MAX_QUANTITY}.")
    if not already and len(rows) >= carts.MAX_LINES:
        raise ApiError(409, "CART_FULL",
                       f"A cart holds at most {carts.MAX_LINES} different dishes.")

    actor = _clean_friend_name(friend_name, fallback=_clean_friend_name(guest_user_name))
    conn.execute(
        "insert into cart_items (cart_id, dish_id, quantity, unit_price) values (%s, %s, %s, %s) "
        "on conflict (cart_id, dish_id) do update set quantity = excluded.quantity, "
        "unit_price = excluded.unit_price",
        (cart.cart_id, dish["id"], already + count, dish["price"]))
    conn.execute(
        "insert into cart_invite_events (cart_id, actor_name, dish_id, dish_name, quantity) "
        "values (%s, %s, %s, %s, %s)",
        (cart.cart_id, actor, dish["id"], dish["name"], count))
    conn.execute(
        "update carts set version = version + 1, updated_at = now() where id = %s",
        (cart.cart_id,))
    return {
        "added": True,
        "actor_name": actor,
        "dish_id": dish["id"],
        "dish_name": dish["name"],
        "quantity": count,
        "restaurant_name": restaurant["name"],
    }
