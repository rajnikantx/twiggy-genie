"""HTTP routes for the commerce API: search, menus, cart and orders.

Thin wrappers. Every rule (diet, allergens, closed restaurants, confirmation
ids, the second yes for big orders) lives in the commerce core, so these routes
and the MCP tools cannot disagree.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from twiggy.commerce import accounts, cart_invites, carts, groups, orders
from twiggy.commerce.catalogue import get_menu, search_restaurants
from twiggy.core.errors import ApiError
from twiggy.commerce.suggestions import suggest
from twiggy.api.deps import Caller, current_user, json_object, optional_user

router = APIRouter()

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


def _flag(value: Any, name: str) -> bool:
    """A yes/no value from a query string or a JSON body."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in _TRUE:
        return True
    if isinstance(value, str) and value.strip().lower() in _FALSE:
        return False
    raise ApiError(400, "INVALID_REQUEST", f"{name} must be true or false.", field=name)


def _first(source: Any, *names: str) -> Any:
    """The first of several accepted spellings of a field (dish_id, dishId, ...)."""
    for name in names:
        value = source.get(name)
        if value is not None:
            return value
    return None


def _profile(caller: Caller) -> dict:
    return caller.profile


def _speed(request: Request) -> float:
    return request.app.state.settings.simulator_speed


# --- catalogue ---------------------------------------------------------------

@router.get("/api/restaurants")
def restaurants(request: Request, caller: Caller = Depends(current_user)) -> dict:
    """Search. Filters: city, cuisine, query, veg_only, max_price, min_rating,
    max_eta_minutes, min_spice, max_spice, exclude_allergens (comma separated),
    include_closed, sort (rating | eta | price | distance), limit."""
    q = request.query_params
    exclude = [part for value in q.getlist("exclude_allergens") for part in value.split(",")
               if part.strip()]
    return search_restaurants(
        request.app.state.catalogue, _profile(caller),
        city=q.get("city"), cuisine=q.get("cuisine"), query=_first(q, "query", "q"),
        veg_only=_flag(_first(q, "veg_only", "veg"), "veg_only"),
        max_price=q.get("max_price"), min_rating=q.get("min_rating"),
        max_eta_minutes=_first(q, "max_eta_minutes", "max_eta"),
        min_spice=q.get("min_spice"), max_spice=q.get("max_spice"),
        exclude_allergens=exclude or None,
        include_closed=_flag(q.get("include_closed"), "include_closed"),
        sort=q.get("sort") or "rating", limit=q.get("limit"))


@router.get("/api/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, request: Request, caller: Caller = Depends(current_user)) -> dict:
    q = request.query_params
    return get_menu(
        request.app.state.catalogue, _profile(caller), restaurant_id,
        query=_first(q, "query", "q"), max_price=q.get("max_price"), max_spice=q.get("max_spice"),
        only_allowed=_flag(q.get("only_allowed"), "only_allowed"))


@router.get("/api/suggestions")
def suggestions(request: Request, caller: Caller = Depends(current_user)) -> dict:
    """Dishes for the time of day, weather and the user's usual order. Optional: meal, count."""
    q = request.query_params
    state = request.app.state
    with state.db.connection() as conn:
        usual = orders.usual_order(conn, state.catalogue, caller.id)
    return suggest(state.catalogue, caller.profile, meal=q.get("meal"), count=q.get("count"),
                   weather=state.weather.for_city(caller.profile.get("city")), usual=usual)


# --- group orders -------------------------------------------------------------

@router.get("/api/group")
def read_group(request: Request, caller: Caller = Depends(current_user)) -> dict:
    """The group order the caller is in, or the one that just closed."""
    state = request.app.state
    with state.db.connection() as conn:
        group = groups.view_group(conn, state.catalogue, caller.id)
        return {"group": group,
                "last": None if group else groups.last_closed(conn, caller.id)}


@router.post("/api/group", status_code=201)
def start_group(request: Request, caller: Caller = Depends(current_user),
                body: dict = Depends(json_object)) -> dict:
    """Body: {"restaurant_id": "R001"}. The caller becomes the host."""
    state = request.app.state
    state.limiter.check(f"group:{caller.id}", limit=20, window_seconds=600)
    with state.db.connection() as conn:
        return {"group": groups.create_group(
            conn, state.catalogue, caller.id, _first(body, "restaurant_id", "restaurantId"))}


@router.post("/api/group/join")
def join_group(request: Request, caller: Caller = Depends(current_user),
               body: dict = Depends(json_object)) -> dict:
    """Body: {"code": "ABC234"}. Wrong codes are limited, so codes cannot be guessed."""
    state = request.app.state
    state.limiter.check(f"group-join:{caller.id}", limit=10, window_seconds=600)
    with state.db.connection() as conn:
        return {"group": groups.join_group(conn, state.catalogue, caller.id, body.get("code"))}


@router.post("/api/group/leave")
def leave_group(request: Request, caller: Caller = Depends(current_user)) -> dict:
    with request.app.state.db.connection() as conn:
        return groups.leave_group(conn, caller.id)


@router.get("/api/group/menu")
def group_menu(request: Request, caller: Caller = Depends(current_user)) -> dict:
    """The group's restaurant menu, with each dish judged against the CALLER's profile."""
    state = request.app.state
    with state.db.connection() as conn:
        group = groups.view_group(conn, state.catalogue, caller.id)
        if group is None:
            raise ApiError(404, "NO_GROUP_ORDER", "You are not in a group order.")
        profile = accounts.get_profile(conn, caller.id)
    return get_menu(state.catalogue, profile, group["restaurant"]["id"])


@router.post("/api/group/items")
def add_group_item(request: Request, caller: Caller = Depends(current_user),
                   body: dict = Depends(json_object)) -> dict:
    state = request.app.state
    quantity = _first(body, "quantity", "qty")
    with state.db.connection() as conn:
        return {"group": groups.add_item(
            conn, state.catalogue, caller.id, _first(body, "dish_id", "dishId"),
            1 if quantity is None else quantity)}


@router.put("/api/group/items/{dish_id}")
def set_group_item(dish_id: str, request: Request, caller: Caller = Depends(current_user),
                   body: dict = Depends(json_object)) -> dict:
    """Change or remove (quantity 0) one of the caller's own dishes."""
    state = request.app.state
    with state.db.connection() as conn:
        return {"group": groups.set_item(conn, state.catalogue, caller.id, dish_id,
                                         _first(body, "quantity", "qty"))}


@router.post("/api/group/preview")
def preview_group(request: Request, caller: Caller = Depends(current_user)) -> dict:
    state = request.app.state
    with state.db.connection() as conn:
        return groups.preview_group(conn, state.catalogue, caller.id)


@router.post("/api/group/place", status_code=201)
def place_group(request: Request, caller: Caller = Depends(current_user),
                body: dict = Depends(json_object)) -> dict:
    """Body: {"confirmation_id": "...", "acknowledge_high_value": false}. Host only."""
    state = request.app.state
    with state.db.connection() as conn:
        return groups.place_group(
            conn, state.catalogue, caller.id, _first(body, "confirmation_id", "confirmationId"),
            acknowledge_high_value=body.get("acknowledge_high_value") is True,
            speed=_speed(request))


# --- cart --------------------------------------------------------------------

@router.get("/api/cart")
def read_cart(request: Request, caller: Caller = Depends(current_user)) -> dict:
    state = request.app.state
    with state.db.connection() as conn:
        return carts.view_cart(conn, state.catalogue, caller.id)


@router.post("/api/cart/items")
def add_item(request: Request, caller: Caller = Depends(current_user),
             body: dict = Depends(json_object)) -> dict:
    state = request.app.state
    quantity = _first(body, "quantity", "qty")
    with state.db.connection() as conn:
        return carts.add_to_cart(
            conn, state.catalogue, caller.id, _first(body, "dish_id", "dishId", "item_id"),
            1 if quantity is None else quantity,
            replace_cart=_flag(body.get("replace_cart"), "replace_cart"))


@router.put("/api/cart/items/{dish_id}")
@router.patch("/api/cart/items/{dish_id}")
def set_item(dish_id: str, request: Request, caller: Caller = Depends(current_user),
             body: dict = Depends(json_object)) -> dict:
    state = request.app.state
    with state.db.connection() as conn:
        return carts.update_cart_item(conn, state.catalogue, caller.id, dish_id,
                                      _first(body, "quantity", "qty"))


@router.delete("/api/cart/items/{dish_id}")
def remove_item(dish_id: str, request: Request, caller: Caller = Depends(current_user)) -> dict:
    state = request.app.state
    with state.db.connection() as conn:
        return carts.remove_from_cart(conn, state.catalogue, caller.id, dish_id)


@router.delete("/api/cart")
def empty_cart(request: Request, caller: Caller = Depends(current_user)) -> dict:
    state = request.app.state
    with state.db.connection() as conn:
        return carts.clear_cart(conn, state.catalogue, caller.id)


# --- shareable cart invites (unified group order) ----------------------------

@router.post("/api/cart/invite", status_code=201)
def create_cart_invite(request: Request, caller: Caller = Depends(current_user)) -> dict:
    """Create or rotate a 30-minute invite link for the caller's active cart."""
    state = request.app.state
    state.limiter.check(f"cart-invite:{caller.id}", limit=30, window_seconds=600)
    with state.db.connection() as conn:
        return cart_invites.create_invite(conn, state.catalogue, caller.id)


@router.delete("/api/cart/invite")
def revoke_cart_invite(request: Request, caller: Caller = Depends(current_user)) -> dict:
    """Stop sharing the caller's cart; keeps all items in the cart."""
    with request.app.state.db.connection() as conn:
        return cart_invites.revoke_invite(conn, caller.id)


@router.post("/api/cart/invite/read")
def read_cart_invite(request: Request, body: dict = Depends(json_object),
                     caller: Caller | None = Depends(optional_user)) -> dict:
    """Look up a shared cart invite by secret (works without signing in)."""
    state = request.app.state
    client_key = f"user:{caller.id}" if caller else f"ip:{request.client.host if request.client else 'unknown'}"
    state.limiter.check(f"cart-invite-read:{client_key}", limit=60, window_seconds=600)
    with state.db.connection() as conn:
        return cart_invites.read_invite(
            conn, state.catalogue, body.get("secret"),
            guest_user_id=caller.id if caller else None)


@router.post("/api/cart/invite/add")
def add_via_cart_invite(request: Request, body: dict = Depends(json_object),
                        caller: Caller | None = Depends(optional_user)) -> dict:
    """Add an eligible dish directly into the host's shared cart (no login needed)."""
    state = request.app.state
    client_key = f"user:{caller.id}" if caller else f"ip:{request.client.host if request.client else 'unknown'}"
    state.limiter.check(f"cart-invite-add:{client_key}", limit=40, window_seconds=600)
    with state.db.connection() as conn:
        return cart_invites.add_via_invite(
            conn, state.catalogue, body.get("secret"),
            _first(body, "dish_id", "dishId", "item_id"),
            quantity=_first(body, "quantity", "qty"),
            friend_name=_first(body, "name", "friend_name", "friendName"),
            guest_user_id=caller.id if caller else None,
            guest_user_name=caller.name if caller else None)


# --- orders ------------------------------------------------------------------

@router.post("/api/orders/preview")
def preview(request: Request, caller: Caller = Depends(current_user)) -> dict:
    state = request.app.state
    with state.db.connection() as conn:
        return orders.preview_order(conn, state.catalogue, caller.id)


@router.post("/api/orders", status_code=201)
def place(request: Request, caller: Caller = Depends(current_user),
          body: dict = Depends(json_object)) -> dict:
    """Body: {"confirmation_id": "...", "acknowledge_high_value": false}.

    The acknowledgement must be the JSON value true; the text "true" is not a yes.
    """
    state = request.app.state
    with state.db.connection() as conn:
        return orders.place_order(
            conn, state.catalogue, caller.id, _first(body, "confirmation_id", "confirmationId"),
            acknowledge_high_value=body.get("acknowledge_high_value") is True,
            speed=_speed(request))


@router.get("/api/orders")
def read_orders(request: Request, caller: Caller = Depends(current_user)) -> dict:
    with request.app.state.db.connection() as conn:
        return orders.list_orders(conn, caller.id, speed=_speed(request))


@router.get("/api/orders/latest")
def read_latest_order(request: Request, caller: Caller = Depends(current_user)) -> dict:
    with request.app.state.db.connection() as conn:
        return orders.track_order(conn, caller.id, speed=_speed(request))


@router.get("/api/orders/{order_id}")
def read_order(order_id: str, request: Request, caller: Caller = Depends(current_user)) -> dict:
    with request.app.state.db.connection() as conn:
        return orders.track_order(conn, caller.id, order_id, speed=_speed(request))


@router.post("/api/orders/{order_id}/cancel")
def cancel(order_id: str, request: Request, caller: Caller = Depends(current_user)) -> dict:
    with request.app.state.db.connection() as conn:
        return orders.cancel_order(conn, caller.id, order_id, speed=_speed(request))
