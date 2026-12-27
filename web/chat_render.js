// Chat message rendering: formatted text/lists, collapsible tool traces, and order preview cards.
// Every string is placed with textContent (via el()), never as HTML.
import { $, el, rupees } from "./dom.js";

export const TOOL_LABELS = {
  search_restaurants: "Searching restaurants", get_menu: "Reading a menu",
  add_to_cart: "Adding to cart", update_cart_item: "Changing a quantity",
  remove_from_cart: "Removing from cart", clear_cart: "Emptying the cart",
  view_cart: "Checking the cart", preview_order: "Preparing the order preview",
  place_order: "Placing the order", track_order: "Tracking the order",
  cancel_order: "Cancelling the order", get_order_history: "Looking at past orders",
  get_profile: "Reading your profile", get_suggestions: "Picking ideas for right now",
};

export function renderReplyBody(container, text) {
  const raw = String(text || "");
  const lines = raw.split(/\r?\n/);
  const hasList = lines.some((line) => /^\s*(?:[-•*]|\d+[.)])\s+/.test(line));
  if (!hasList) {
    container.replaceChildren(el("p", { class: "text", text: raw }));
    return;
  }
  const nodes = [];
  let list = null;
  let para = [];
  const flushPara = () => {
    if (!para.length) return;
    nodes.push(el("p", { class: "text", text: para.join("\n") }));
    para = [];
  };
  const flushList = () => {
    if (!list) return;
    nodes.push(list);
    list = null;
  };
  for (const line of lines) {
    const trimmed = line.trim();
    const match = trimmed.match(/^(?:[-•*]|(\d+)[.)])\s+(.*)$/);
    if (match) {
      flushPara();
      if (!list) list = el("ul", { class: "reply-list" });
      const content = match[2];
      const split = content.match(/^([^—–:|]+?)\s*([—–:])\s*(.+)$/);
      const num = match[1] ? el("span", { class: "reply-num", text: `${match[1]}.` }) : null;
      const item = split
        ? el("li", {}, num, el("strong", { text: split[1].trim() }), ` ${split[2]} ${split[3]}`)
        : el("li", {}, num, content);
      list.append(item);
    } else if (!trimmed) {
      flushPara();
      flushList();
    } else {
      flushList();
      para.push(line);
    }
  }
  flushPara();
  flushList();
  container.replaceChildren(...nodes);
}

function traceList(bubble) {
  let box = $(".trace", bubble);
  if (!box) {
    box = el("details", { class: "trace" }, el("summary", { text: "Steps" }), el("ol"));
    const head = $(".msg-head", bubble);
    if (head) head.after(box);
    else bubble.prepend(box);
  }
  return box;
}

export function finishStep(bubble, result) {
  const outcome = [...bubble.querySelectorAll(".trace .outcome")].find((node) => node.textContent === "…");
  if (!outcome) return;
  outcome.className = result.ok ? "outcome ok" : "outcome failed";
  outcome.textContent = result.ok ? "done" : `refused: ${String(result.error || "").replaceAll("_", " ").toLowerCase()}`;
}

export function addStep(bubble, call, result) {
  const box = traceList(bubble);
  const detail = call.arguments?.query || call.arguments?.cuisine || call.arguments?.dish_id
    || call.arguments?.restaurant_id || call.arguments?.order_id || "";
  const item = el("li", {}, (TOOL_LABELS[call.tool] || call.tool) + (detail ? ` (${detail})` : "") + " ",
    el("span", { class: "outcome", text: "…" }));
  $("ol", box).append(item);
  if (result) finishStep(bubble, result);
  $("summary", box).textContent = `What Genie did (${$("ol", box).children.length} steps)`;
}

export function answerButtons(onAnswer, yesLabel = "Yes, place order", noLabel = "No") {
  return el("div", { class: "actions" },
    el("button", { type: "button", class: "btn primary", text: yesLabel, onclick: () => onAnswer("yes") }),
    el("button", { type: "button", class: "btn secondary", text: noLabel, onclick: () => onAnswer("no") }));
}

export function previewCard(preview, onAnswer) {
  const where = [preview.deliver_to.address, preview.deliver_to.city].filter(Boolean).join(", ");
  return el("div", { class: "preview" },
    el("h3", { text: `Your order from ${preview.restaurant.name}` }),
    el("ul", { class: "rows" },
      preview.items.map((item) => el("li", {},
        el("span", { text: `${item.quantity} x ${item.name}` }), el("span", { text: rupees(item.line_total) }))),
      el("li", { class: "total" }, el("span", { text: "Total" }), el("span", { text: rupees(preview.total) }))),
    el("p", { class: "facts", text: `Arrives in about ${preview.eta_minutes} minutes` }),
    el("p", { class: "facts", text: `Deliver to: ${where || "no address on your profile yet"}` }),
    preview.acknowledgement_reasons.map((reason) => el("p", { class: "notice", text: reason.message })),
    answerButtons(onAnswer));
}
