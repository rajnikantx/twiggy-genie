"""Unified Cart + Shareable Group Order Invite Links (/api/cart/invite*)."""
from __future__ import annotations

from tests.conftest import bearer


def token_for(client, **profile) -> dict:
    body = {"diet": "veg", "allergens": [], "city": "Bengaluru", **profile}
    return bearer(client.post("/api/eval/token", json=body).json()["token"])


def test_empty_cart_cannot_create_invite(client):
    host = token_for(client)
    res = client.post("/api/cart/invite", headers=host)
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "CART_EMPTY"


def test_host_shares_cart_and_unauthenticated_friend_adds_directly_into_host_cart(client):
    host = token_for(client, diet="veg", allergens=["peanut"], budget=1000)

    # Host adds a veg dish from R001 (D0001 is veg at R001).
    added = client.post("/api/cart/items", headers=host, json={"dish_id": "D0001"})
    assert added.status_code == 200
    assert added.json()["group_active"] is False

    # Host creates a share link.
    inv = client.post("/api/cart/invite", headers=host)
    assert inv.status_code == 201
    secret = inv.json()["secret"]
    assert len(secret) == 64

    # Host's cart now reports group_active=True.
    cart = client.get("/api/cart", headers=host).json()
    assert cart["group_active"] is True
    initial_count = cart["item_count"]

    # Unauthenticated friend reads the invite (no Authorization header!).
    view = client.post("/api/cart/invite/read", json={"secret": secret})
    assert view.status_code == 200
    payload = view.json()
    assert payload["restaurant"]["id"] == cart["restaurant"]["id"]
    assert payload["remaining_budget"] == 1000 - cart["total"]
    assert len(payload["items"]) > 0
    # Every returned dish must be veg and peanut-free (host's limits still apply).
    assert all(item["veg_type"] == "veg" and "peanut" not in item["allergens"] for item in payload["items"])

    # Unauthenticated friend adds a dish directly into host's cart.
    pick = payload["items"][0]
    friend_add = client.post("/api/cart/invite/add", json={"secret": secret, "dish_id": pick["dish_id"]})
    assert friend_add.status_code == 200
    assert friend_add.json()["added"] is True

    # Host's cart immediately reflects the friend's added dish!
    updated = client.get("/api/cart", headers=host).json()
    assert updated["item_count"] == initial_count + 1
    assert any(item["dish_id"] == pick["dish_id"] for item in updated["items"])

    # Guardrail: friend cannot add a non-veg dish (D0002 at R001) to a veg host's cart.
    blocked = client.post("/api/cart/invite/add", json={"secret": secret, "dish_id": "D0002"})
    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "DIET_VIOLATION"

    # Guardrail: rotating the link invalidates the old secret.
    rotated = client.post("/api/cart/invite", headers=host)
    assert rotated.status_code == 201
    new_secret = rotated.json()["secret"]
    assert new_secret != secret
    assert client.post("/api/cart/invite/read", json={"secret": secret}).status_code == 404
    assert client.post("/api/cart/invite/read", json={"secret": new_secret}).status_code == 200

    # Revoking stops sharing while keeping all items in host's cart.
    revoked = client.delete("/api/cart/invite", headers=host)
    assert revoked.status_code == 200 and revoked.json()["group_active"] is False
    after_revoke = client.get("/api/cart", headers=host).json()
    assert after_revoke["group_active"] is False
    assert after_revoke["item_count"] == initial_count + 1
    assert client.post("/api/cart/invite/read", json={"secret": new_secret}).status_code == 404


def test_placing_order_or_clearing_cart_revokes_active_invite(client):
    host = token_for(client, diet="nonveg")
    client.post("/api/cart/items", headers=host, json={"dish_id": "D0001"})
    secret = client.post("/api/cart/invite", headers=host).json()["secret"]

    # Clearing cart invalidates invite.
    client.delete("/api/cart", headers=host)
    assert client.post("/api/cart/invite/read", json={"secret": secret}).status_code == 404

    # Re-add, create invite, preview & place order -> invite is revoked automatically.
    client.post("/api/cart/items", headers=host, json={"dish_id": "D0001"})
    secret2 = client.post("/api/cart/invite", headers=host).json()["secret"]
    preview = client.post("/api/orders/preview", headers=host).json()
    placed = client.post("/api/orders", headers=host,
                         json={"confirmation_id": preview["confirmation_id"]})
    assert placed.status_code == 201
    assert client.post("/api/cart/invite/read", json={"secret": secret2}).status_code == 404
