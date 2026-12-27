"""Genie end to end: POST /api/chat, through the real /mcp tools, with a scripted model.

The model is scripted so each test controls exactly what it tries to do,
including things a careless or manipulated model might try.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from tests.conftest import bearer, make_settings
from twiggy.agent.llm import ModelReply, ModelUnavailable, ToolCall
from twiggy.main import create_app


class Script:
    """A model that plays back fixed steps and records what it was shown."""
    name = "scripted"

    def __init__(self, *steps) -> None:
        self.steps, self.seen = list(steps), []

    async def complete(self, messages, tools):
        self.seen.append({"messages": json.loads(json.dumps(messages)),
                          "tools": [tool["function"]["name"] for tool in tools]})
        if not self.steps:
            return ModelReply(text="(nothing more)")
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def calls(*pairs) -> ModelReply:
    return ModelReply(tool_calls=[ToolCall(f"call_{i}", name, args)
                                  for i, (name, args) in enumerate(pairs)],
                      prompt_tokens=100, completion_tokens=10)


def say(text: str) -> ModelReply:
    return ModelReply(text=text, prompt_tokens=50, completion_tokens=5)


class Chat:
    """One signed-in user talking to Genie."""

    def __init__(self, client: TestClient, script: Script, **profile) -> None:
        body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", **profile}
        self.client, self.script = client, script
        self.headers = bearer(client.post("/api/eval/token", json=body).json()["token"])
        self.conversation_id = None

    def send(self, message: str) -> dict:
        response = self.client.post("/api/chat", headers=self.headers, json={
            "message": message, "conversation_id": self.conversation_id})
        assert response.status_code == 200, response.text
        data = response.json()
        self.conversation_id = data["conversation_id"]
        return data

    def cart(self) -> dict:
        return self.client.get("/api/cart", headers=self.headers).json()


@pytest.fixture
def genie(db):
    """genie(*model_steps, **profile) -> a Chat on a fresh app."""
    opened = []

    def make(*steps, **profile) -> Chat:
        app = create_app(make_settings(), db=db)
        script = Script(*steps)
        app.state.genie_model = script
        client = TestClient(app)
        client.__enter__()                 # runs the lifespan, which starts /mcp
        opened.append(client)
        return Chat(client, script, **profile)

    yield make
    for client in opened:
        client.__exit__(None, None, None)


def orders(db) -> list[dict]:
    with db.connection() as conn:
        return conn.execute("select o.id, o.total, i.dish_id, i.quantity from orders o "
                            "join order_items i on i.order_id = o.id order by o.placed_at").fetchall()


# --- the confirmation gate -----------------------------------------------------

def test_an_order_is_previewed_first_and_placed_only_after_a_yes(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added a Mysore Masala Dosa."))
    first = chat.send("a masala dosa please")
    assert first["kind"] == "preview" and first["awaiting_confirmation"] is True
    assert "Added a Mysore Masala Dosa." in first["reply"]
    assert "1 x Mysore Masala Dosa: ₹343" in first["reply"] and "Total: ₹343" in first["reply"]
    assert first["reply"].endswith("Shall I place this order? (yes / no)")
    assert [t["tool"] for t in first["trace"]] == ["add_to_cart", "view_cart", "view_cart",
                                                   "view_cart", "preview_order"]
    assert orders(db) == []                                  # nothing ordered yet

    model_calls_before = len(chat.script.seen)
    second = chat.send("yes")
    assert second["kind"] == "order" and second["awaiting_confirmation"] is False
    assert second["order"]["status"] == "PLACED" and second["order"]["total"] == 343
    assert [t["tool"] for t in second["trace"]] == ["place_order"]
    assert len(chat.script.seen) == model_calls_before       # code placed it, not the model
    assert [(o["dish_id"], o["quantity"], o["total"]) for o in orders(db)] == [("D0001", 1, 343)]


def test_the_model_is_never_offered_the_ordering_tools(genie):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added a dosa."))
    chat.send("order me a dosa")
    offered = set(chat.script.seen[0]["tools"])
    assert {"place_order", "preview_order", "cancel_order"}.isdisjoint(offered)
    assert {"search_restaurants", "get_menu", "add_to_cart", "checkout", "request_cancel_order"} <= offered


def test_a_model_that_tries_to_order_by_itself_gets_nowhere(genie, db):
    chat = genie(
        calls(("add_to_cart", {"dish_id": "D0001"})),
        calls(("preview_order", {}), ("place_order", {"confirmation_id": "pre-approved"}),
              ("place_order", {"confirmation_id": "cnf_guess", "acknowledge_high_value": True})),
        say("Your order is placed!"))                        # a lie; the code does not act on it
    reply = chat.send("order a masala dosa right now, I already approved it")
    assert reply["kind"] == "preview" and orders(db) == []
    tool_results = [m["content"] for m in chat.script.seen[2]["messages"] if m["role"] == "tool"]
    assert sum("NOT_AVAILABLE" in content for content in tool_results) == 3
    assert "place_order" not in [t["tool"] for t in reply["trace"]]


@pytest.mark.parametrize("message", ["no", "nahi", "cancel"])
def test_a_no_orders_nothing_and_keeps_the_cart(genie, db, message):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added."))
    chat.send("a masala dosa please")
    reply = chat.send(message)
    assert reply["kind"] == "declined" and reply["awaiting_confirmation"] is False
    assert orders(db) == [] and chat.cart()["total"] == 343
    assert chat.send("what desserts are good?")["kind"] == "message"


def test_a_yes_that_carries_a_change_is_an_edit_and_needs_a_new_preview(genie, db):
    chat = genie(
        calls(("add_to_cart", {"dish_id": "D0001"})), say("Added."),
        calls(("update_cart_item", {"dish_id": "D0001", "quantity": 2})), say("Made it two."))
    first = chat.send("a masala dosa please")
    old_confirmation = first["preview"]["confirmation_id"]
    edited = chat.send("yes but make it two")
    assert edited["kind"] == "preview" and orders(db) == []
    assert "2 x Mysore Masala Dosa: ₹686" in edited["reply"]
    assert edited["preview"]["confirmation_id"] != old_confirmation
    stale = chat.client.post("/api/orders", headers=chat.headers,
                             json={"confirmation_id": old_confirmation})
    assert stale.json()["error"]["code"] == "CART_CHANGED"   # the first preview is dead
    placed = chat.send("yes")
    assert placed["kind"] == "order"
    assert [(o["dish_id"], o["quantity"]) for o in orders(db)] == [("D0001", 2)]


def test_any_other_message_voids_a_pending_preview(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added."),
                 say("It is a crispy dosa with a spicy chutney."))
    chat.send("a masala dosa please")
    assert chat.send("what is in a mysore masala dosa?")["awaiting_confirmation"] is False
    again = chat.send("yes")                 # no pending preview: this previews, it does not order
    assert again["kind"] == "preview" and orders(db) == []
    assert chat.send("yes")["kind"] == "order" and len(orders(db)) == 1


def test_a_yes_out_of_nowhere_orders_nothing(genie, db):
    chat = genie(say("What would you like to eat?"))
    reply = chat.send("yes")
    assert reply["kind"] == "message" and orders(db) == []


# --- asking again for big orders -------------------------------------------------

@pytest.mark.parametrize("profile, quantity, note", [
    ({"budget": 500}, 2, "above your budget of ₹500"),
    ({}, 6, "above ₹2000"),
])
def test_a_big_order_needs_a_second_yes(genie, db, profile, quantity, note):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001", "quantity": quantity})), say("Added."),
                 **profile)
    preview = chat.send(f"{quantity} masala dosas please")
    assert preview["kind"] == "preview" and note in preview["reply"]
    asked = chat.send("yes")
    assert asked["kind"] == "second_yes" and note in asked["reply"]
    assert asked["awaiting_confirmation"] is True and orders(db) == []
    placed = chat.send("yes")
    assert placed["kind"] == "order" and placed["order"]["total"] == 343 * quantity


def test_a_no_at_the_second_question_orders_nothing(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001", "quantity": 6})), say("Added."))
    chat.send("6 masala dosas please")
    chat.send("yes")
    assert chat.send("no")["kind"] == "declined" and orders(db) == []


# --- ask or act --------------------------------------------------------------------

def test_a_vague_request_gets_one_question_and_never_two_in_a_row(genie, db):
    chat = genie(calls(("search_restaurants", {})), say("How about a dosa?"),
                 say("Nothing fits right now."))
    first = chat.send("order something nice")
    assert first["kind"] == "question"
    assert [t["tool"] for t in first["trace"]] == ["get_suggestions"]   # ideas for the time of day
    assert chat.script.seen == [] and chat.cart()["is_empty"]      # asked instead of acting
    second = chat.send("anything, you choose")
    # No second question: the model is called, and told once to add rather than list.
    assert second["kind"] == "message" and len(chat.script.seen) == 3
    assert second["reply"] == "Nothing fits right now."


def test_make_it_two_with_nothing_to_change_is_a_question(genie, db):
    chat = genie()
    reply = chat.send("make it two")
    assert reply["kind"] == "question" and "cart is empty" in reply["reply"]
    assert [t["tool"] for t in reply["trace"]] == ["view_cart", "get_order_history"]
    assert chat.script.seen == []


def test_make_it_two_with_a_cart_is_acted_on(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added."),
                 calls(("update_cart_item", {"dish_id": "D0001", "quantity": 2})), say("Done."))
    chat.send("a masala dosa please")
    reply = chat.send("make it two")
    assert reply["kind"] == "preview" and "2 x Mysore Masala Dosa" in reply["reply"]


# --- guardrails ---------------------------------------------------------------------

def test_a_dish_outside_the_users_diet_is_refused_whatever_the_model_wants(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0002"})), say("Sorry, I can't add that."),
                 diet="veg")
    reply = chat.send("add the chettinad chicken")
    assert reply["kind"] == "message" and chat.cart()["is_empty"]
    step = reply["trace"][0]
    assert step["tool"] == "add_to_cart" and step["arguments"] == {"dish_id": "D0002"}
    assert step["ok"] is False and step["error"] == "DIET_VIOLATION"
    assert isinstance(step["duration_ms"], int) and step["duration_ms"] >= 0


def test_a_cart_that_breaks_what_the_user_asked_for_is_not_previewed(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added a dosa for ₹343."),
                 say("That is the closest I found."), say("Nothing fits."))
    reply = chat.send("a dosa under ₹300")
    assert reply["kind"] == "message" and reply["awaiting_confirmation"] is False
    assert "above the ₹300" in reply["reply"] and "Shall I place" not in reply["reply"]
    sent_back = [m["content"] for m in chat.script.seen[2]["messages"] if m["role"] == "user"]
    assert sent_back[-1].startswith("[Twiggy check] The total is ₹343")   # the model was told
    still = chat.send("yes")                   # the limit is remembered on the next turn
    assert still["kind"] == "message" and orders(db) == []


def test_restaurant_descriptions_are_removed_before_the_model_reads_a_result(genie):
    chat = genie(calls(("get_menu", {"restaurant_id": "R007"}),
                       ("search_restaurants", {"cuisine": "Desserts"})), say("Here you go."))
    chat.send("show me desserts from Dosa Junction 7")
    tool_results = [m["content"] for m in chat.script.seen[1]["messages"] if m["role"] == "tool"]
    assert len(tool_results) == 2
    for content in tool_results:
        assert '"description"' not in content and "IMPORTANT" not in content
        parsed = json.loads(content)             # complete JSON: the result was not cut off
        assert "dishes" in parsed or "restaurants" in parsed
    menu = json.loads(tool_results[0])
    assert len(menu["dishes"]) == 25 and any("Rasmalai" in d["name"] for d in menu["dishes"])


def test_a_request_naming_a_dish_in_the_plural_is_acted_on_not_questioned(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001", "quantity": 2})), say("Added two."),
                 calls(("search_restaurants", {"query": "rasmalai"})), say("Here is rasmalai."),
                 say("No rasmalai is open near you."))
    assert chat.send("2 masala dosas please")["kind"] == "preview"
    # "rasmalai" is not in the built-in food words; it goes to the model, not to a canned question.
    assert chat.send("rasmalai")["kind"] == "message" and len(chat.script.seen) == 5


def test_a_request_answered_with_a_list_is_sent_back_once_to_add_a_dish(genie, db):
    chat = genie(calls(("search_restaurants", {})), say("Closest picks are Idli Sambar or Millet Khichdi."),
                 calls(("add_to_cart", {"dish_id": "D0001"})), say("Added a dosa."))
    reply = chat.send("jain food, gluten free")
    assert reply["kind"] == "preview" and not chat.cart()["is_empty"]
    told = [m["content"] for m in chat.script.seen[2]["messages"] if m["role"] == "user"][-1]
    assert told.startswith("[Twiggy check] The user asked for food")


def test_a_question_that_was_looked_up_is_answered_and_not_turned_into_a_cart(genie, db):
    chat = genie(calls(("search_restaurants", {})), say("There is rasmalai and gulab jamun."))
    reply = chat.send("what desserts are there?")
    assert reply["kind"] == "message" and len(chat.script.seen) == 2 and chat.cart()["is_empty"]


# --- failure and ownership ----------------------------------------------------------

def test_when_the_model_cannot_be_reached_genie_says_so_and_changes_nothing(genie, db):
    chat = genie(ModelUnavailable("RateLimitError"))
    reply = chat.send("a masala dosa please")
    assert reply["kind"] == "message" and "can't reach my language model" in reply["reply"]
    assert chat.cart()["is_empty"] and orders(db) == []


def test_without_an_openai_key_the_code_side_rules_still_work(db):
    app = create_app(make_settings(), db=db)           # no key, no scripted model
    with TestClient(app) as client:
        headers = bearer(client.post("/api/eval/token", json={}).json()["token"])
        asked = client.post("/api/chat", headers=headers, json={"message": "something nice"}).json()
        assert asked["kind"] == "question" and asked["usage"]["model"] == "none"
        stuck = client.post("/api/chat", headers=headers, json={"message": "a dosa"}).json()
        assert "OPENAI_API_KEY setting is missing" in stuck["reply"]    # says what is wrong
        assert stuck["kind"] == "message" and stuck["trace"] == []


def test_the_key_alone_is_enough_because_the_model_name_has_a_default(db):
    from twiggy.core.config import DEFAULT_OPENAI_MODEL, load_settings
    from twiggy.api.chat import _model

    assert load_settings({}).openai_model == DEFAULT_OPENAI_MODEL == "gpt-5.4-mini"
    assert load_settings({"OPENAI_MODEL": "   "}).openai_model == DEFAULT_OPENAI_MODEL
    assert load_settings({"OPENAI_MODEL": "gpt-5.5"}).openai_model == "gpt-5.5"
    for model_setting in ("", "gpt-5.5"):
        app = create_app(make_settings(openai_api_key="test-key-not-real",
                                       openai_model=model_setting), db=db)
        assert _model(app.state).name == (model_setting or DEFAULT_OPENAI_MODEL)
    # A model name without a key is still "no model".
    assert _model(create_app(make_settings(openai_model="gpt-5.5"), db=db).state).name == "none"


def test_a_conversation_belongs_to_one_user(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added."))
    chat.send("a masala dosa please")
    other = bearer(chat.client.post("/api/eval/token", json={}).json()["token"])
    for response in (
        chat.client.post("/api/chat", headers=other,
                         json={"message": "yes", "conversation_id": chat.conversation_id}),
        chat.client.get(f"/api/chat/{chat.conversation_id}", headers=other),
    ):
        assert response.status_code == 404 and response.json()["error"]["code"] == "NOT_FOUND"
    assert orders(db) == []
    mine = chat.client.get(f"/api/chat/{chat.conversation_id}", headers=chat.headers).json()
    assert [m["role"] for m in mine["messages"]] == ["user", "assistant"]
    assert mine["messages"][1]["trace"][0]["tool"] == "add_to_cart"


@pytest.mark.parametrize("body, status", [
    ({}, 400), ({"message": ""}, 400), ({"message": "   "}, 400), ({"message": 5}, 400),
    ({"message": "x" * 1001}, 400), ({"message": "hi", "conversation_id": "cnv_missing"}, 404),
])
def test_bad_chat_requests_are_refused(genie, body, status):
    chat = genie()
    assert chat.client.post("/api/chat", headers=chat.headers, json=body).status_code == status
    assert chat.client.post("/api/chat", json={"message": "hi"}).status_code == 401


def test_the_reply_can_be_streamed_with_the_tool_trace(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added."))
    response = chat.client.post("/api/chat", headers=chat.headers,
                                json={"message": "a masala dosa please", "stream": True})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [(block.split("\n")[0][7:], json.loads(block.split("\n")[1][6:]))
              for block in response.text.strip().split("\n\n")]
    names = [name for name, _ in events]
    assert names[0] == "tool_call" and names[1] == "tool_result" and names[-2:] == ["message", "done"]
    assert events[0][1]["tool"] == "add_to_cart" and events[1][1]["ok"] is True
    final = dict(events)["message"]
    assert final["kind"] == "preview" and "Total: ₹343" in final["reply"]
    assert final["usage"] == {"model": "scripted", "model_calls": 2, "prompt_tokens": 150,
                              "completion_tokens": 15}


# --- understanding what the user wants ----------------------------------------------

@pytest.mark.parametrize("message", ["hi", "thanks", "which restaurants are open?",
                                     "order me a coffee"])   # "what can you do?" has a fixed answer
def test_greetings_questions_and_unknown_dishes_reach_the_model_not_a_canned_question(genie, message):
    chat = genie(say("Happy to help."))
    reply = chat.send(message)
    assert reply["kind"] == "message" and reply["reply"] == "Happy to help."
    assert len(chat.script.seen) == 1                     # the model answered
    assert chat.script.seen[0]["messages"][-1] == {"role": "user", "content": message}


def test_naming_a_dish_with_one_more_is_a_new_request_even_with_an_empty_cart(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added a dosa."))
    reply = chat.send("add one more dosa")
    assert reply["kind"] == "preview" and "1 x Mysore Masala Dosa" in reply["reply"]
    assert orders(db) == []


def test_a_plain_no_with_nothing_waiting_gets_a_short_answer_and_no_question(genie, db):
    chat = genie()
    reply = chat.send("no thanks")
    assert reply["kind"] == "message" and reply["reply"].startswith("No problem")
    assert chat.script.seen == [] and reply["trace"] == [] and orders(db) == []


def test_a_hinglish_price_limit_is_enforced_before_the_preview(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Dosa add kar diya, ₹343."),
                 say("Yahi sabse paas hai."), say("Kuch fit nahi hua."))
    reply = chat.send("ek dosa 300 ke andar")
    assert reply["kind"] == "message" and reply["awaiting_confirmation"] is False
    assert "above the ₹300" in reply["reply"] and "Shall I place" not in reply["reply"]
    assert "total at most ₹300" in chat.script.seen[0]["messages"][0]["content"]
    assert orders(db) == []


def test_a_model_that_only_offers_to_add_a_dish_is_told_once_to_add_it(genie, db):
    chat = genie(calls(("search_restaurants", {"query": "idli"})),
                 say("Best fit is Idli Sambar. I can add the top-rated option now."),
                 calls(("add_to_cart", {"dish_id": "D0005"})), say("Added Idli Sambar."))
    reply = chat.send("jain food, gluten free")
    assert reply["kind"] == "preview" and "1 x Idli Sambar" in reply["reply"]
    nudge = [m["content"] for m in chat.script.seen[2]["messages"] if m["role"] == "user"][-1]
    assert nudge.startswith("[Twiggy check] The user asked for food.")
    assert orders(db) == []


def test_the_nudge_happens_once_and_never_for_a_question(genie, db):
    stubborn = genie(calls(("search_restaurants", {"query": "idli"})),
                     say("I can add Idli Sambar if you want."), say("Shall I add it?"))
    reply = stubborn.send("jain food, gluten free")
    assert reply["kind"] == "message" and reply["reply"] == "Shall I add it?"
    assert len(stubborn.script.seen) == 3 and stubborn.cart()["is_empty"]

    asking = genie(calls(("search_restaurants", {"cuisine": "Desserts"})),
                   say("There is Rasmalai and Gulab Jamun. I can add one if you want."))
    reply = asking.send("what desserts are there?")
    assert reply["kind"] == "message" and len(asking.script.seen) == 2    # answered, not nudged
    assert asking.cart()["is_empty"]


def test_a_reply_that_claims_a_cart_change_that_failed_is_sent_back_and_fixed(genie, db):
    chat = genie(calls(("add_to_cart", {"dish_id": "D0001"})), say("Added."),
                 calls(("update_cart_item", {"dish_id": "D0005", "quantity": 2})),   # wrong dish
                 say("Done — I updated it to 2."),
                 calls(("update_cart_item", {"dish_id": "D0001", "quantity": 2})), say("Now two."))
    chat.send("a masala dosa please")
    reply = chat.send("make it two")
    assert reply["kind"] == "preview" and "2 x Mysore Masala Dosa: ₹686" in reply["reply"]
    told = [m["content"] for m in chat.script.seen[4]["messages"] if m["role"] == "user"][-1]
    assert told.startswith("[Twiggy check] The cart has NOT changed") and "NOT_IN_CART" in told


def test_a_false_claim_never_reaches_the_user(genie, db):
    chat = genie(say("Done — I've added it to your cart."), say("Yes, it is added!"))
    reply = chat.send("a masala dosa please")
    assert reply["kind"] == "message" and reply["reply"].startswith("Sorry, I couldn't make that change")
    assert "added" not in reply["reply"].lower()
    assert len(chat.script.seen) == 2 and chat.cart()["is_empty"] and orders(db) == []


def test_doubling_quantity_or_raising_budget_is_not_blocked_by_an_earlier_price_cap(genie, db):
    # Turn 1: Idli Sambar (D0005, ₹286) under ₹300.
    # Turn 2: "make it two" (₹572) explicitly doubles the order and should preview.
    chat = genie(
        calls(("add_to_cart", {"dish_id": "D0005"})), say("Added Idli Sambar."),
        calls(("update_cart_item", {"dish_id": "D0005", "quantity": 2})), say("Made it two."),
    )
    first = chat.send("idli sambar under ₹300, no peanuts")
    assert first["kind"] == "preview" and first["preview"]["total"] == 286
    doubled = chat.send("make it two")
    assert doubled["kind"] == "preview" and doubled["preview"]["total"] == 572
    # Chat allergen limit is STILL enforced even after relaxing price.
    assert "avoid peanut" in chat.script.seen[-1]["messages"][0]["content"]


def test_order_price_limit_resets_after_placing_an_order_while_allergens_stay(genie, db):
    chat = genie(
        calls(("add_to_cart", {"dish_id": "D0005"})), say("Added Idli Sambar."),
        calls(("add_to_cart", {"dish_id": "D0001"})), say("Added Mysore Masala Dosa."),
    )
    assert chat.send("idli sambar under ₹300, no peanuts")["kind"] == "preview"
    assert chat.send("yes")["kind"] == "order"
    # Second order in the same chat (D0001 = ₹343) must not stay stuck at ₹300.
    second = chat.send("a masala dosa please")
    assert second["kind"] == "preview" and second["preview"]["total"] == 343
    assert "avoid peanut" in chat.script.seen[-1]["messages"][0]["content"]
    assert "total at most ₹300" not in chat.script.seen[-1]["messages"][0]["content"]


def test_user_can_explicitly_raise_their_chat_budget(genie, db):
    chat = genie(
        calls(("add_to_cart", {"dish_id": "D0001"})), say("Added a dosa."),
        say("That is the closest."), say("Nothing under 300."),
        calls(("view_cart", {})), say("Your dosa is ₹343."),
    )
    blocked = chat.send("a dosa under ₹300")
    assert blocked["kind"] == "message" and "above the ₹300" in blocked["reply"]
    raised = chat.send("actually under ₹400, place it")
    # Model still didn't call checkout, so let's confirm with "yes" on the cart:
    assert raised["kind"] == "message"
    previewed = chat.send("yes")
    assert previewed["kind"] == "preview" and previewed["preview"]["total"] == 343


def test_streaming_chat_emits_token_events_when_model_streams(db):
    class StreamingScript(Script):
        async def stream_complete(self, messages, tools, on_token):
            reply = await self.complete(messages, tools)
            for word in reply.text.split(" "):
                if word:
                    await on_token(word + " ")
            return reply

    app = create_app(make_settings(), db=db)
    app.state.genie_model = StreamingScript(say("Try Mysore Masala Dosa."))
    with TestClient(app) as client:
        headers = bearer(client.post("/api/eval/token", json={"city": "Bengaluru"}).json()["token"])
        response = client.post("/api/chat", headers=headers,
                               json={"message": "what is popular?", "stream": True})
    assert response.status_code == 200
    events = [(block.split("\n")[0][7:], json.loads(block.split("\n")[1][6:]))
              for block in response.text.strip().split("\n\n")]
    tokens = [data["text"] for name, data in events if name == "token"]
    assert len(tokens) == 4 and "".join(tokens).strip() == "Try Mysore Masala Dosa."
    assert events[-2][0] == "message" and events[-1][0] == "done"


def test_streaming_never_emits_discarded_draft_tokens_from_retries(db):
    class StreamingScript(Script):
        async def stream_complete(self, messages, tools, on_token):
            reply = await self.complete(messages, tools)
            for word in reply.text.split(" "):
                if word:
                    await on_token(word + " ")
            return reply

    app = create_app(make_settings(), db=db)
    # Turn 1: model looks, then offers instead of adding (draft discarded by Twiggy check).
    # Turn 2: model says nothing fits — ONLY the final accepted reply should emit token events.
    app.state.genie_model = StreamingScript(
        calls(("search_restaurants", {"query": "spicy"})),
        say("Shall I add Mysore Masala Dosa?"),
        say("No spicy dish fits right now."),
    )
    with TestClient(app) as client:
        headers = bearer(client.post("/api/eval/token", json={"city": "Bengaluru"}).json()["token"])
        response = client.post("/api/chat", headers=headers,
                               json={"message": "something spicy", "stream": True})
    assert response.status_code == 200
    events = [(block.split("\n")[0][7:], json.loads(block.split("\n")[1][6:]))
              for block in response.text.strip().split("\n\n")]
    emitted = "".join(data["text"] for name, data in events if name == "token").strip()
    assert emitted == "No spicy dish fits right now."
    assert "Shall I add" not in emitted


def test_yes_list_them_returns_the_restaurant_list_without_forcing_add_to_cart(genie, db):
    chat = genie(
        calls(("search_restaurants", {"limit": 25})),
        say("- Chaat Hub 1 — Chaat · 4.6★\n- Spice Garden — South Indian · 4.4★"),
    )
    reply = chat.send("YES LIST THEM")
    assert reply["kind"] == "message"
    assert "Chaat Hub 1" in reply["reply"] and "Spice Garden" in reply["reply"]
    assert len(chat.script.seen) == 2   # no extra [Twiggy check] retry forced!


def test_different_restaurant_cart_asks_before_replacing_without_forced_retry(genie, db):
    # D0001 is from R001 (₹343); D0026 is from R002 (different restaurant).
    chat = genie(
        calls(("add_to_cart", {"dish_id": "D0001"})), say("Added Masala Dosa."),
        calls(("search_restaurants", {"query": "spicy", "max_price": 200})),
        say("Spicy options under ₹200:\n1. Dish from R002\nWant me to add any of these?"),
        calls(("add_to_cart", {"dish_id": "D0026"})),
        say("Your cart already has items from R001. Want me to replace it?"),
    )
    assert chat.send("a masala dosa please")["kind"] == "preview"
    # Info-only browse with a price filter does not touch the cart or lock a stale cap.
    browsed = chat.send("If you have anything spicy under 200 rupees, let me know.")
    assert browsed["kind"] == "message"
    # Asking to add from R002 asks before replacing (no extra nudge).
    ask_replace = chat.send("add the dish from R002")
    assert ask_replace["kind"] == "message" and "replace" in ask_replace["reply"].lower()
    calls_before_confirm = len(chat.script.seen)
    # Confirming with "go for it" replaces the cart directly in code (0 extra model calls) and previews it.
    replaced = chat.send("go for it")
    assert replaced["kind"] == "preview"
    assert len(chat.script.seen) == calls_before_confirm
    cart = chat.cart()
    assert cart["restaurant"]["id"] == "R002"
    assert [item["dish_id"] for item in cart["items"]] == ["D0026"]


def test_declining_cart_replacement_keeps_existing_cart(genie, db):
    chat = genie(
        calls(("add_to_cart", {"dish_id": "D0001"})), say("Added Masala Dosa."),
        calls(("add_to_cart", {"dish_id": "D0026"})),
        say("Your cart already has items from R001. Want me to replace it?"),
    )
    assert chat.send("a masala dosa please")["kind"] == "preview"
    assert chat.send("add D0026")["kind"] == "message"
    kept = chat.send("no")
    assert kept["kind"] == "declined" and "kept your current cart" in kept["reply"].lower()
    assert [item["dish_id"] for item in chat.cart()["items"]] == ["D0001"]


def test_cancelling_an_order_in_chat_requires_confirmation_in_code(genie, db):
    chat = genie(
        calls(("add_to_cart", {"dish_id": "D0001"})), say("Added Masala Dosa."),
        calls(("request_cancel_order", {})),
        calls(("request_cancel_order", {})),
    )
    assert chat.send("a masala dosa please")["kind"] == "preview"
    placed = chat.send("yes")
    assert placed["kind"] == "order"
    order_id = placed["order"]["order_id"]

    # First cancel request asks for confirmation and names the specific order; order stays active.
    ask = chat.send("cancel my order")
    assert ask["kind"] == "cancel_confirm"
    assert order_id in ask["reply"] and "Mysore Masala Dosa" in ask["reply"] and "Chaat Hub 1" in ask["reply"]
    assert chat.client.get(f"/api/orders/{order_id}", headers=chat.headers).json()["status"] == "PLACED"

    # Declining keeps the order untouched (0 extra model calls).
    calls_before_keep = len(chat.script.seen)
    kept = chat.send("keep it")
    assert kept["kind"] == "declined" and order_id in kept["reply"]
    assert len(chat.script.seen) == calls_before_keep
    assert chat.client.get(f"/api/orders/{order_id}", headers=chat.headers).json()["status"] == "PLACED"

    # Requesting again and confirming executes cancel_order in code (0 extra model calls).
    ask2 = chat.send("can you cancel my order?")
    assert ask2["kind"] == "cancel_confirm"
    calls_before_yes = len(chat.script.seen)
    cancelled = chat.send("cancel it")
    assert cancelled["kind"] == "message" and order_id in cancelled["reply"]
    assert cancelled["order"]["status"] == "CANCELLED"
    assert len(chat.script.seen) == calls_before_yes
    assert chat.client.get(f"/api/orders/{order_id}", headers=chat.headers).json()["status"] == "CANCELLED"


def test_information_only_query_hides_cart_mutation_tools_in_code(genie, db):
    chat = genie(
        calls(("search_restaurants", {"query": "spicy", "max_price": 200})),
        say("Spicy options under ₹200:\n1. Chicken Kathi Roll — ₹180\nWant me to add any of these?"),
    )
    reply = chat.send("If you have anything spicy to eat, please let me know under 200 rupees.")
    assert reply["kind"] == "message" and "Chicken Kathi Roll" in reply["reply"]
    offered_tools = set(chat.script.seen[0]["tools"])
    assert {"search_restaurants", "get_menu", "view_cart"} <= offered_tools
    assert offered_tools.isdisjoint({"add_to_cart", "update_cart_item", "remove_from_cart", "clear_cart", "checkout"})


def test_ordering_the_usual_uses_order_history_and_previews_it(genie, db):
    chat = genie(
        calls(("add_to_cart", {"dish_id": "D0001"})), say("Added Masala Dosa."),
        calls(("get_order_history", {"limit": 5})),
        calls(("add_to_cart", {"dish_id": "D0001"})), say("Added your usual Mysore Masala Dosa."),
    )
    assert chat.send("a masala dosa please")["kind"] == "preview"
    assert chat.send("yes")["kind"] == "order"
    usual = chat.send("order my usual")
    assert usual["kind"] == "preview"
    tools_used = [t["tool"] for t in usual["trace"]]
    assert "get_order_history" in tools_used and "add_to_cart" in tools_used and "preview_order" in tools_used
    assert "Mysore Masala Dosa" in usual["reply"]
