// The side panels: live cart, order tracking, past orders and the profile form.
import { $, el, api, rupees, confirmDialog } from "./dom.js";

let hooks = { send() {}, note() {}, onTrack() {}, onProfileSaved() {}, onGroupClick() {}, onCartUpdated() {} };
let cartEventsHydrated = false;
const seenGroupEventIds = new Set();

export function resetCartEvents() {
  cartEventsHydrated = false;
  seenGroupEventIds.clear();
}

export function initPanels(callbacks) {
  hooks = callbacks;
  $("#cart-clear")?.addEventListener("click", async () => {
    try {
      renderCart(await api("/api/cart", { method: "DELETE" }));
      hooks.note("Cart cleared.");
    } catch (error) {
      hooks.note(error.message);
    }
  });
}

// --- cart ---------------------------------------------------------------------

const KIND = { veg: "Vegetarian", egg: "Contains egg", nonveg: "Non-vegetarian" };
const DIET_LABELS = { veg: "Vegetarian", jain: "Jain", eggetarian: "Eggetarian", nonveg: "Non-veg" };
const EXPLORE_CUISINES = ["All", "North Indian", "South Indian", "Biryani", "Chinese", "Desserts", "Street Food", "Healthy"];
const CRAVING_CARDS = {
  dosa: { title: "Masala Dosa", sub: "Crispy South Indian", img: "/static/img/dosa.jpg", prompt: "Order masala dosa under ₹350" },
  paneer: { title: "Spicy Paneer", sub: "Rich North Indian", img: "/static/img/paneer.jpg", prompt: "Something spicy with paneer under ₹350" },
  desserts: { title: "Desserts", sub: "Sweet under ₹200", img: "/static/img/desserts.jpg", prompt: "A dessert under ₹200" },
  biryani: { title: "Biryani", sub: "Fragrant & hearty", img: "/static/img/biryani.jpg", prompt: "Order biryani under ₹350" },
  streetfood: { title: "Street Food", sub: "Spicy & crispy", img: "/static/img/streetfood.jpg", prompt: "Order vada pav under ₹250" },
};
const CITY_CRAVINGS = {
  Bengaluru: ["dosa", "paneer", "desserts"],
  Pune: ["dosa", "paneer", "desserts"],
  Delhi: ["streetfood", "paneer", "desserts"],
  Hyderabad: ["biryani", "paneer", "dosa"],
  Mumbai: ["biryani", "paneer", "dosa"],
  Chennai: ["biryani", "paneer", "dosa"],
};

function prefIcon(kind) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.9");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("class", `sg-ico ${kind}`);
  svg.setAttribute("aria-hidden", "true");
  const paths = {
    diet: [
      "M11 20A7 7 0 0 1 9.8 6.1C15.5 5 17 4.48 19 2c1 2 2 4.18 2 8 0 5.5-4.78 10-10 10Z",
      "M2 21c0-3 1.85-5.36 5.08-6C9.5 14.52 12 13 13 12",
    ],
    allergies: [
      "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z",
      "M12 8v4",
      "M12 16h.01",
    ],
    budget: [
      "M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1",
      "M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4",
    ],
    city: [
      "M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z",
      "M12 10a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z",
    ],
  }[kind] || [];
  for (const d of paths) {
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

export async function refreshCart() {
  try { renderCart(await api("/api/cart")); } catch { /* the next refresh will try again */ }
}

async function changeQuantity(item, quantity) {
  try {
    const updated = await api(`/api/cart/items/${encodeURIComponent(item.dish_id)}`,
      { method: "PUT", body: { quantity } });
    renderCart(updated);
    if (quantity <= 0) {
      hooks.note(`Cart updated: Removed ${item.name} from your cart.`);
    } else {
      const line = (updated.items || []).find((row) => row.dish_id === item.dish_id);
      const priceText = line ? ` (${rupees(line.line_total)})` : "";
      hooks.note(`Cart updated: ${item.name} quantity changed to ${quantity}${priceText}.`);
    }
  } catch (error) {
    hooks.note(error.message);
    refreshCart();
  }
}

function announceGroupEvents(cart) {
  const events = cart?.group_events || [];
  if (!cartEventsHydrated) {
    for (const ev of events) seenGroupEventIds.add(ev.id);
    cartEventsHydrated = true;
    return;
  }
  for (const ev of events) {
    if (seenGroupEventIds.has(ev.id)) continue;
    seenGroupEventIds.add(ev.id);
    const who = ev.actor_name || "A friend";
    const qty = ev.quantity || 1;
    hooks.note(`${who} added ${qty} × ${ev.dish_name} to your group cart.`);
  }
}

export function renderCart(cart) {
  const box = $("#cart");
  const count = cart.is_empty ? 0 : cart.items.reduce((sum, item) => sum + item.quantity, 0);
  const badge = $("#cart-count");
  if (badge) badge.textContent = String(count);
  const clearBtn = $("#cart-clear");
  if (clearBtn) clearBtn.hidden = cart.is_empty;
  announceGroupEvents(cart);
  if (hooks.onCartUpdated) hooks.onCartUpdated(cart);

  if (cart.is_empty) {
    box.replaceChildren(el("div", { class: "empty" },
      el("img", {
        class: "empty-cart-img",
        src: "/static/img/empty-cart.png",
        alt: "",
        width: "108",
        height: "103",
        decoding: "async",
      }),
      el("p", { class: "empty-title", text: "Your cart is empty" }),
      el("p", { class: "hint", text: "Ask Genie for a recommendation or explore nearby restaurants." })));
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
  const subMeta = [
    cart.eta_minutes ? `${cart.eta_minutes} min` : "",
    cart.restaurant.city || "",
  ].filter(Boolean).join(" · ");
  const groupBtn = el("button", {
    type: "button",
    class: cart.group_active ? "group-trigger active" : "group-trigger",
    onclick: () => hooks.onGroupClick && hooks.onGroupClick(cart),
  },
    cart.group_active ? el("span", { class: "group-live-dot", "aria-hidden": "true" }) : null,
    cart.group_active ? "Manage group order" : "Invite friends to add dishes");
  box.replaceChildren(...[
    el("div", { class: "cart-rest-head" },
      el("p", { class: "from" }, el("strong", { text: cart.restaurant.name })),
      subMeta ? el("p", { class: "facts", text: subMeta }) : null),
    lines,
    el("ul", { class: "rows" },
      el("li", { class: "total" }, el("span", { text: "Total" }), el("span", { text: rupees(cart.total) }))),
    ...(cart.warnings || []).map((warning) => el("p", { class: "notice", text: warning })),
    el("button", { type: "button", class: "btn primary wide pill-btn", text: "Review order",
      disabled: !cart.can_order, onclick: () => hooks.send("place the order") }),
    groupBtn,
  ].filter(Boolean));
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

function orderLabel(order) {
  const items = (order.items || [])
    .map((item) => `${item.quantity > 1 ? `${item.quantity} × ` : ""}${item.name}`)
    .join(", ");
  const who = order.restaurant?.name || "your restaurant";
  const parts = [items ? `${items} from ${who}` : who];
  if (order.order_id) parts.push(order.order_id);
  return parts.join(" · ");
}

async function cancelOrder(order) {
  const confirmed = await confirmDialog({
    title: "Cancel this order?",
    message: `${orderLabel(order)} (${rupees(order.total)}) will be cancelled.`,
    confirmText: "Cancel order",
    cancelText: "Keep order",
  });
  if (!confirmed) return;
  try {
    const cancelled = await api(`/api/orders/${encodeURIComponent(order.order_id)}/cancel`, { method: "POST" });
    stopTracking();
    lastStatus = cancelled.status;
    renderOrder(cancelled);
    hooks.note(`Order cancelled (${orderLabel(cancelled)}).`);
    clearOrdersCache();
    refreshOrders();
  } catch (error) {
    hooks.note(error.message);
  }
}

function renderOrder(order) {
  const reached = new Set(order.timeline.filter((step) => step.reached).map((step) => step.status));
  const cancelled = order.status === "CANCELLED";
  $("#order-card").hidden = false;
  $("#order").replaceChildren(...[
    el("p", {},
      el("span", { class: cancelled ? "status cancelled" : "status", text: LABEL[order.status] || order.status }),
      order.order_id && el("span", { class: "hint", text: ` · ${order.order_id}` })),
    el("p", { class: "facts" }, el("strong", { text: order.restaurant.name }),
      ` · ${order.items.map((item) => `${item.quantity} x ${item.name}`).join(", ")} · ${rupees(order.total)}`),
    el("ol", { class: "steps" }, STAGES.map(([status, label]) =>
      el("li", { class: reached.has(status) ? "reached" : "", text: label }))),
    order.seconds_until_delivered !== null && el("p", { class: "hint",
      text: `Demo clock: about ${order.seconds_until_delivered} seconds to delivery.` }),
    order.can_cancel && el("div", { class: "actions" },
      el("button", { type: "button", class: "btn secondary", text: "Cancel order", onclick: () => cancelOrder(order) })),
  ].filter(Boolean));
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
      hooks.note(`Order update (${orderLabel(update)}): ${LABEL[update.status] || update.status}.`);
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

// --- past orders view ---------------------------------------------------------

function formatPlacedAt(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
  } catch {
    return "";
  }
}

let cachedOrders = null;
let cachedOrdersAt = 0;
let ordersInFlight = null;
const FRESH_MS = 15000;

export function clearOrdersCache() {
  cachedOrders = null;
  cachedOrdersAt = 0;
}

function renderOrdersList(list, items) {
  if (!items.length) {
    list.replaceChildren(el("div", { class: "order-row" },
      el("div", { class: "order-row-main" },
        el("div", { class: "order-row-dishes", text: "No past orders yet" }),
        el("div", { class: "order-row-meta", text: "Ask Genie for something tasty and your orders will appear here." }))));
    return;
  }
  list.replaceChildren(...items.map((order) => {
    const dishes = order.items.map((item) => `${item.name}${item.quantity > 1 ? ` × ${item.quantity}` : ""}`).join(", ");
    const when = formatPlacedAt(order.placed_at);
    const meta = [order.restaurant.name, when, order.order_id].filter(Boolean).join(" · ");
    const active = !FINISHED.includes(order.status);
    return el("div", { class: "order-row" },
      el("div", { class: "order-row-main" },
        el("div", { class: "order-row-dishes", text: dishes || order.restaurant.name }),
        el("div", { class: "order-row-meta", text: meta })),
      el("div", { class: "order-row-right" },
        el("div", { class: "order-row-price", text: rupees(order.total) }),
        el("div", { class: "order-row-state", text: LABEL[order.status] || order.status })),
      active && el("div", { class: "order-row-actions" },
        el("button", { type: "button", class: "btn secondary small", text: "Track live",
          onclick: () => { trackOrder(order); hooks.onTrack(); } }),
        order.can_cancel && el("button", { type: "button", class: "btn danger-outline small", text: "Cancel order",
          onclick: () => cancelOrder(order) })));
  }));
}

export async function prefetchOrders() {
  if (cachedOrders && Date.now() - cachedOrdersAt < FRESH_MS) return cachedOrders;
  if (ordersInFlight) return ordersInFlight;
  ordersInFlight = api("/api/orders")
    .then((data) => {
      cachedOrders = data.orders || [];
      cachedOrdersAt = Date.now();
      return cachedOrders;
    })
    .catch(() => null)
    .finally(() => { ordersInFlight = null; });
  return ordersInFlight;
}

export async function refreshOrders({ force = false } = {}) {
  const list = $("#orders-list");
  if (!list) return;
  if (cachedOrders) {
    renderOrdersList(list, cachedOrders);
    if (!force && Date.now() - cachedOrdersAt < FRESH_MS) return;
  } else {
    list.replaceChildren(el("p", { class: "hint", text: "Loading past orders…" }));
  }
  const fresh = await prefetchOrders();
  if (fresh) {
    renderOrdersList(list, fresh);
  } else if (!cachedOrders) {
    list.replaceChildren(el("p", { class: "hint", text: "Could not load past orders right now." }));
  }
}

// --- profile ------------------------------------------------------------------

const form = () => $("#profile-form");
let profileStatusTimer = null;
let profileSaveBtnTimer = null;

export function clearProfileStatus() {
  clearTimeout(profileStatusTimer);
  profileStatusTimer = null;
  clearTimeout(profileSaveBtnTimer);
  profileSaveBtnTimer = null;
  const status = $("#profile-status");
  if (status) {
    status.className = "form-status";
    status.textContent = "";
  }
  const saveBtn = $("#profile-save");
  if (saveBtn) saveBtn.textContent = "Save profile";
}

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
  clearProfileStatus();
  renderSafeguards(profile);
}

export function renderCravings(city) {
  const box = $("#cravings");
  if (!box) return;
  const keys = CITY_CRAVINGS[city] || CITY_CRAVINGS.Bengaluru;
  box.replaceChildren(...keys.map((key) => {
    const card = CRAVING_CARDS[key];
    return el("button", {
      type: "button",
      class: "craving-card",
      "data-craving": card.prompt,
      onclick: () => hooks.send(card.prompt),
    },
      el("img", { src: card.img, alt: "", loading: "eager" }),
      el("span", { class: "craving-label" },
        el("strong", { text: card.title }),
        el("span", { text: card.sub })));
  }));
}

export function renderSafeguards(profile) {
  const list = $("#safeguards-list");
  if (!list || !profile) return;
  const diet = DIET_LABELS[profile.diet] || profile.diet || "Non-veg";
  const allergens = (profile.allergens || []).length
    ? profile.allergens.map((a) => a.replaceAll("_", " ")).join(", ")
    : "None";
  const budget = profile.budget ? rupees(profile.budget) : "No cap";
  const city = profile.city || "Bengaluru";
  const topCity = $("#topbar-city-name");
  if (topCity) topCity.textContent = city;
  renderCravings(city);
  list.replaceChildren(
    el("div", { class: "sg-row" },
      el("dt", {}, prefIcon("diet"), "Diet"),
      el("dd", { text: diet })),
    el("div", { class: "sg-row" },
      el("dt", {}, prefIcon("allergies"), "Allergies"),
      el("dd", { text: allergens, title: allergens })),
    el("div", { class: "sg-row" },
      el("dt", {}, prefIcon("budget"), "Budget"),
      el("dd", { text: budget })),
    el("div", { class: "sg-row" },
      el("dt", {}, prefIcon("city"), "City"),
      el("dd", { text: city })));
}

// --- Explore nearby view ------------------------------------------------------

let exploreCuisine = "All";
let exploreQuery = "";
let exploreTimer = null;
let exploreAllData = null;
let exploreAllAt = 0;
let exploreInFlight = null;
const exploreQueryCache = new Map();

export function clearExploreCache() {
  exploreAllData = null;
  exploreAllAt = 0;
  exploreQueryCache.clear();
}

export function getCachedRestaurants() {
  if (!exploreAllData?.restaurants) return null;
  return [...exploreAllData.restaurants].sort((a, b) => Number(b.rating || 0) - Number(a.rating || 0));
}

function renderExplorePills() {
  const box = $("#explore-cuisines");
  if (!box) return;
  box.replaceChildren(...EXPLORE_CUISINES.map((cuisine) =>
    el("button", {
      type: "button",
      class: cuisine === exploreCuisine ? "cuisine-pill active" : "cuisine-pill",
      text: cuisine,
      onclick: () => { exploreCuisine = cuisine; renderExplorePills(); refreshExplore(); },
    })));
}

export function initExplore() {
  renderExplorePills();
  const input = $("#explore-search");
  if (!input) return;
  input.addEventListener("input", () => {
    exploreQuery = input.value.trim();
    clearTimeout(exploreTimer);
    // Filter locally right away when we already have all open city restaurants.
    if (exploreAllData && !exploreQuery) {
      refreshExplore();
      return;
    }
    exploreTimer = setTimeout(refreshExplore, 180);
  });
}

function filterExploreLocally(data, cuisine, query) {
  let list = data.restaurants || [];
  if (cuisine && cuisine !== "All") {
    const target = cuisine.toLowerCase();
    list = list.filter((r) => String(r.cuisine || "").toLowerCase() === target);
  }
  if (query) {
    const q = query.toLowerCase();
    list = list.filter((r) =>
      String(r.name || "").toLowerCase().includes(q)
      || String(r.cuisine || "").toLowerCase().includes(q)
      || (r.top_matching_dishes || []).some((d) => String(d.name || "").toLowerCase().includes(q)));
  }
  return { ...data, restaurants: list };
}

function renderExploreResults(list, data) {
  const sub = $("#explore-sub");
  if (sub && data.city) {
    sub.textContent = `Open in ${data.city} · filtered automatically for your diet and allergens.`;
  }
  const items = data.restaurants || [];
  if (!items.length) {
    list.replaceChildren(el("p", { class: "hint", text: "No open restaurants matched that filter for your profile." }));
    return;
  }
  list.replaceChildren(...items.map((rest) => {
    const topDish = (rest.top_matching_dishes || [])[0];
    const meta = [rest.cuisine, rest.eta_minutes ? `${rest.eta_minutes} min` : "", rest.distance_km ? `${rest.distance_km} km` : ""]
      .filter(Boolean).join(" · ");
    return el("article", { class: "rest-card" },
      el("div", { class: "rest-top" },
        el("div", { class: "rest-name", text: rest.name }),
        el("span", { class: "rest-rating", text: `${Number(rest.rating).toFixed(1)} ★` })),
      el("div", { class: "rest-meta", text: meta }),
      topDish && el("div", { class: "rest-dish" },
        el("strong", { text: topDish.name }),
        el("span", { text: rupees(topDish.price) })),
      el("div", { class: "rest-actions" },
        el("button", {
          type: "button", class: "btn primary small", text: "Order with Genie",
          onclick: () => hooks.send(`Order from ${rest.name}`),
        }),
        el("button", {
          type: "button", class: "btn secondary small", text: "See menu",
          onclick: () => hooks.send(`Show me the menu for ${rest.name}`),
        })));
  }));
}

export async function prefetchExplore() {
  if (exploreAllData && Date.now() - exploreAllAt < 60000) return exploreAllData;
  if (exploreInFlight) return exploreInFlight;
  // Every city has ~18-25 open restaurants; fetching limit=50 once makes all cuisine switches 0 ms.
  exploreInFlight = api("/api/restaurants?limit=50")
    .then((data) => {
      exploreAllData = data;
      exploreAllAt = Date.now();
      return data;
    })
    .catch(() => null)
    .finally(() => { exploreInFlight = null; });
  return exploreInFlight;
}

export async function refreshExplore() {
  const list = $("#explore-list");
  if (!list) return;
  const cuisine = exploreCuisine;
  const query = exploreQuery;

  // Fast path: filter cached city restaurants instantaneously (0 ms, zero network calls for cuisine pills!).
  if (!query) {
    if (exploreAllData) {
      renderExploreResults(list, filterExploreLocally(exploreAllData, cuisine, ""));
      if (Date.now() - exploreAllAt < 60000) return;
    } else {
      list.replaceChildren(el("p", { class: "hint", text: "Finding open restaurants for your profile…" }));
    }
    const fresh = await prefetchExplore();
    if (fresh && exploreCuisine === cuisine && !exploreQuery) {
      renderExploreResults(list, filterExploreLocally(fresh, cuisine, ""));
    } else if (!exploreAllData) {
      list.replaceChildren(el("p", { class: "hint", text: "Could not load restaurants right now." }));
    }
    return;
  }

  // Search query: show local matches immediately, then refine against full dish catalogue.
  const key = `${cuisine}|${query.toLowerCase()}`;
  const cached = exploreQueryCache.get(key);
  if (cached) {
    renderExploreResults(list, cached);
    return;
  }
  if (exploreAllData) {
    const local = filterExploreLocally(exploreAllData, cuisine, query);
    if (local.restaurants.length) renderExploreResults(list, local);
    else list.replaceChildren(el("p", { class: "hint", text: "Searching all dishes…" }));
  } else {
    list.replaceChildren(el("p", { class: "hint", text: "Searching all dishes…" }));
  }
  const params = new URLSearchParams({ limit: "24", query });
  if (cuisine && cuisine !== "All") params.set("cuisine", cuisine);
  try {
    const data = await api(`/api/restaurants?${params.toString()}`);
    exploreQueryCache.set(key, data);
    if (exploreCuisine === cuisine && exploreQuery === query) {
      renderExploreResults(list, data);
    }
  } catch {
    if (!exploreAllData) list.replaceChildren(el("p", { class: "hint", text: "Could not load restaurants right now." }));
  }
}

export function initProfileForm() {
  form().addEventListener("input", clearProfileStatus);
  form().addEventListener("change", clearProfileStatus);
  form().addEventListener("submit", async (event) => {
    event.preventDefault();
    const fields = form().elements;
    const status = $("#profile-status");
    const saveBtn = $("#profile-save");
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
      profileStatusTimer = setTimeout(() => {
        status.textContent = "";
        profileStatusTimer = null;
      }, 4000);
      if (saveBtn) {
        saveBtn.textContent = "Saved ✓";
        profileSaveBtnTimer = setTimeout(() => {
          saveBtn.textContent = "Save profile";
          profileSaveBtnTimer = null;
        }, 2000);
      }
      refreshCart();
      if (hooks.onProfileSaved) hooks.onProfileSaved();
    } catch (error) {
      clearProfileStatus();
      status.className = "form-status bad";
      status.textContent = error.message;
    }
  });
}
