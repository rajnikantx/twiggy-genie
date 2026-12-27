// Chat message rendering: formatted text/lists, collapsible tool traces, and order preview cards.
// Every string is placed with textContent (via el()), never as HTML.
import { $, el, rupees } from "./dom.js";

export const TOOL_LABELS = {
  search_restaurants: "Search restaurants", get_menu: "Check menu",
  add_to_cart: "Add to cart", update_cart_item: "Update cart",
  remove_from_cart: "Remove from cart", clear_cart: "Clear cart",
  view_cart: "View cart", preview_order: "Preview order",
  place_order: "Place order", track_order: "Track order",
  cancel_order: "Cancel order", get_order_history: "Order history",
  get_profile: "Check profile", get_suggestions: "Get suggestions",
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
    box = el("details", { class: "trace" },
      el("summary", { class: "trace-summary" },
        el("span", { class: "trace-summary-text", text: "Tool calls" }),
        el("span", { class: "trace-summary-ms" })),
      el("ol", { class: "trace-list" }));
    const head = $(".msg-head", bubble);
    if (head) head.after(box);
    else bubble.prepend(box);
  }
  return box;
}

function updateTraceHeader(box) {
  const rows = [...box.querySelectorAll(".trace-row")];
  const count = rows.length;
  const lastLabel = rows[count - 1]?.dataset.label || "";
  const heading = `${count} ${count === 1 ? "tool call" : "tool calls"}${lastLabel ? ` · ${lastLabel}` : ""}`;
  $(".trace-summary-text", box).textContent = heading;
  let totalMs = 0;
  let hasMs = false;
  let running = false;
  for (const row of rows) {
    if (row.dataset.state === "running") running = true;
    const ms = Number(row.dataset.ms);
    if (Number.isFinite(ms) && row.dataset.ms !== "") {
      totalMs += ms;
      hasMs = true;
    }
  }
  const msBox = $(".trace-summary-ms", box);
  msBox.textContent = running ? "running…" : (hasMs ? `${totalMs} ms` : "");
}

function formatRefusal(errorCode) {
  const clean = String(errorCode || "error").replaceAll("_", " ").toLowerCase();
  return `Blocked · ${clean}`;
}

export function finishStep(bubble, result) {
  const box = $(".trace", bubble);
  if (!box) return;
  const row = [...box.querySelectorAll(".trace-row")].find((node) => node.dataset.state === "running");
  if (!row) return;
  const ok = Boolean(result.ok);
  row.dataset.state = ok ? "ok" : "failed";
  const dot = $(".trace-dot", row);
  if (dot) dot.className = `trace-dot ${ok ? "ok" : "failed"}`;
  const outcome = $(".trace-result", row);
  if (outcome) {
    outcome.className = `trace-result ${ok ? "ok" : "failed"}`;
    outcome.textContent = ok
      ? (result.summary || "Done")
      : formatRefusal(result.error);
  }
  const msEl = $(".trace-ms", row);
  if (typeof result.duration_ms === "number" && Number.isFinite(result.duration_ms)) {
    row.dataset.ms = String(Math.round(result.duration_ms));
    if (msEl) msEl.textContent = `${Math.round(result.duration_ms)} ms`;
  } else if (msEl) {
    msEl.textContent = "";
  }
  updateTraceHeader(box);
}

export function addStep(bubble, call, result) {
  const box = traceList(bubble);
  const label = TOOL_LABELS[call.tool] || call.tool;
  const arg = call.arguments?.query || call.arguments?.cuisine || call.arguments?.dish_id
    || call.arguments?.restaurant_id || call.arguments?.order_id || "";
  const row = el("li", { class: "trace-row", "data-state": "running", "data-label": label, "data-ms": "" },
    el("div", { class: "trace-main" },
      el("span", { class: "trace-dot running", "aria-hidden": "true" }),
      el("span", { class: "trace-label", text: label }),
      arg ? el("span", { class: "trace-arg", text: String(arg) }) : null,
      el("span", { class: "trace-sep", text: "·", "aria-hidden": "true" }),
      el("span", { class: "trace-result running", text: "running…" })),
    el("div", { class: "trace-meta" },
      el("code", { class: "trace-tool", text: call.tool }),
      el("span", { class: "trace-ms", text: "…" })));
  $(".trace-list", box).append(row);
  if (result) finishStep(bubble, result);
  else updateTraceHeader(box);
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
