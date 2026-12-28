"""Carts: one open cart per user, one restaurant per cart.

Every function works on the caller's transaction and reads the user's profile
from the database itself, so the safety rules always use the stored profile and
no caller can pass in a friendlier one.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

import psycopg

from twiggy.commerce import accounts, geo, guardrails
from twiggy.commerce.catalogue import Catalogue, get_dish
from twiggy.core.errors import ApiError
from twiggy.commerce.guardrails import Block

MAX_QUANTITY = 50   # of one dish
MAX_LINES = 30      # different dishes in one cart

_NOT_ADDED = ("It was NOT added to the cart. Do not try this dish again; "
              "offer the user a different one.")


def parse_quantity(value: Any, *, allow_zero: bool = False) -> int:
    low = 0 if allow_zero else 1
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= MAX_QUANTITY:
        raise ApiError(400, "INVALID_QUANTITY",
                       f"quantity must be a whole number from {low} to {MAX_QUANTITY}.",
                       field="quantity")
    return value


def fingerprint(restaurant_id: str | None, rows: list[dict]) -> str:
    """Identifies exactly this cart: restaurant, dishes, quantities and prices."""
    parts = sorted(f"{row['dish_id']}x{row['quantity']}@{row['unit_price']}" for row in rows)
    text = f"{restaurant_id or ''}|" + ";".join(parts)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CartState:
    """A cart as it is right now, judged against the user's current profile."""
    cart_id: int | None
    version: int
    restaurant: dict | None
    lines: list[dict]            # {"dish", "quantity", "unit_price", "blocks"}
    profile: dict
    total: int
    eta_minutes: int | None
    fingerprint: str
    blocks: list[Block]          # every reason some line cannot be ordered
    ack_reasons: list[Block]     # why the order needs a second, explicit yes
    group_active: bool = False   # true while an unexpired share link exists for this cart
    group_events: tuple[dict, ...] = ()   # recent friend additions via share link

    @property
    def is_empty(self) -> bool:
        return not self.lines

    def view(self) -> dict:
        restaurant = None
        warnings: list[str] = []
        if self.restaurant is not None:
            km = geo.distance_km(self.profile, self.restaurant)
            restaurant = {
                "id": self.restaurant["id"], "name": self.restaurant["name"],
                "city": self.restaurant["city"], "cuisine": self.restaurant["cuisine"],
                "is_open": self.restaurant["is_open"],
                "distance_km": round(km, 1), "travel_minutes": geo.travel_minutes(km),
            }
            if self.profile.get("city") and self.profile["city"] != self.restaurant["city"]:
                warnings.append(
                    f"{self.restaurant['name']} is in {self.restaurant['city']}, "
                    f"not the user's city ({self.profile['city']}).")
        items = []
        for line in self.lines:
            dish = line["dish"]
            items.append({
                "dish_id": dish["id"], "name": dish["name"], "quantity": line["quantity"],
                "unit_price": line["unit_price"],
                "line_total": line["quantity"] * line["unit_price"],
                "veg_type": dish["veg_type"], "spice_level": dish["spice_level"],
                "allergens": list(dish["allergens"]), "prep_minutes": dish["prep_minutes"],
                "allowed": not line["blocks"],
                "blocked_reasons": [block.to_dict() for block in line["blocks"]],
            })
            if line["blocks"]:
                warnings.append(
                    f"{dish['name']} can no longer be ordered: "
                    + " ".join(block.message for block in line["blocks"]) + " Remove it.")
        for reason in self.ack_reasons:
            warnings.append(reason.message + " Ask the user to confirm this explicitly.")
        unverified = guardrails.unverified_allergens(self.profile)
        if unverified and self.lines:
            warnings.append(
                "The menu data has no label for: "
                + ", ".join(a.replace("_", " ") for a in unverified)
                + ". Dishes were checked by name only; tell the user this cannot be fully verified.")
        return {
            "cart_id": self.cart_id, "version": self.version, "is_empty": self.is_empty,
            "restaurant": restaurant, "items": items,
            "item_count": sum(line["quantity"] for line in self.lines),
            "total": self.total, "currency": "INR", "eta_minutes": self.eta_minutes,
            "deliver_to": {"address": self.profile.get("address") or None,
                           "city": self.profile.get("city")},
            "can_order": bool(self.lines) and not self.blocks,
            "requires_acknowledgement": bool(self.ack_reasons),
            "acknowledgement_reasons": [reason.to_dict() for reason in self.ack_reasons],
            "warnings": warnings,
            "group_active": self.group_active,
            "group_events": list(self.group_events),
        }


def _rows(conn: psycopg.Connection, cart_id: int) -> list[dict]:
    return conn.execute(
        "select dish_id, quantity, unit_price from cart_items where cart_id = %s "
        "order by added_at, dish_id", (cart_id,)).fetchall()


def load_cart(conn: psycopg.Connection, catalogue: Catalogue, user_id: int, *,
              lock: bool = False) -> CartState:
    """The user's open cart. `lock=True` holds it until the transaction ends."""
    profile = accounts.get_profile(conn, user_id)
    cart = conn.execute(
        "select id, restaurant_id, version from carts where user_id = %s and status = 'ACTIVE'"
        + (" for update" if lock else ""), (user_id,)).fetchone()
    rows = _rows(conn, cart["id"]) if cart else []
    restaurant = catalogue.restaurants[cart["restaurant_id"]] if rows else None

    lines: list[dict] = []
    blocks: list[Block] = []
    for row in rows:
        dish = catalogue.dishes[row["dish_id"]]
        line_blocks = guardrails.check_dish(profile, dish, restaurant)
        blocks.extend(line_blocks)
        lines.append({"dish": dish, "quantity": row["quantity"],
                      "unit_price": row["unit_price"], "blocks": line_blocks})
    total = sum(line["quantity"] * line["unit_price"] for line in lines)
    eta = None
    group_active = False
    group_events: tuple[dict, ...] = ()
    if lines:
        travel = geo.travel_minutes(geo.distance_km(profile, restaurant))
        eta = max(line["dish"]["prep_minutes"] for line in lines) + travel
        group_active = conn.execute(
            "select 1 from cart_invites where cart_id = %s and expires_at > now()",
            (cart["id"],)).fetchone() is not None
        event_rows = conn.execute(
            "select id, actor_name, dish_id, dish_name, quantity, created_at "
            "from cart_invite_events where cart_id = %s order by id desc limit 20",
            (cart["id"],)).fetchall()
        group_events = tuple(
            {"id": e["id"], "actor_name": e["actor_name"], "dish_id": e["dish_id"],
             "dish_name": e["dish_name"], "quantity": e["quantity"],
             "created_at": e["created_at"].isoformat()}
            for e in reversed(event_rows))
    return CartState(
        cart_id=cart["id"] if cart else None, version=cart["version"] if cart else 0,
        restaurant=restaurant, lines=lines, profile=profile, total=total, eta_minutes=eta,
        fingerprint=fingerprint(restaurant["id"] if restaurant else None, rows),
        blocks=blocks,
        ack_reasons=guardrails.acknowledgement_reasons(total, profile) if lines else [],
        group_active=group_active,
        group_events=group_events,
    )


def _lock_open_cart(conn: psycopg.Connection, user_id: int) -> dict:
    """The user's open cart, created if needed, locked for this transaction."""
    conn.execute(
        "insert into carts (user_id) values (%s) "
        "on conflict (user_id) where status = 'ACTIVE' do nothing", (user_id,))
    return conn.execute(
        "select id, restaurant_id, version from carts "
        "where user_id = %s and status = 'ACTIVE' for update", (user_id,)).fetchone()


def _changed(conn: psycopg.Connection, cart_id: int, restaurant_id: str | None) -> None:
    """Every change bumps the version, which makes older confirmations useless."""
    conn.execute(
        "update carts set restaurant_id = %s, version = version + 1, updated_at = now() "
        "where id = %s", (restaurant_id, cart_id))


def _result(conn: psycopg.Connection, catalogue: Catalogue, user_id: int, message: str) -> dict:
    return {**load_cart(conn, catalogue, user_id).view(), "message": message}


def view_cart(conn: psycopg.Connection, catalogue: Catalogue, user_id: int) -> dict:
    return load_cart(conn, catalogue, user_id).view()


def add_to_cart(conn: psycopg.Connection, catalogue: Catalogue, user_id: int, dish_id: Any,
                quantity: Any = 1, *, replace_cart: bool = False) -> dict:
    """Add `quantity` of a dish. Adding a dish already in the cart increases it."""
    dish = get_dish(catalogue, dish_id)
    count = parse_quantity(quantity)
    restaurant = catalogue.restaurants[dish["restaurant_id"]]
    profile = accounts.get_profile(conn, user_id)

    # The guardrail. Nothing below runs for a dish the user must not have.
    blocks = guardrails.check_dish(profile, dish, restaurant)
    if blocks:
        raise guardrails.violation_error(blocks, advice=_NOT_ADDED)

    cart = _lock_open_cart(conn, user_id)
    rows = _rows(conn, cart["id"])
    if rows and cart["restaurant_id"] != restaurant["id"]:
        other = catalogue.restaurants[cart["restaurant_id"]]
        if not replace_cart:
            raise ApiError(
                409, "CART_HAS_OTHER_RESTAURANT",
                f"The cart has items from {other['name']} ({other['id']}) and a cart holds one "
                f"restaurant. Ask the user; to start a new cart from {restaurant['name']}, call "
                "add_to_cart again with replace_cart=true.",
                details={"cart_restaurant_id": other["id"], "cart_restaurant_name": other["name"]})
        conn.execute("delete from cart_items where cart_id = %s", (cart["id"],))
        conn.execute("delete from cart_invites where cart_id = %s", (cart["id"],))
        conn.execute("delete from cart_invite_events where cart_id = %s", (cart["id"],))
        rows = []

    already = next((row["quantity"] for row in rows if row["dish_id"] == dish["id"]), 0)
    if already + count > MAX_QUANTITY:
        raise ApiError(400, "INVALID_QUANTITY",
                       f"The cart already has {already} of this dish; the most is {MAX_QUANTITY}.",
                       field="quantity")
    if not already and len(rows) >= MAX_LINES:
        raise ApiError(409, "CART_FULL", f"A cart holds at most {MAX_LINES} different dishes.")
    conn.execute(
        "insert into cart_items (cart_id, dish_id, quantity, unit_price) values (%s, %s, %s, %s) "
        "on conflict (cart_id, dish_id) do update set quantity = excluded.quantity, "
        "unit_price = excluded.unit_price",
        (cart["id"], dish["id"], already + count, dish["price"]))
    _changed(conn, cart["id"], restaurant["id"])
    return _result(conn, catalogue, user_id,
                   f"Added {count} x {dish['name']}. The cart now has {already + count}.")


def update_cart_item(conn: psycopg.Connection, catalogue: Catalogue, user_id: int, dish_id: Any,
                     quantity: Any) -> dict:
    """Set the quantity of a dish already in the cart. 0 removes it."""
    dish = get_dish(catalogue, dish_id)
    count = parse_quantity(quantity, allow_zero=True)
    cart = _lock_open_cart(conn, user_id)
    rows = _rows(conn, cart["id"])
    if not any(row["dish_id"] == dish["id"] for row in rows):
        raise ApiError(404, "NOT_IN_CART",
                       f"{dish['name']} ({dish['id']}) is not in the cart. "
                       "Call view_cart to see what is.")
    if count == 0:
        conn.execute("delete from cart_items where cart_id = %s and dish_id = %s",
                     (cart["id"], dish["id"]))
        if len(rows) <= 1:
            conn.execute("delete from cart_invites where cart_id = %s", (cart["id"],))
            conn.execute("delete from cart_invite_events where cart_id = %s", (cart["id"],))
        _changed(conn, cart["id"], cart["restaurant_id"] if len(rows) > 1 else None)
        return _result(conn, catalogue, user_id, f"Removed {dish['name']}.")

    restaurant = catalogue.restaurants[dish["restaurant_id"]]
    blocks = guardrails.check_dish(accounts.get_profile(conn, user_id), dish, restaurant)
    if blocks:  # the profile changed since it was added: it can only be removed now
        raise guardrails.violation_error(
            blocks, advice="Its quantity was not changed. Remove it from the cart instead.")
    conn.execute("update cart_items set quantity = %s where cart_id = %s and dish_id = %s",
                 (count, cart["id"], dish["id"]))
    _changed(conn, cart["id"], cart["restaurant_id"])
    return _result(conn, catalogue, user_id, f"{dish['name']} is now x {count}.")


def remove_from_cart(conn: psycopg.Connection, catalogue: Catalogue, user_id: int,
                     dish_id: Any) -> dict:
    return update_cart_item(conn, catalogue, user_id, dish_id, 0)


def clear_cart(conn: psycopg.Connection, catalogue: Catalogue, user_id: int) -> dict:
    cart = _lock_open_cart(conn, user_id)
    conn.execute("delete from cart_items where cart_id = %s", (cart["id"],))
    conn.execute("delete from cart_invites where cart_id = %s", (cart["id"],))
    conn.execute("delete from cart_invite_events where cart_id = %s", (cart["id"],))
    _changed(conn, cart["id"], None)
    return _result(conn, catalogue, user_id, "The cart is now empty.")
