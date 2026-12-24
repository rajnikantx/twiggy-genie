"""Chat history, weather-based suggestions and group orders."""
from __future__ import annotations

import pytest

from tests.app.test_genie import calls, genie, orders, say  # noqa: F401  (genie is a fixture)
from tests.app.test_web import token_for
from twiggy.api.chat import TITLE_CHARS, _title
from twiggy.commerce.suggestions import WEATHER_PICKS, WEATHER_WHY
from twiggy.commerce.weather import Weather, classify

# --- chat history -----------------------------------------------------------------


def test_a_chat_is_listed_by_its_first_message_newest_first(genie, db):
    chat = genie(say("Hello!"), say("Sure."), say("Again."))
    assert chat.client.get("/api/chats", headers=chat.headers).json() == {"chats": []}
    chat.send("hi")
    first = chat.conversation_id
    chat.send("thanks")                                   # same chat: the title does not change
    chat.conversation_id = None
    chat.send("which restaurants are open?")
    listed = chat.client.get("/api/chats", headers=chat.headers).json()["chats"]
    assert [c["title"] for c in listed] == ["which restaurants are open?", "hi"]
    assert listed[1]["conversation_id"] == first and listed[0]["updated_at"] >= listed[1]["updated_at"]


def test_a_past_chat_can_be_reopened_with_its_messages_and_a_waiting_order(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added."))
    assert chat.send("a masala dosa please")["kind"] == "preview"
    saved = chat.client.get(f"/api/chat/{chat.conversation_id}", headers=chat.headers).json()
    assert saved["title"] == "a masala dosa please" and saved["awaiting_confirmation"] is True
    assert [m["role"] for m in saved["messages"]] == ["user", "assistant"]
    # Coming back and saying yes still places exactly this order.
    assert chat.send("yes")["kind"] == "order" and len(orders(db)) == 1
    again = chat.client.get(f"/api/chat/{chat.conversation_id}", headers=chat.headers).json()
    assert again["awaiting_confirmation"] is False and len(again["messages"]) == 4


def test_chats_belong_to_one_user_and_can_be_deleted_only_by_them(genie, db):
    chat = genie(say("Hello!"))
    chat.send("hi")
    other = token_for(chat.client)
    assert chat.client.get("/api/chats", headers=other).json() == {"chats": []}
    assert chat.client.get(f"/api/chat/{chat.conversation_id}", headers=other).status_code == 404
    assert chat.client.delete(f"/api/chat/{chat.conversation_id}", headers=other).status_code == 404
    assert chat.client.get("/api/chats").status_code == 401
    gone = chat.client.delete(f"/api/chat/{chat.conversation_id}", headers=chat.headers)
    assert gone.status_code == 200 and gone.json()["deleted"] is True
    assert chat.client.get("/api/chats", headers=chat.headers).json() == {"chats": []}
    assert chat.client.get(f"/api/chat/{chat.conversation_id}", headers=chat.headers).status_code == 404


def test_a_long_first_message_becomes_a_short_one_line_title():
    title = _title("something   spicy\nunder 300 " * 12)
    assert len(title) == TITLE_CHARS and title.endswith("…") and "\n" not in title
    assert _title("  a dosa  ") == "a dosa"


# --- weather ------------------------------------------------------------------------

@pytest.mark.parametrize("temperature, rain, code, expected", [
    (24, 2.0, 0, "rainy"), (38, 0.4, 0, "rainy"), (25, 0, 61, "rainy"), (25, 0, 95, "rainy"),
    (36, 0, 0, "hot"), (32, 0, 1, "hot"), (12, 0, 3, "cold"), (18, 0, 0, "cold"),
    (26, 0, 2, "pleasant"),
])
def test_weather_is_sorted_into_four_kinds_and_rain_wins(temperature, rain, code, expected):
    assert classify(temperature, rain, code) == expected


def fixed_weather(temperature, rain=0.0, code=0, counter=None):
    def fetch(lat, lng):
        if counter is not None:
            counter.append((lat, lng))
        return {"temperature_c": temperature, "precipitation_mm": rain, "code": code}
    return Weather(fetch=fetch)


def test_weather_is_looked_up_once_per_city_and_failures_are_quiet():
    seen = []
    weather = fixed_weather(35.6, counter=seen)
    first = weather.for_city("Pune")
    assert first == {"condition": "hot", "temperature_c": 36, "city": "Pune",
                     "summary": "It's hot in Pune (36°C)"}
    assert weather.for_city("Pune") == first and len(seen) == 1         # cached
    assert weather.for_city("Atlantis") is None and len(seen) == 1      # not a Twiggy city

    def broken(lat, lng):
        raise TimeoutError("slow")
    assert Weather(fetch=broken).for_city("Pune") is None
    assert Weather().for_city("Pune") is None                           # switched off


@pytest.mark.parametrize("condition, temperature, rain", [("rainy", 24, 3.0), ("hot", 37, 0),
                                                           ("cold", 11, 0)])
def test_suggestions_follow_the_weather_and_still_respect_the_profile(client, condition,
                                                                      temperature, rain):
    client.app.state.weather = fixed_weather(temperature, rain)
    headers = token_for(client, diet="veg", allergens=["peanut"])
    data = client.get("/api/suggestions?meal=dinner&count=4", headers=headers).json()
    assert data["weather"]["condition"] == condition and data["weather"]["city"] == "Bengaluru"
    cuisines, filters = WEATHER_PICKS[condition]
    for_weather = [p for p in data["suggestions"] if p["why"] == WEATHER_WHY[condition]]
    assert 1 <= len(for_weather) <= 2 and len(data["suggestions"]) <= 4
    for pick in for_weather:
        assert pick["cuisine"] in cuisines
        assert pick["spice_level"] >= filters.get("min_spice", 0)
        assert pick["spice_level"] <= filters.get("max_spice", 5)
    assert all(p["veg_type"] == "veg" and "peanut" not in p["allergens"] for p in data["suggestions"])
    assert len({p["restaurant_id"] for p in data["suggestions"]}) == len(data["suggestions"])


def test_without_weather_suggestions_are_the_time_of_day_ones(client):
    headers = token_for(client)
    plain = client.get("/api/suggestions?meal=lunch", headers=headers).json()
    assert plain["weather"] is None and plain["suggestions"]
    assert all(p["why"] == "Popular for lunch" for p in plain["suggestions"])
    client.app.state.weather = fixed_weather(26)                        # pleasant changes nothing
    mild = client.get("/api/suggestions?meal=lunch", headers=headers).json()
    assert mild["weather"]["condition"] == "pleasant"
    assert [p["id"] for p in mild["suggestions"]] == [p["id"] for p in plain["suggestions"]]


def test_an_open_request_mentions_the_weather(genie, db):
    chat = genie()
    chat.client.app.state.weather = fixed_weather(23, rain=4.0)
    reply = chat.send("I'm hungry")
    assert reply["kind"] == "question" and chat.script.seen == []
    assert reply["reply"].startswith("It's raining in Bengaluru (23°C), and it's time for ")


def test_a_request_answered_with_suggestions_only_is_sent_back_to_add_a_dish(genie, db):
    # From a real run: "get me a light jain lunch" got "Try Idli Sambar... I can add it".
    chat = genie(calls(("get_suggestions", {})), say("Try Idli Sambar. I can add it."),
                 calls(("add_to_cart", {"dish_id": "D0005"})), say("Added Idli Sambar."))
    reply = chat.send("get me a light lunch")
    assert reply["kind"] == "preview" and not chat.cart()["is_empty"]


def test_asking_only_for_ideas_gets_ideas_and_an_empty_cart(genie, db):
    chat = genie(calls(("get_suggestions", {})), say("Try Idli Sambar or Medu Vada."))
    reply = chat.send("suggest something for lunch")
    assert reply["kind"] == "message" and len(chat.script.seen) == 2 and chat.cart()["is_empty"]


# --- group orders -------------------------------------------------------------------

def start(client, host, restaurant="R001"):
    made = client.post("/api/group", headers=host, json={"restaurant_id": restaurant})
    assert made.status_code == 201, made.text
    return made.json()["group"]


def join(client, guest, code):
    joined = client.post("/api/group/join", headers=guest, json={"code": code})
    assert joined.status_code == 200, joined.text
    return joined.json()["group"]


def add(client, who, dish, quantity=1):
    return client.post("/api/group/items", headers=who, json={"dish_id": dish, "quantity": quantity})


def test_a_group_order_from_start_to_one_placed_order(client, db):
    host, guest = token_for(client), token_for(client, diet="veg")
    group = start(client, host)
    assert group["is_host"] and len(group["code"]) == 6 and group["can_order"] is False
    assert join(client, guest, group["code"].lower())["is_host"] is False      # codes ignore case
    assert add(client, host, "D0002", 2).status_code == 200                     # chicken, host
    seen = add(client, guest, "D0005").json()["group"]                          # idli, guest
    assert seen["total"] == 2 * 286 + 286 and seen["member_count"] == 2
    assert seen["deliver_to"]["address"] is None                 # the guest never sees the address
    assert [m["is_you"] for m in seen["members"]] == [False, True]

    preview = client.post("/api/group/preview", headers=host)
    assert preview.status_code == 200, preview.text
    placed = client.post("/api/group/place", headers=host, json={
        "confirmation_id": preview.json()["confirmation_id"], "acknowledge_high_value": True})
    assert placed.status_code == 201, placed.text
    order = placed.json()
    assert order["status"] == "PLACED" and order["total"] == 858
    assert sorted(s["subtotal"] for s in order["shares"]) == [286, 572]
    rows = orders(db)
    assert sorted((r["dish_id"], r["quantity"]) for r in rows) == [("D0002", 2), ("D0005", 1)]
    assert len({r["id"] for r in rows}) == 1                                    # exactly one order
    # It is the host's order, the group is closed, and nobody's own cart was touched.
    assert client.get("/api/orders", headers=host).json()["orders"][0]["order_id"] == order["order_id"]
    assert client.get("/api/orders", headers=guest).json()["orders"] == []
    assert client.get("/api/group", headers=host).json()["group"] is None
    assert client.get("/api/group", headers=guest).json()["last"]["status"] == "ORDERED"
    assert client.get("/api/cart", headers=host).json()["is_empty"]


def test_each_member_is_checked_against_their_own_diet_and_allergens(client, db):
    host = token_for(client)
    veg = token_for(client, diet="veg", allergens=["peanut"])
    code = start(client, host)["code"]
    join(client, veg, code)
    for dish in ("D0002", "D0010"):                  # chicken; lemon rice with peanut
        refused = add(client, veg, dish)
        assert refused.status_code >= 400 and "error" in refused.json(), dish
    assert add(client, host, "D0010").status_code == 200       # fine for the host
    group = client.get("/api/group", headers=veg).json()["group"]
    assert [len(m["items"]) for m in group["members"]] == [1, 0]
    # The menu a member picks from is judged against that member too.
    menu = client.get("/api/group/menu", headers=veg).json()["dishes"]
    allowed = {d["id"] for d in menu if d["allowed"]}
    assert "D0005" in allowed and not {"D0002", "D0010"} & allowed


def test_only_the_host_can_preview_and_place_and_members_edit_only_their_own(client, db):
    host, guest = token_for(client), token_for(client)
    code = start(client, host)["code"]
    join(client, guest, code)
    add(client, host, "D0001")
    add(client, guest, "D0005")
    refused = client.post("/api/group/preview", headers=guest)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "GROUP_HOST_ONLY"
    confirmation = client.post("/api/group/preview", headers=host).json()["confirmation_id"]
    stolen = client.post("/api/group/place", headers=guest, json={"confirmation_id": confirmation})
    assert stolen.status_code == 403 and orders(db) == []
    # A guest cannot change the host's dish.
    other = client.put("/api/group/items/D0001", headers=guest, json={"quantity": 0})
    assert other.status_code == 404 and other.json()["error"]["code"] == "NOT_IN_GROUP_ORDER"


def test_any_change_after_the_preview_makes_its_confirmation_useless(client, db):
    host, guest = token_for(client), token_for(client)
    code = start(client, host)["code"]
    add(client, host, "D0001")
    confirmation = client.post("/api/group/preview", headers=host).json()["confirmation_id"]
    join(client, guest, code)
    add(client, guest, "D0005")                                  # the order is now different
    late = client.post("/api/group/place", headers=host, json={
        "confirmation_id": confirmation, "acknowledge_high_value": True})
    assert late.status_code >= 400 and orders(db) == []
    # A fresh preview works, and each confirmation places at most one order.
    fresh = client.post("/api/group/preview", headers=host).json()["confirmation_id"]
    body = {"confirmation_id": fresh, "acknowledge_high_value": True}
    assert client.post("/api/group/place", headers=host, json=body).status_code == 201
    assert client.post("/api/group/place", headers=host, json=body).status_code >= 400
    assert len({r["id"] for r in orders(db)}) == 1


def test_a_group_order_needs_a_confirmation_id_and_a_second_yes_over_budget(client, db):
    host = token_for(client, budget=300)
    start(client, host)
    add(client, host, "D0001", 2)                                # 686, over the 300 budget
    for bad in ({}, {"confirmation_id": ""}, {"confirmation_id": "cnf_made_up"}):
        assert client.post("/api/group/place", headers=host, json=bad).status_code >= 400
    preview = client.post("/api/group/preview", headers=host).json()
    assert preview["group"]["requires_acknowledgement"] is True
    once = client.post("/api/group/place", headers=host,
                       json={"confirmation_id": preview["confirmation_id"]})
    assert once.status_code == 409 and once.json()["error"]["code"] == "ACK_REQUIRED"
    assert orders(db) == []
    twice = client.post("/api/group/place", headers=host, json={
        "confirmation_id": preview["confirmation_id"], "acknowledge_high_value": True})
    assert twice.status_code == 201 and len(orders(db)) == 1


def test_group_rules_one_restaurant_one_group_closed_places_and_bad_codes(client, db):
    host, guest = token_for(client), token_for(client)
    closed = client.post("/api/group", headers=host, json={"restaurant_id": "R013"})
    assert closed.status_code == 409 and closed.json()["error"]["code"] == "RESTAURANT_CLOSED"
    code = start(client, host)["code"]
    again = client.post("/api/group", headers=host, json={"restaurant_id": "R007"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "GROUP_ALREADY_OPEN"
    wrong = client.post("/api/group/join", headers=guest, json={"code": "ZZZZZZ"})
    assert wrong.status_code == 404 and wrong.json()["error"]["code"] == "GROUP_NOT_FOUND"
    join(client, guest, code)
    # A dish from another restaurant cannot go into this group order.
    with db.connection() as conn:
        elsewhere = conn.execute(
            "select id from dishes where restaurant_id = 'R007' order by id limit 1").fetchone()["id"]
    foreign = add(client, guest, elsewhere)
    assert foreign.status_code == 409 and foreign.json()["error"]["code"] == "GROUP_OTHER_RESTAURANT"
    assert client.post("/api/group/preview", headers=host).json()["error"]["code"] == "CART_EMPTY"
    assert client.get("/api/group").status_code == 401


def test_leaving_removes_your_dishes_and_the_host_leaving_cancels_it(client, db):
    host, guest = token_for(client), token_for(client)
    code = start(client, host)["code"]
    join(client, guest, code)
    add(client, guest, "D0005")
    left = client.post("/api/group/leave", headers=guest).json()
    assert left == {"left": True, "cancelled": False,
                    "message": "You left the group order and your dishes were removed."}
    group = client.get("/api/group", headers=host).json()["group"]
    assert group["member_count"] == 1 and group["total"] == 0
    join(client, guest, code)                                    # they can come back
    assert client.post("/api/group/leave", headers=host).json()["cancelled"] is True
    assert client.get("/api/group", headers=guest).json() == {
        "group": None, "last": {"status": "CANCELLED", "host_name": "Eval user", "was_host": False}}
    assert client.post("/api/group/join", headers=guest, json={"code": code}).status_code == 404
    assert orders(db) == []
