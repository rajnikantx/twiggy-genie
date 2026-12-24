"""Group orders: several people fill one order and the host places it.

Each line belongs to the member who added it and is checked against that
member's own diet and allergens. Only the host can preview and place; the food
goes to the host's address and counts against the host's budget. The same rule
as a normal order applies: an order is created only from a confirmation id
issued by a preview of exactly these lines, unexpired and unused.

A user is in at most one open group order at a time, so no call needs an id.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg

from twiggy.commerce import accounts, geo, guardrails, orders
from twiggy.commerce.carts import MAX_LINES, MAX_QUANTITY, parse_quantity
from twiggy.commerce.catalogue import Catalogue, get_dish, get_restaurant
from twiggy.core.errors import ApiError

MAX_MEMBERS = 8
CODE_LENGTH = 6
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O or 1/I to misread
RECENT_SECONDS = 900
_NOT_ADDED = "Nothing was added to the group order. Pick another dish."
_PREVIEW_AGAIN = "Preview the group order again and confirm it."


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


def _current(conn: psycopg.Connection, user_id: int, *, lock: bool = False) -> dict | None:
    """The open group order this user is in, if any."""
    return conn.execute(
        "select g.id, g.code, g.host_id, g.restaurant_id, g.status, g.confirmation_id "
        "from group_orders g join group_members m on m.group_id = g.id "
        "where m.user_id = %s and g.status = 'OPEN' order by g.created_at desc limit 1"
        + (" for update of g" if lock else ""), (user_id,)).fetchone()


def _require(conn: psycopg.Connection, user_id: int) -> dict:
    group = _current(conn, user_id, lock=True)
    if group is None:
        raise ApiError(404, "NO_GROUP_ORDER", "You are not in a group order. Start one or join with a code.")
    return group


def _changed(conn: psycopg.Connection, group: dict) -> None:
    """Any change makes an earlier preview useless: its confirmation is deleted."""
    if group["confirmation_id"]:
        # Deleting the snapshot cart removes the confirmation that points at it.
        conn.execute(
            "delete from carts where status = 'GROUP' and id in "
            "(select cart_id from confirmations where id = %s and used_at is null)",
            (group["confirmation_id"],))
    conn.execute("update group_orders set confirmation_id = null, updated_at = now() where id = %s",
                 (group["id"],))


def _load(conn: psycopg.Connection, catalogue: Catalogue, group: dict) -> dict:
    """Everything about the group as it is right now, judged against current profiles."""
    restaurant = catalogue.restaurants[group["restaurant_id"]]
    people = conn.execute(
        "select m.user_id, u.name from group_members m join users u on u.id = m.user_id "
        "where m.group_id = %s order by m.joined_at, m.user_id", (group["id"],)).fetchall()
    rows = conn.execute(
        "select user_id, dish_id, quantity, unit_price from group_items where group_id = %s "
        "order by added_at, dish_id", (group["id"],)).fetchall()
    members, blocks = [], []
    for number, person in enumerate(people, start=1):
        profile = accounts.get_profile(conn, person["user_id"])
        lines = []
        for row in rows:
            if row["user_id"] != person["user_id"]:
                continue
            dish = catalogue.dishes[row["dish_id"]]
            line_blocks = guardrails.check_dish(profile, dish, restaurant)
            blocks.extend(line_blocks)
            lines.append({"dish": dish, "quantity": row["quantity"],
                          "unit_price": row["unit_price"], "blocks": line_blocks})
        members.append({
            "user_id": person["user_id"], "name": person["name"] or f"Guest {number}",
            "is_host": person["user_id"] == group["host_id"], "profile": profile, "lines": lines,
            "subtotal": sum(line["quantity"] * line["unit_price"] for line in lines)})
    host = next(member for member in members if member["is_host"])
    total = sum(member["subtotal"] for member in members)
    eta = None
    if rows:
        travel = geo.travel_minutes(geo.distance_km(host["profile"], restaurant))
        eta = max(catalogue.dishes[row["dish_id"]]["prep_minutes"] for row in rows) + travel
    digest = "|".join([restaurant["id"], *sorted(
        f"{row['user_id']}:{row['dish_id']}x{row['quantity']}@{row['unit_price']}" for row in rows)])
    return {
        "group": group, "restaurant": restaurant, "members": members, "host": host, "rows": rows,
        "total": total, "eta_minutes": eta, "blocks": blocks,
        "fingerprint": hashlib.sha256(digest.encode()).hexdigest(),
        "ack_reasons": guardrails.acknowledgement_reasons(total, host["profile"]) if rows else [],
    }


def _view(state: dict, viewer_id: int) -> dict:
    group, restaurant, host = state["group"], state["restaurant"], state["host"]
    is_host = viewer_id == group["host_id"]
    warnings = [reason.message for reason in state["ack_reasons"]]
    members = []
    for member in state["members"]:
        items = []
        for line in member["lines"]:
            dish = line["dish"]
            items.append({
                "dish_id": dish["id"], "name": dish["name"], "quantity": line["quantity"],
                "unit_price": line["unit_price"],
                "line_total": line["quantity"] * line["unit_price"], "veg_type": dish["veg_type"],
                "allowed": not line["blocks"],
                "blocked_reasons": [block.to_dict() for block in line["blocks"]]})
            if line["blocks"]:
                warnings.append(f"{member['name']}'s {dish['name']} can no longer be ordered. "
                                "It must be removed before the order can be placed.")
        members.append({"name": member["name"], "is_host": member["is_host"],
                        "is_you": member["user_id"] == viewer_id, "items": items,
                        "subtotal": member["subtotal"]})
    return {
        "group_id": group["id"], "code": group["code"], "status": group["status"],
        "is_host": is_host, "host_name": host["name"],
        "restaurant": {"id": restaurant["id"], "name": restaurant["name"], "city": restaurant["city"],
                       "cuisine": restaurant["cuisine"], "is_open": restaurant["is_open"]},
        "members": members, "member_count": len(members), "max_members": MAX_MEMBERS,
        "item_count": sum(row["quantity"] for row in state["rows"]),
        "total": state["total"], "currency": "INR", "eta_minutes": state["eta_minutes"],
        # The street address is the host's: only the host sees it.
        "deliver_to": {"address": (host["profile"].get("address") or None) if is_host else None,
                       "city": host["profile"].get("city")},
        "can_order": is_host and bool(state["rows"]) and not state["blocks"],
        "requires_acknowledgement": bool(state["ack_reasons"]),
        "acknowledgement_reasons": [reason.to_dict() for reason in state["ack_reasons"]],
        "warnings": warnings,
    }


def view_group(conn: psycopg.Connection, catalogue: Catalogue, user_id: int) -> dict | None:
    group = _current(conn, user_id)
    return _view(_load(conn, catalogue, group), user_id) if group else None


def last_closed(conn: psycopg.Connection, user_id: int, *, now: datetime | None = None) -> dict | None:
    """A group order of this user's that was placed or cancelled a short while ago."""
    row = conn.execute(
        "select g.status, g.restaurant_id, g.updated_at, u.name as host_name, "
        "g.host_id = %s as was_host from group_orders g "
        "join group_members m on m.group_id = g.id join users u on u.id = g.host_id "
        "where m.user_id = %s and g.status <> 'OPEN' order by g.updated_at desc limit 1",
        (user_id, user_id)).fetchone()
    if row is None or (_now(now) - row["updated_at"]).total_seconds() > RECENT_SECONDS:
        return None
    return {"status": row["status"], "host_name": row["host_name"] or "The host",
            "was_host": row["was_host"]}


# --- starting, joining, leaving -------------------------------------------------

def create_group(conn: psycopg.Connection, catalogue: Catalogue, user_id: int,
                 restaurant_id: Any) -> dict:
    if _current(conn, user_id) is not None:
        raise ApiError(409, "GROUP_ALREADY_OPEN",
                       "You are already in a group order. Leave it before starting another.")
    restaurant = get_restaurant(catalogue, restaurant_id)
    if not restaurant["is_open"]:
        raise ApiError(409, "RESTAURANT_CLOSED",
                       f"{restaurant['name']} is closed and is not taking orders.")
    group_id = "grp_" + secrets.token_hex(8)
    for _ in range(5):   # a code that is already in use is simply drawn again
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(CODE_LENGTH))
        made = conn.execute(
            "insert into group_orders (id, code, host_id, restaurant_id) values (%s, %s, %s, %s) "
            "on conflict (code) do nothing returning id",
            (group_id, code, user_id, restaurant["id"])).fetchone()
        if made:
            break
    else:
        raise ApiError(503, "TRY_AGAIN", "Could not start a group order just now. Please try again.")
    conn.execute("insert into group_members (group_id, user_id) values (%s, %s)", (group_id, user_id))
    return _view(_load(conn, catalogue, _current(conn, user_id)), user_id)


def join_group(conn: psycopg.Connection, catalogue: Catalogue, user_id: int, code: Any) -> dict:
    if not isinstance(code, str) or not code.strip():
        raise ApiError(400, "INVALID_REQUEST", "Enter the group order code.", field="code")
    code = code.strip().upper().replace(" ", "")[:20]
    mine = _current(conn, user_id)
    if mine is not None:
        if mine["code"] == code:
            return _view(_load(conn, catalogue, mine), user_id)
        raise ApiError(409, "GROUP_ALREADY_OPEN",
                       "You are already in a group order. Leave it before joining another.")
    group = conn.execute(
        "select id, code, host_id, restaurant_id, status, confirmation_id from group_orders "
        "where code = %s and status = 'OPEN' for update", (code,)).fetchone()
    if group is None:
        raise ApiError(404, "GROUP_NOT_FOUND", "No open group order has that code.", field="code")
    count = conn.execute("select count(*) as n from group_members where group_id = %s",
                         (group["id"],)).fetchone()["n"]
    if count >= MAX_MEMBERS:
        raise ApiError(409, "GROUP_FULL", f"That group order already has {MAX_MEMBERS} people.")
    conn.execute("insert into group_members (group_id, user_id) values (%s, %s)", (group["id"], user_id))
    _changed(conn, group)
    return _view(_load(conn, catalogue, group), user_id)


def leave_group(conn: psycopg.Connection, user_id: int) -> dict:
    """A member leaves with their dishes. The host leaving cancels the group order."""
    group = _require(conn, user_id)
    _changed(conn, group)
    if group["host_id"] == user_id:
        conn.execute("update group_orders set status = 'CANCELLED', updated_at = now() where id = %s",
                     (group["id"],))
        return {"left": True, "cancelled": True,
                "message": "Group order cancelled. Nothing was ordered."}
    conn.execute("delete from group_members where group_id = %s and user_id = %s",
                 (group["id"], user_id))
    return {"left": True, "cancelled": False,
            "message": "You left the group order and your dishes were removed."}


# --- each member's own dishes ---------------------------------------------------

def _check_room(conn: psycopg.Connection, group: dict, user_id: int, dish_id: str,
                quantity: int) -> None:
    """One dish may total at most 50 across the group, like a normal cart line."""
    others = conn.execute(
        "select coalesce(sum(quantity), 0) as n from group_items "
        "where group_id = %s and dish_id = %s and user_id <> %s",
        (group["id"], dish_id, user_id)).fetchone()["n"]
    if others + quantity > MAX_QUANTITY:
        raise ApiError(409, "QUANTITY_TOO_HIGH",
                       f"The group can order at most {MAX_QUANTITY} of one dish.")


def add_item(conn: psycopg.Connection, catalogue: Catalogue, user_id: int, dish_id: Any,
             quantity: Any = 1) -> dict:
    group = _require(conn, user_id)
    dish = get_dish(catalogue, dish_id)
    restaurant = catalogue.restaurants[group["restaurant_id"]]
    if dish["restaurant_id"] != restaurant["id"]:
        raise ApiError(409, "GROUP_OTHER_RESTAURANT",
                       f"This group order is from {restaurant['name']}. Pick a dish from its menu.")
    amount = parse_quantity(quantity)
    blocks = guardrails.check_dish(accounts.get_profile(conn, user_id), dish, restaurant)
    if blocks:   # judged against the member who is adding it, never against the host
        raise guardrails.violation_error(blocks, advice=_NOT_ADDED)
    mine = conn.execute(
        "select quantity from group_items where group_id = %s and user_id = %s and dish_id = %s",
        (group["id"], user_id, dish["id"])).fetchone()
    new_quantity = (mine["quantity"] if mine else 0) + amount
    if new_quantity > MAX_QUANTITY:
        raise ApiError(409, "QUANTITY_TOO_HIGH", f"You can order at most {MAX_QUANTITY} of one dish.")
    _check_room(conn, group, user_id, dish["id"], new_quantity)
    if mine is None:
        lines = conn.execute("select count(*) as n from group_items where group_id = %s",
                             (group["id"],)).fetchone()["n"]
        if lines >= MAX_LINES:
            raise ApiError(409, "CART_FULL", f"A group order holds at most {MAX_LINES} lines.")
    conn.execute(
        "insert into group_items (group_id, user_id, dish_id, quantity, unit_price) "
        "values (%s, %s, %s, %s, %s) on conflict (group_id, user_id, dish_id) "
        "do update set quantity = excluded.quantity",
        (group["id"], user_id, dish["id"], new_quantity, dish["price"]))
    _changed(conn, group)
    return _view(_load(conn, catalogue, group), user_id)


def set_item(conn: psycopg.Connection, catalogue: Catalogue, user_id: int, dish_id: Any,
             quantity: Any) -> dict:
    """Change or remove (quantity 0) one of the caller's OWN lines."""
    group = _require(conn, user_id)
    dish = get_dish(catalogue, dish_id)
    amount = parse_quantity(quantity, allow_zero=True)
    mine = conn.execute(
        "select quantity from group_items where group_id = %s and user_id = %s and dish_id = %s",
        (group["id"], user_id, dish["id"])).fetchone()
    if mine is None:
        raise ApiError(404, "NOT_IN_GROUP_ORDER",
                       f"You have not added {dish['name']} to this group order.")
    if amount == 0:
        conn.execute("delete from group_items where group_id = %s and user_id = %s and dish_id = %s",
                     (group["id"], user_id, dish["id"]))
    else:
        if amount > mine["quantity"]:   # asking for more is checked like adding
            restaurant = catalogue.restaurants[group["restaurant_id"]]
            blocks = guardrails.check_dish(accounts.get_profile(conn, user_id), dish, restaurant)
            if blocks:
                raise guardrails.violation_error(blocks, advice="The quantity was not changed.")
        _check_room(conn, group, user_id, dish["id"], amount)
        conn.execute("update group_items set quantity = %s where group_id = %s and user_id = %s "
                     "and dish_id = %s", (amount, group["id"], user_id, dish["id"]))
    _changed(conn, group)
    return _view(_load(conn, catalogue, group), user_id)


# --- the host previews and places -------------------------------------------------

def _host_only(group: dict, user_id: int) -> None:
    if group["host_id"] != user_id:
        raise ApiError(403, "GROUP_HOST_ONLY",
                       "Only the person who started the group order can review and place it.")


def _by_dish(state: dict) -> list[tuple[str, int, int]]:
    """(dish id, total quantity, unit price), one row per dish, in the order first added."""
    totals: dict[str, list[int]] = {}
    for row in state["rows"]:
        entry = totals.setdefault(row["dish_id"], [0, row["unit_price"]])
        entry[0] += row["quantity"]
    return [(dish_id, quantity, price) for dish_id, (quantity, price) in totals.items()]


def preview_group(conn: psycopg.Connection, catalogue: Catalogue, user_id: int, *,
                  now: datetime | None = None) -> dict:
    """Check every line and issue a confirmation id for exactly these lines."""
    now = _now(now)
    group = _require(conn, user_id)
    _host_only(group, user_id)
    state = _load(conn, catalogue, group)
    if not state["rows"]:
        raise ApiError(409, "CART_EMPTY", "Nobody has added a dish yet, so there is nothing to order.")
    if state["blocks"]:
        raise guardrails.violation_error(
            state["blocks"],
            advice="No confirmation id was issued. The blocked dish must be removed first.")
    _changed(conn, group)   # an earlier preview stops counting
    # A snapshot cart: never anyone's open cart, it only carries the confirmation.
    cart_id = conn.execute(
        "insert into carts (user_id, restaurant_id, status) values (%s, %s, 'GROUP') returning id",
        (user_id, state["restaurant"]["id"])).fetchone()["id"]
    with conn.cursor() as cur:
        cur.executemany(
            "insert into cart_items (cart_id, dish_id, quantity, unit_price) values (%s, %s, %s, %s)",
            [(cart_id, dish_id, quantity, price) for dish_id, quantity, price in _by_dish(state)])
    confirmation_id = "cnf_" + secrets.token_urlsafe(18)
    expires_at = now + timedelta(seconds=orders.CONFIRMATION_TTL_SECONDS)
    conn.execute(
        "insert into confirmations (id, user_id, cart_id, cart_version, cart_hash, total, "
        "requires_ack, created_at, expires_at) values (%s, %s, %s, 0, %s, %s, %s, %s, %s)",
        (confirmation_id, user_id, cart_id, state["fingerprint"], state["total"],
         bool(state["ack_reasons"]), now, expires_at))
    conn.execute("update group_orders set confirmation_id = %s where id = %s",
                 (confirmation_id, group["id"]))
    group = {**group, "confirmation_id": confirmation_id}
    return {"confirmation_id": confirmation_id, "expires_at": expires_at.isoformat(),
            "expires_in_seconds": orders.CONFIRMATION_TTL_SECONDS,
            "group": _view({**state, "group": group}, user_id)}


def place_group(conn: psycopg.Connection, catalogue: Catalogue, user_id: int,
                confirmation_id: Any, *, acknowledge_high_value: bool = False,
                now: datetime | None = None, speed: float = 1.0) -> dict:
    """Turn the previewed group order into one order for the host."""
    now = _now(now)
    if (not isinstance(confirmation_id, str) or not confirmation_id.strip()
            or len(confirmation_id) > orders.MAX_ID_LENGTH):
        raise ApiError(400, "CONFIRMATION_INVALID",
                       "Placing a group order needs the confirmation id from its preview. "
                       + _PREVIEW_AGAIN)
    confirmation_id = confirmation_id.strip()
    group = _require(conn, user_id)
    _host_only(group, user_id)
    # The gate, exactly as for a normal order: claimed only if it is this user's,
    # unused and unexpired. Any refusal below rolls the claim back.
    claimed = conn.execute(
        "update confirmations set used_at = %s "
        "where id = %s and user_id = %s and used_at is null and expires_at > %s "
        "returning cart_hash", (now, confirmation_id, user_id, now)).fetchone()
    if claimed is None:
        raise orders._why_not_usable(conn, user_id, confirmation_id, now)
    state = _load(conn, catalogue, group)
    if group["confirmation_id"] != confirmation_id or state["fingerprint"] != claimed["cart_hash"]:
        raise ApiError(409, "CART_CHANGED",
                       "The group order changed after that preview. No order was placed. "
                       + _PREVIEW_AGAIN)
    if state["blocks"]:   # a profile changed, or the restaurant closed
        raise guardrails.violation_error(
            state["blocks"], advice="No order was placed. The blocked dish must be removed first.")
    if state["ack_reasons"] and acknowledge_high_value is not True:
        raise ApiError(
            409, "ACK_REQUIRED",
            " ".join(reason.message for reason in state["ack_reasons"])
            + " No order was placed. Confirm once more to place it anyway.",
            details={"reasons": [reason.to_dict() for reason in state["ack_reasons"]],
                     "total": state["total"]})

    order_id = "ord_" + secrets.token_hex(8)
    restaurant, profile = state["restaurant"], state["host"]["profile"]
    conn.execute(
        "insert into orders (id, user_id, restaurant_id, restaurant_name, total, address, city, "
        "eta_minutes, confirmation_id, placed_at) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (order_id, user_id, restaurant["id"], restaurant["name"], state["total"],
         profile.get("address") or "", profile.get("city"), state["eta_minutes"],
         confirmation_id, now))
    with conn.cursor() as cur:
        cur.executemany(
            "insert into order_items (order_id, dish_id, name, quantity, unit_price) "
            "values (%s, %s, %s, %s, %s)",
            [(order_id, dish_id, catalogue.dishes[dish_id]["name"], quantity, price)
             for dish_id, quantity, price in _by_dish(state)])
    conn.execute("update group_orders set status = 'ORDERED', order_id = %s, updated_at = %s "
                 "where id = %s", (order_id, now, group["id"]))
    return {**orders.track_order(conn, user_id, order_id, now=now, speed=speed),
            "message": "Group order placed.",
            "shares": [{"name": member["name"], "subtotal": member["subtotal"]}
                       for member in state["members"]]}
