// The side panels: live cart, order tracking and the profile form.
import { $, el, api, rupees } from "./dom.js";

let hooks = { send() {}, note() {} };
export function initPanels(callbacks) { hooks = callbacks; }

// --- cart ---------------------------------------------------------------------

const KIND = { veg: "Vegetarian", egg: "Contains egg", nonveg: "Non-vegetarian" };

export async function refreshCart() {
  try { renderCart(await api("/api/cart")); } catch { /* the next refresh will try again */ }
}

async function changeQuantity(item, quantity) {
  try {
    renderCart(await api(`/api/cart/items/${encodeURIComponent(item.dish_id)}`,
      { method: "PUT", body: { quantity } }));
  } catch (error) {
    hooks.note(error.message);
    refreshCart();
  }
}

export function renderCart(cart) {
  const box = $("#cart");
  if (cart.is_empty) {
    box.replaceChildren(el("div", { class: "empty" },
      el("div", { class: "empty-icon", "aria-hidden": "true", text: "🛒" }),
      el("p", { text: "Your cart is empty." }),
      el("p", { class: "hint", text: "Ask Genie for something and it shows up here." })));
    return;
  }
  const lines = el("ul", { class: "lines" }, cart.items.map((item) => el("li", { class: "line" },
    el("span", { class: `dot ${item.veg_type}`, role: "img", "aria-label": KIND[item.veg_type] || "" }),
    el("span", { text: item.name }),
    el("span", { class: "stepper" },
      el("button", { type: "button", "aria-label": `Remove one ${item.name}`, text: "−",
        onclick: () => changeQuantity(item, item.quantity - 1) }),
      el("span", { text: String(item.quantity) }),
      el("button", { type: "button", "aria-label": `Add one ${item.name}`, text: "+",
        onclick: () => changeQuantity(item, item.quantity + 1) })),
    el("span", { class: "line-total", text: rupees(item.line_total) }))));
  box.replaceChildren(
    el("p", { class: "from" }, "From ", el("strong", { text: cart.restaurant.name })),
    lines,
    el("ul", { class: "rows" },
      el("li", { class: "total" }, el("span", { text: "Total" }), el("span", { text: rupees(cart.total) }))),
    el("p", { class: "facts", text: `Arrives in about ${cart.eta_minutes} minutes` }),
    cart.warnings.map((warning) => el("p", { class: "notice", text: warning })),
    el("button", { type: "button", class: "btn primary wide", text: "Review order",
      disabled: !cart.can_order, onclick: () => hooks.send("place the order") }));
}

// --- order tracking -----------------------------------------------------------

const STAGES = [["PLACED", "Order placed"], ["ACCEPTED", "Restaurant accepted"],
  ["PREPARING", "Being prepared"], ["OUT_FOR_DELIVERY", "Out for delivery"],
  ["DELIVERED", "Delivered"]];
const LABEL = { ...Object.fromEntries(STAGES), CANCELLED: "Cancelled" };
const FINISHED = ["DELIVERED", "CANCELLED"];
let source = null;
let lastStatus = null;

function stopTracking() {
  if (source) source.close();
  source = null;
}

async function cancelOrder(order) {
  try {
    const cancelled = await api(`/api/orders/${encodeURIComponent(order.order_id)}/cancel`, { method: "POST" });
    stopTracking();
    lastStatus = cancelled.status;
    renderOrder(cancelled);
    hooks.note("Order cancelled.");
  } catch (error) {
    hooks.note(error.message);
  }
}

function renderOrder(order) {
  const reached = new Set(order.timeline.filter((step) => step.reached).map((step) => step.status));
  const cancelled = order.status === "CANCELLED";
  $("#order-card").hidden = false;
  $("#order").replaceChildren(
    el("p", {}, el("span", { class: cancelled ? "status cancelled" : "status", text: LABEL[order.status] || order.status })),
    el("p", { class: "facts" }, el("strong", { text: order.restaurant.name }),
      ` · ${order.items.map((item) => `${item.quantity} x ${item.name}`).join(", ")} · ${rupees(order.total)}`),
    el("ol", { class: "steps" }, STAGES.map(([status, label]) =>
      el("li", { class: reached.has(status) ? "reached" : "", text: label }))),
    order.seconds_until_delivered !== null && el("p", { class: "hint",
      text: `Demo clock: about ${order.seconds_until_delivered} seconds to delivery.` }),
    order.can_cancel && el("div", { class: "actions" },
      el("button", { type: "button", class: "btn secondary", text: "Cancel order", onclick: () => cancelOrder(order) })));
}

// Show an order and follow it live. The server pushes each status change.
export function trackOrder(order) {
  stopTracking();
  lastStatus = order.status;
  renderOrder(order);
  if (FINISHED.includes(order.status)) return;
  source = new EventSource(`/api/orders/${encodeURIComponent(order.order_id)}/events`);
  source.addEventListener("status", (event) => {
    const update = JSON.parse(event.data);
    renderOrder(update);
    if (update.status !== lastStatus) {
      lastStatus = update.status;
      hooks.note(`Order update: ${LABEL[update.status] || update.status}.`);
    }
  });
  source.addEventListener("end", stopTracking);
  source.onerror = stopTracking;   // do not let the browser reconnect in a loop
}

export async function resumeOrder() {
  stopTracking();
  $("#order-card").hidden = true;
  try {
    const latest = await api("/api/orders/latest");
    if (!FINISHED.includes(latest.status)) trackOrder(latest);
  } catch { /* no orders yet */ }
}

// --- profile ------------------------------------------------------------------

const form = () => $("#profile-form");

export function fillProfile(profile) {
  const fields = form().elements;
  fields.diet.value = profile.diet;
  if (profile.city) fields.city.value = profile.city;
  fields.address.value = profile.address || "";
  fields.budget.value = profile.budget ?? "";
  const known = new Set();
  for (const box of form().querySelectorAll('input[name="allergen"]')) {
    box.checked = profile.allergens.includes(box.value);
    known.add(box.value);
  }
  fields.other.value = profile.allergens.filter((name) => !known.has(name)).join(", ");
  $("#profile-status").textContent = "";
}

export function initProfileForm() {
  form().addEventListener("submit", async (event) => {
    event.preventDefault();
    const fields = form().elements;
    const status = $("#profile-status");
    const checked = [...form().querySelectorAll('input[name="allergen"]:checked')].map((box) => box.value);
    const other = fields.other.value.split(",").map((name) => name.trim()).filter(Boolean);
    try {
      fillProfile(await api("/api/profile", { method: "PUT", body: {
        diet: fields.diet.value, city: fields.city.value, address: fields.address.value,
        allergens: [...checked, ...other],
        budget: fields.budget.value === "" ? null : Number(fields.budget.value),
      } }));
      status.className = "form-status";
      status.textContent = "Saved. Genie uses this from your next message.";
      refreshCart();
    } catch (error) {
      status.className = "form-status bad";
      status.textContent = error.message;
    }
  });
}
