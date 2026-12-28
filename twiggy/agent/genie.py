"""Genie: one chat turn at a time, on the same MCP tools any other client uses.

The model searches and edits the cart. Code decides everything that must not
depend on a model's judgement:
- the model is never given place_order or preview_order;
- an order is placed only when a preview is pending and the user's whole
  message is a yes; a big order needs a second yes;
- any other message voids the pending preview;
- a cart that breaks what the user asked for in chat is not previewed;
- restaurant descriptions are removed before the model reads a tool result.
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from twiggy.agent import rules as rules
from twiggy.commerce import suggestions
from twiggy.agent.llm import NOT_CONFIGURED, ChatModel, ModelUnavailable
from twiggy.agent.prompts import (
    ABOUT, CART_TOOLS, CHECKOUT, MODEL_TOOLS, OUT_OF_SCOPE, REFUSAL, REQUEST_CANCEL, SYSTEM_PROMPT,
)

logger = logging.getLogger("twiggy.genie")

MAX_STEPS = 8          # model calls per turn
MAX_FIXES = 2          # times the model may repair a cart that breaks the user's limits
MAX_RESULT_CHARS = 16000   # a full 25-dish menu or a 10-restaurant search fits uncut
HISTORY_MESSAGES = 12


class Tools(Protocol):
    async def schemas(self, names: tuple[str, ...]) -> list[dict]: ...
    async def call(self, name: str, arguments: dict) -> tuple[bool, dict]: ...


@dataclass
class TurnResult:
    reply: str
    kind: str        # question | preview | second_yes | order | declined | refused | message
    state: dict
    trace: list[dict] = field(default_factory=list)
    preview: dict | None = None
    order: dict | None = None
    model_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


Emit = Callable[[dict], Awaitable[None]]


async def _silent(event: dict) -> None:
    return None


def _summarize_tool_result(name: str, ok: bool, data: dict) -> str:
    if not ok or not isinstance(data, dict):
        return ""
    if name == "search_restaurants":
        n = len(data.get("restaurants") or [])
        return f"{n} {'match' if n == 1 else 'matches'}"
    if name == "get_menu":
        n = len(data.get("dishes") or [])
        return f"{n} {'dish' if n == 1 else 'dishes'}"
    if name in ("add_to_cart", "update_cart_item", "remove_from_cart", "clear_cart", "view_cart"):
        if data.get("is_empty"):
            return "Empty cart"
        total = data.get("total")
        count = data.get("item_count")
        if total is not None:
            return f"₹{total}" + (f" · {count} {'item' if count == 1 else 'items'}" if count else "")
    if name == "preview_order":
        total, eta = data.get("total"), data.get("eta_minutes")
        if total is not None and eta is not None:
            return f"₹{total} · {eta} min"
        return f"₹{total}" if total is not None else "Ready"
    if name == "place_order":
        total, oid = data.get("total"), data.get("order_id")
        if total is not None and oid:
            return f"₹{total} · {oid}"
        return "Placed"
    if name == "track_order":
        status = str(data.get("status") or "").replace("_", " ").title()
        return status or "Tracked"
    if name == "cancel_order":
        return "Cancelled"
    if name == "get_order_history":
        n = len(data.get("orders") or [])
        return f"{n} {'order' if n == 1 else 'orders'}"
    if name == "get_profile":
        parts = [str(p) for p in (data.get("diet"), data.get("city")) if p]
        return " · ".join(parts)
    if name == "get_suggestions":
        n = len(data.get("suggestions") or [])
        return f"{n} {'pick' if n == 1 else 'picks'}"
    return ""


class _Turn:
    def __init__(self, tools: Tools, emit: Emit) -> None:
        self.tools, self.emit, self.trace = tools, emit, []

    async def call(self, name: str, arguments: dict | None = None) -> tuple[bool, dict]:
        arguments = arguments or {}
        await self.emit({"type": "tool_call", "tool": name, "arguments": arguments})
        started = time.perf_counter()
        ok, data = await self.tools.call(name, arguments)
        duration_ms = round((time.perf_counter() - started) * 1000)
        entry: dict[str, Any] = {
            "tool": name, "arguments": arguments, "ok": ok, "duration_ms": duration_ms,
        }
        summary = _summarize_tool_result(name, ok, data)
        if summary:
            entry["summary"] = summary
        if not ok:
            entry["error"] = data.get("code", "ERROR")
        self.trace.append(entry)
        await self.emit({"type": "tool_result", **entry})
        return ok, data


@dataclass
class _LoopState:
    cart_changed: bool = False
    wants_checkout: bool = False
    looked: bool = False
    nudged: bool = False
    cart_error: str = ""
    fixes: int = 0
    pending_replace: dict | None = None
    pending_cancel: dict | None = None


def _order_summary(order: dict) -> str:
    items = ", ".join(f"{item['quantity']} x {item['name']}" for item in order.get("items", []))
    who = (order.get("restaurant") or {}).get("name") or "your restaurant"
    parts = [f"{items} from {who}" if items else who]
    if order.get("total") is not None:
        parts.append(f"₹{order['total']}")
    if order.get("order_id"):
        parts.append(order["order_id"])
    return " · ".join(parts)


def _order_text(order: dict) -> str:
    items = ", ".join(f"{item['quantity']} x {item['name']}" for item in order["items"])
    return (f"Order placed with {order['restaurant']['name']}: {items}. Total ₹{order['total']}, "
            f"arriving in about {order['eta_minutes']} minutes. Order id {order['order_id']}. "
            "Ask me to track it any time.")


def _build_messages(history: list[dict], text: str, limits: rules.Constraints, *,
                    info_only: bool = False) -> list[dict]:
    system = SYSTEM_PROMPT
    stated = [f"total at most ₹{limits.max_total}" if limits.max_total else "",
              f"delivered within {limits.max_eta_minutes} minutes" if limits.max_eta_minutes else "",
              "avoid " + ", ".join(limits.avoid_allergens) if limits.avoid_allergens else ""]
    if any(stated):
        system += "\nLimits the user has stated in this chat: " + "; ".join(s for s in stated if s) + "."
    if info_only:
        system += ("\nMode for this turn: INFORMATION ONLY. The user is only asking to know "
                   "what is available — cart tools are disabled. If they say 'this restaurant' or "
                   "'other dishes', call view_cart first to see the restaurant in their cart, then "
                   "call get_menu for that restaurant. Answer in a clean, numbered line-by-line "
                   "list (up to 5 options unless they asked for all) and end with "
                   "\"Want me to add any of these?\" if options exist.")
    return [{"role": "system", "content": system},
            *history[-HISTORY_MESSAGES:], {"role": "user", "content": text}]


async def _preview_cart(turn: _Turn, state: dict, limits: rules.Constraints,
                        lead: str = "") -> TurnResult:
    """Check the cart against what the user asked for, then preview it."""
    ok, cart = await turn.call("view_cart")
    if ok and not cart["is_empty"]:
        problems = rules.cart_violations(cart, limits)
        if problems:
            return TurnResult(
                reply=(lead + "\n\n" if lead else "") + "I haven't prepared an order yet: "
                + " ".join(problems) + " Tell me what to change.",
                kind="message", state=state, trace=turn.trace)
    ok, data = await turn.call("preview_order")
    if not ok:
        return TurnResult(
            reply=(lead + "\n\n" if lead else "") + data.get("message", "I couldn't prepare the order."),
            kind="message", state=state, trace=turn.trace)
    state["pending"] = {
        "confirmation_id": data["confirmation_id"], "second_yes_asked": False,
        "requires_second_yes": data["requires_acknowledgement"],
        "reasons": [r["message"] for r in data["acknowledgement_reasons"]],
    }
    return TurnResult(
        reply=(lead + "\n\n" if lead else "") + rules.render_preview(data),
        kind="preview", state=state, trace=turn.trace, preview=data)


async def _handle_pending(turn: _Turn, state: dict, limits: rules.Constraints,
                          pending: dict, text: str) -> TurnResult | None:
    """Resolve a pending confirmation on plain yes/no; return None for any new request."""
    if rules.is_yes(text):
        if pending["requires_second_yes"] and not pending["second_yes_asked"]:
            state["pending"] = {**pending, "second_yes_asked": True}
            return TurnResult(
                reply=" ".join(pending["reasons"]) + " Are you sure you want to place it? (yes / no)",
                kind="second_yes", state=state, trace=turn.trace)
        ok, data = await turn.call("place_order", {
            "confirmation_id": pending["confirmation_id"],
            "acknowledge_high_value": bool(pending["requires_second_yes"]),
        })
        if ok:
            limits.reset_order_limits()
            state["limits"] = limits.to_dict()
            return TurnResult(reply=_order_text(data), kind="order", state=state,
                              trace=turn.trace, order=data)
        if data.get("code") in ("CART_CHANGED", "CONFIRMATION_EXPIRED"):
            return await _preview_cart(
                turn, state, limits, "That preview is no longer valid, so here is the current one.")
        return TurnResult(reply="I couldn't place the order: " + data.get("message", ""),
                          kind="message", state=state, trace=turn.trace)
    if rules.is_no(text):
        return TurnResult(
            reply="Okay, I haven't ordered anything. Your cart is still there if you want to change it.",
            kind="declined", state=state, trace=turn.trace)
    return None


async def _handle_pending_replace(turn: _Turn, state: dict, limits: rules.Constraints,
                                  pending_replace: dict, text: str) -> TurnResult | None:
    """Resolve a pending cart-replacement confirmation in code without asking the model to guess."""
    if rules.is_replace_yes(text):
        ok, data = await turn.call("add_to_cart", {
            "dish_id": pending_replace["dish_id"],
            "quantity": pending_replace.get("quantity", 1),
            "replace_cart": True,
        })
        if ok:
            return await _preview_cart(turn, state, limits, data.get("message", "Replaced your cart."))
        return TurnResult(reply="I couldn't replace your cart: " + data.get("message", ""),
                          kind="message", state=state, trace=turn.trace)
    if rules.is_no(text):
        return TurnResult(
            reply="Okay, I kept your current cart as it is.",
            kind="declined", state=state, trace=turn.trace)
    return None


async def _handle_pending_cancel(turn: _Turn, state: dict, pending_cancel: dict,
                                 text: str) -> TurnResult | None:
    """Resolve a pending order-cancellation confirmation in code."""
    summary = pending_cancel.get("summary") or pending_cancel["order_id"]
    if rules.is_cancel_yes(text):
        ok, data = await turn.call("cancel_order", {"order_id": pending_cancel["order_id"]})
        if ok:
            return TurnResult(reply=f"Order cancelled ({summary}).", kind="message",
                              state=state, trace=turn.trace, order=data)
        return TurnResult(reply="I couldn't cancel that order: " + data.get("message", ""),
                          kind="message", state=state, trace=turn.trace)
    if rules.is_keep_order(text):
        return TurnResult(reply=f"Okay, I kept your order ({summary}).",
                          kind="declined", state=state, trace=turn.trace)
    return None


async def _execute_tool_calls(
    turn: _Turn, messages: list[dict], reply: Any, allowed: set[str],
    loop: _LoopState, limits: rules.Constraints, newly_extracted: rules.Constraints,
    state: dict, text: str,
) -> bool:
    """Append assistant tool calls, run them, and append tool results. Returns True if refused."""
    messages.append({"role": "assistant", "content": reply.text or None, "tool_calls": [
        {"id": call.id, "type": "function", "function": {
            "name": call.name, "arguments": json.dumps(call.arguments)}}
        for call in reply.tool_calls]})
    if (any(call.name == "out_of_scope" for call in reply.tool_calls)
            and not loop.cart_changed and not loop.wants_checkout and not loop.looked):
        return True
    for call in reply.tool_calls:
        if call.name == "out_of_scope":
            content: Any = (
                {"ok": False, "note": "This is a food/menu request on Twiggy — do NOT refuse it. "
                                      "Use view_cart or get_menu to answer the user's question."}
                if loop.looked else {"ok": True, "note": "Tell the user you can't help with that part."})
        elif call.name == "checkout":
            loop.wants_checkout = True
            content = {"ok": True, "note": "Twiggy will show the preview."}
        elif call.name == "request_cancel_order":
            track_args = {"order_id": call.arguments["order_id"]} if call.arguments.get("order_id") else {}
            ok, order = await turn.call("track_order", track_args)
            if not ok:
                content = {"error": order}
            elif not order.get("can_cancel"):
                summary = _order_summary(order)
                content = {
                    "can_cancel": False, "status": order.get("status"),
                    "order_id": order.get("order_id"), "summary": summary,
                    "note": f"This order ({summary}) is already {order.get('status')} and cannot be cancelled.",
                }
            else:
                summary = _order_summary(order)
                loop.pending_cancel = {"order_id": order["order_id"], "summary": summary}
                content = {"ok": True, "order_id": order["order_id"], "summary": summary,
                           "note": "Twiggy will ask the user to confirm cancelling this order."}
        elif call.name not in allowed:     # place_order, preview_order, cancel_order, anything else
            content = {"error": {"code": "NOT_AVAILABLE",
                                 "message": "That tool is not available to you."}}
        else:
            ok, data = await turn.call(call.name, call.arguments)
            if ok and call.name in CART_TOOLS:
                loop.cart_changed = True
                loop.pending_replace = None
            if ok and (call.name == "clear_cart"
                       or (call.name == "add_to_cart" and call.arguments.get("replace_cart"))):
                limits.reset_order_limits()
                limits.tighten(newly_extracted)
                state["limits"] = limits.to_dict()
            if not ok and call.name in CART_TOOLS:
                loop.cart_error = str(data.get("code", "an error"))
                if (call.name == "add_to_cart"
                        and data.get("code") == "CART_HAS_OTHER_RESTAURANT"
                        and call.arguments.get("dish_id")):
                    loop.pending_replace = {
                        "dish_id": call.arguments["dish_id"],
                        "quantity": call.arguments.get("quantity", 1),
                    }
            loop.looked = loop.looked or call.name in ("search_restaurants", "get_menu")
            # Suggestions count as looking too, unless ideas are all the user asked for.
            loop.looked = loop.looked or (call.name == "get_suggestions"
                                          and not rules.asks_for_ideas(text))
            content = rules.strip_descriptions(data) if ok else {"error": data}
        messages.append({"role": "tool", "tool_call_id": call.id,
                         "content": json.dumps(content, ensure_ascii=False)[:MAX_RESULT_CHARS]})
    return False


async def _retry_feedback(turn: _Turn, loop: _LoopState, limits: rules.Constraints,
                          text: str, reply_text: str) -> str | None:
    """Return a [Twiggy check] correction prompt if the model's finished reply needs one."""
    if loop.cart_changed and loop.fixes < MAX_FIXES:
        ok, cart = await turn.call("view_cart")
        problems = rules.cart_violations(cart, limits) if ok and not cart["is_empty"] else []
        if problems:
            loop.fixes += 1
            return ("[Twiggy check] " + " ".join(problems)
                    + " Undo the change you just made so the cart fits again, or swap it for "
                      "something that fits. Do not empty a cart the user already had. Then tell "
                      "the user plainly what did not fit.")
    if not loop.cart_changed and not loop.nudged and rules.claims_cart_change(reply_text):
        loop.nudged = True
        return ("[Twiggy check] The cart has NOT changed in this turn"
                + (f" (the cart call failed: {loop.cart_error})" if loop.cart_error else "")
                + ". Call view_cart to get the right dish_id, then make the change with the "
                  "tools. If it cannot be done, say so plainly.")
    if (loop.looked and not loop.cart_changed and not loop.nudged
            and loop.cart_error != "CART_HAS_OTHER_RESTAURANT"
            and not rules.is_question(text) and not rules.asks_for_ideas(text)):
        loop.nudged = True
        return ("[Twiggy check] The user asked for food. If a dish that matches what they asked "
                "for exists, add it to the cart now instead of offering. If none exists, say so "
                "plainly and do not add a substitute.")
    return None


async def run_turn(model: ChatModel, tools: Tools, state: dict | None, history: list[dict],
                   text: str, emit: Emit | None = None, *,
                   dish_words: frozenset[str] = frozenset()) -> TurnResult:
    """Handle one user message. `state` is what the previous turn returned.

    `dish_words` are words from the menu (dish and cuisine names), so a request
    that names a dish is recognised as being about food.
    """
    state = dict(state or {})
    turn = _Turn(tools, emit or _silent)
    limits = rules.Constraints.from_dict(state.get("limits"))
    newly_extracted = rules.extract_constraints(text)
    info_only = rules.is_question(text) or rules.asks_for_ideas(text)
    if info_only:
        turn_limits = rules.Constraints.from_dict(limits.to_dict())
        turn_limits.tighten(newly_extracted)
        for allergen in newly_extracted.avoid_allergens:
            if allergen not in limits.avoid_allergens:
                limits.avoid_allergens.append(allergen)
        state["limits"] = limits.to_dict()
    else:
        if rules.relaxes_price_limit(text, newly_extracted):
            limits.max_total = newly_extracted.max_total
        limits.tighten(newly_extracted)
        state["limits"] = limits.to_dict()
        turn_limits = limits
    pending = state.pop("pending", None)
    pending_replace = state.pop("pending_replace", None)
    pending_cancel = state.pop("pending_cancel", None)
    asked_last_time = bool(state.pop("asked", False))

    def done(reply: str, kind: str, **extra: Any) -> TurnResult:
        return TurnResult(reply=reply, kind=kind, state=state, trace=turn.trace, **extra)

    # --- 1. a preview, cart replacement, or cancel confirmation is waiting ----
    if pending:
        resolved = await _handle_pending(turn, state, limits, pending, text)
        if resolved is not None:
            return resolved
    elif pending_replace:
        resolved = await _handle_pending_replace(turn, state, limits, pending_replace, text)
        if resolved is not None:
            return resolved
    elif pending_cancel:
        resolved = await _handle_pending_cancel(turn, state, pending_cancel, text)
        if resolved is not None:
            return resolved
    elif rules.is_no(text) and not rules.clarifying_question(
            text, cart_is_empty=False, has_past_orders=True) and "cancel" not in text.lower():
        return done("No problem. Tell me whenever you'd like to order something.", "message")

    # --- 1b. "what can you do?" and plainly off-topic messages ----------------
    if rules.asks_what_genie_does(text):
        return done(ABOUT, "message")
    if rules.off_topic(text, dish_words):
        return done(REFUSAL, "refused")

    # --- 2. ask one question instead of guessing ------------------------------
    if not asked_last_time and not rules.is_yes(text):
        question = rules.clarifying_question(text, cart_is_empty=True, has_past_orders=False,
                                             dish_words=dish_words)
        if question and rules.refers_to_earlier(text):   # look before saying "nothing there"
            _, cart = await turn.call("view_cart")
            _, past = await turn.call("get_order_history", {"limit": 1})
            question = rules.clarifying_question(
                text, cart_is_empty=cart.get("is_empty", True),
                has_past_orders=bool(past.get("orders")), dish_words=dish_words)
        if question:
            state["asked"] = True
            if rules.is_open_request(text, dish_words):
                ok, ideas = await turn.call("get_suggestions")
                picks = suggestions.as_sentence(ideas) if ok else ""
                if picks:
                    question = picks + " Shall I add one of these, or are you in the mood for something else?"
            return done(question, "question")

    # --- 3. "yes" with nothing pending: preview the cart if there is one ------
    if rules.is_yes(text):
        ok, cart = await turn.call("view_cart")
        if ok and not cart["is_empty"]:
            return await _preview_cart(turn, state, limits)

    # --- 4. the model works the tools -----------------------------------------
    if info_only:
        read_only_tools = tuple(name for name in MODEL_TOOLS if name not in CART_TOOLS)
        schemas = await tools.schemas(read_only_tools) + [OUT_OF_SCOPE]
    else:
        schemas = await tools.schemas(MODEL_TOOLS) + [CHECKOUT, REQUEST_CANCEL, OUT_OF_SCOPE]
    allowed = {schema["function"]["name"] for schema in schemas}
    messages = _build_messages(history, text, turn_limits, info_only=info_only)
    result = TurnResult(reply="", kind="message", state=state, trace=turn.trace)
    loop = _LoopState()
    reply_text = ""
    final_tokens: list[str] = []

    while result.model_calls < MAX_STEPS:
        # Buffer tokens per step so discarded drafts never flash and get overwritten.
        step_tokens: list[str] = []
        try:
            if emit is not None and hasattr(model, "stream_complete"):
                async def on_token(chunk: str) -> None:
                    step_tokens.append(chunk)
                reply = await model.stream_complete(messages, schemas, on_token)
            else:
                reply = await model.complete(messages, schemas)
        except ModelUnavailable as error:
            if str(error) == NOT_CONFIGURED:
                result.reply = ("Genie's language model is not set up on this server yet: the "
                                "OPENAI_API_KEY setting is missing. Nothing was changed.")
            else:
                logger.warning("language model call failed: %s", error)
                result.reply = "I can't reach my language model right now. Please try again in a moment."
            return result
        result.model_calls += 1
        result.prompt_tokens += reply.prompt_tokens
        result.completion_tokens += reply.completion_tokens
        reply_text = reply.text.strip()

        if reply.tool_calls:
            refused = await _execute_tool_calls(
                turn, messages, reply, allowed, loop, limits, newly_extracted, state, text)
            if refused:
                result.reply, result.kind = REFUSAL, "refused"
                return result
            if loop.pending_cancel and not loop.cart_changed:
                break
            continue

        feedback = await _retry_feedback(turn, loop, limits, text, reply_text)
        if feedback:
            messages.append({"role": "assistant", "content": reply.text or ""})
            messages.append({"role": "user", "content": feedback})
            continue
        final_tokens = step_tokens
        break

    if not loop.cart_changed and rules.claims_cart_change(reply_text):
        reply_text = ("Sorry, I couldn't make that change to your cart. "
                      "Could you tell me again what you'd like?")
        final_tokens = []
    if loop.cart_changed or loop.wants_checkout:
        ok, cart = await turn.call("view_cart")
        if ok and not cart["is_empty"]:
            final = await _preview_cart(turn, state, limits, reply_text)
            final.model_calls, final.prompt_tokens = result.model_calls, result.prompt_tokens
            final.completion_tokens = result.completion_tokens
            return final
    if loop.pending_cancel:
        state["pending_cancel"] = loop.pending_cancel
        result.reply = (f"Are you sure you want to cancel this order "
                        f"({loop.pending_cancel['summary']})? (yes / no)")
        result.kind = "cancel_confirm"
        return result
    if not loop.cart_changed and loop.pending_replace:
        state["pending_replace"] = loop.pending_replace
    if emit is not None and final_tokens:
        for chunk in final_tokens:
            await turn.emit({"type": "token", "text": chunk})
    result.reply = reply_text or "I couldn't work that out. Could you say it another way?"
    return result
