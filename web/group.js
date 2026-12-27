// Group order panel: start one, join with a code, add your own dishes, and
// (host only) review and place it. The server enforces every rule; this file
// only shows what it says.
import { $, el, api, rupees, confirmDialog } from "./dom.js";
import { prefetchExplore, getCachedRestaurants } from "./panels.js";

const REFRESH_MS = 5000;
const FRESH_MS = 15000;
let hooks = { note() {}, placed() {}, onJoin() {} };
let timer = null;
let current = null;      // the group as the server last described it
let menuFor = null;      // restaurant id the dish list was loaded for
let dishes = [];
let cachedPlaces = null; // cached restaurant list for the start-group dropdown
let groupData = null;    // last GET /api/group payload
let groupLoadedAt = 0;
let groupInFlight = null;
let tabOpened = false;   // lazy-load start UI only when user opens the Group tab
let pending = null;      // {confirmation_id, group} after the host's preview
let told = "";           // the last "it was placed / cancelled" note shown

export function initGroup(callbacks) { hooks = callbacks; }

function ensurePolling() {
  if (timer) return;
  timer = setInterval(() => {
    if (!document.hidden && !pending && current) refresh();
  }, REFRESH_MS);
}

function stopPolling() {
  clearInterval(timer);
  timer = null;
}

// Fill the panel. Lists of nodes are flattened and empty entries dropped.
function put(...children) {
  $("#group").replaceChildren(...children.flat().filter(Boolean));
}

export function clearGroupPlacesCache() {
  cachedPlaces = null;
  groupLoadedAt = 0;
  if (!current && $("#group-start")) $("#group").replaceChildren();
}

export function stopGroup() {
  stopPolling();
  current = null;
  pending = null;
  menuFor = null;
  cachedPlaces = null;
  groupData = null;
  groupLoadedAt = 0;
  groupInFlight = null;
  tabOpened = false;
  $("#group").replaceChildren();
}

async function loadPlaces() {
  if (cachedPlaces) return cachedPlaces;
  const fromExplore = getCachedRestaurants();
  if (fromExplore) {
    cachedPlaces = fromExplore;
    return cachedPlaces;
  }
  const explored = await prefetchExplore();
  if (explored?.restaurants) {
    cachedPlaces = [...explored.restaurants].sort((a, b) => Number(b.rating || 0) - Number(a.rating || 0));
    return cachedPlaces;
  }
  try {
    cachedPlaces = (await api("/api/restaurants?limit=30&sort=rating")).restaurants;
  } catch {
    cachedPlaces = [];
  }
  return cachedPlaces;
}

export async function prefetchGroup() {
  if (groupData && Date.now() - groupLoadedAt < FRESH_MS) return groupData;
  if (groupInFlight) return groupInFlight;
  groupInFlight = api("/api/group")
    .then(async (data) => {
      groupData = data;
      groupLoadedAt = Date.now();
      if (data?.group) await loadMenu(data.group);
      return data;
    })
    .catch(() => null)
    .finally(() => { groupInFlight = null; });
  return groupInFlight;
}

export async function openGroupTab() {
  tabOpened = true;
  if (current) {
    ensurePolling();
    return;
  }
  // Fast path: background/hover prefetch already answered — render in 0 ms!
  if (groupData && Date.now() - groupLoadedAt < FRESH_MS) {
    if (groupData.group) {
      ensurePolling();
      await show(groupData.group);
      return;
    }
    if (cachedPlaces || getCachedRestaurants()) {
      await showStart();
      return;
    }
  }
  // Cold click (within first ~300ms of login): show instant placeholder & fetch in parallel.
  const box = $("#group");
  if (box && !box.children.length) {
    box.replaceChildren(el("p", { class: "hint", text: "Loading group order…" }));
  }
  const [data] = await Promise.all([prefetchGroup(), loadPlaces()]);
  if (!data) {
    await showStart();
    return;
  }
  await applyGroupState(data);
}

export async function startGroup(pendingCode = "") {
  stopGroup();
  if (pendingCode) {
    tabOpened = true;
    try {
      const joined = await api("/api/group/join", { method: "POST", body: { code: pendingCode } });
      if (joined?.group) {
        hooks.note(`Joined group order ${joined.group.code} from ${joined.group.restaurant.name}.`);
        await show(joined.group);
        ensurePolling();
        if (hooks.onJoin) hooks.onJoin();
      }
    } catch (error) {
      hooks.note(error.message);
      await refresh();
    }
  } else {
    // Check once on load in case user is already in an active group; do not fetch
    // restaurants or poll every 5s while not in a group.
    await refresh();
  }
}

async function applyGroupState(data) {
  if (data.group) {
    ensurePolling();
    return show(data.group);
  }
  stopPolling();
  current = null;
  pending = null;
  if (data.last) {
    const key = `${data.last.status}:${data.last.host_name}`;
    if (key !== told && !data.last.was_host) {
      told = key;
      hooks.note(data.last.status === "ORDERED"
        ? `${data.last.host_name} placed the group order.`
        : `${data.last.host_name} cancelled the group order.`);
    }
  }
  if (tabOpened) await showStart();
}

async function refresh() {
  let data;
  try {
    data = await api("/api/group");
    groupData = data;
    groupLoadedAt = Date.now();
  } catch { return; }
  await applyGroupState(data);
}

async function act(work) {
  const problem = $("#group-error");
  if (problem) problem.hidden = true;
  try {
    return await work();
  } catch (error) {
    const box = $("#group-error");
    if (box) { box.textContent = error.message; box.hidden = false; } else hooks.note(error.message);
    return null;
  }
}

// --- not in a group: start one or join one ---------------------------------------

async function showStart() {
  if ($("#group-start")) return;   // already showing; do not wipe what the user is typing
  const places = await loadPlaces();
  const pick = el("select", { id: "group-restaurant" },
    places.map((place) => el("option", { value: place.id, text: `${place.name} · ${place.cuisine}` })));
  const code = el("input", { id: "group-code", maxlength: "6", autocomplete: "off",
    autocapitalize: "characters", placeholder: "e.g. KP7M3X" });
  $("#group").replaceChildren(
    el("p", { class: "hint", text: "Order together: everyone adds their own dishes, and the person who started it places one order." }),
    el("form", { id: "group-start", onsubmit: async (event) => {
      event.preventDefault();
      const made = await act(() => api("/api/group", { method: "POST", body: { restaurant_id: pick.value } }));
      if (made) { ensurePolling(); show(made.group); }
    } },
      el("div", { class: "field" }, el("label", { for: "group-restaurant", text: "Restaurant" }), pick),
      el("button", { type: "submit", class: "btn primary wide", text: "Start a group order", disabled: !places.length })),
    el("form", { id: "group-join", onsubmit: async (event) => {
      event.preventDefault();
      const joined = await act(() => api("/api/group/join", { method: "POST", body: { code: code.value } }));
      if (joined) { ensurePolling(); show(joined.group); }
    } },
      el("div", { class: "field" }, el("label", { for: "group-code", text: "Have a code?" }), code),
      el("button", { type: "submit", class: "btn secondary wide", text: "Join with code" })),
    el("p", { id: "group-error", class: "form-error", role: "alert", hidden: true }));
}

// --- in a group --------------------------------------------------------------------

async function loadMenu(group) {
  if (menuFor === group.restaurant.id) return;
  try {
    const menu = await api("/api/group/menu");
    dishes = menu.dishes.filter((dish) => dish.allowed);   // only what YOU may order
    menuFor = group.restaurant.id;
  } catch { dishes = []; }
}

function memberBlock(member) {
  const title = member.name + (member.is_you ? " (you)" : "") + (member.is_host ? " · host" : "");
  const rows = member.items.map((item) => el("li", { class: "line" },
    el("span", { class: `dot ${item.veg_type}`, "aria-hidden": "true" }),
    el("span", { text: item.name + (item.allowed ? "" : " (cannot be ordered)") }),
    member.is_you
      ? el("span", { class: "stepper" },
        el("button", { type: "button", "aria-label": `Remove one ${item.name}`, text: "−",
          onclick: () => change(item, item.quantity - 1) }),
        el("span", { text: String(item.quantity) }),
        el("button", { type: "button", "aria-label": `Add one ${item.name}`, text: "+",
          onclick: () => change(item, item.quantity + 1) }))
      : el("span", { class: "qty", text: `× ${item.quantity}` }),
    el("span", { class: "line-total", text: rupees(item.line_total) })));
  return el("div", { class: "member" },
    el("p", { class: "member-name" }, el("strong", { text: title }),
      el("span", { text: member.items.length ? rupees(member.subtotal) : "nothing yet" })),
    rows.length ? el("ul", { class: "lines" }, rows) : null);
}

async function change(item, quantity) {
  const changed = await act(() => api(`/api/group/items/${encodeURIComponent(item.dish_id)}`,
    { method: "PUT", body: { quantity } }));
  if (changed) show(changed.group);
}

async function show(group) {
  const picked = $("#group-dish")?.value;
  current = group;
  await loadMenu(group);
  if (pending) return showConfirm();
  const pick = el("select", { id: "group-dish" },
    dishes.map((dish) => el("option", { value: dish.id, text: `${dish.name} · ${rupees(dish.price)}` })));
  if (picked) pick.value = picked;
  const shareUrl = `${location.origin}/?group=${encodeURIComponent(group.code)}`;
  const copyButton = el("button", { type: "button", class: "btn secondary small", text: "Copy invite link",
    onclick: async () => {
      try {
        await navigator.clipboard.writeText(shareUrl);
        copyButton.textContent = "Link copied!";
        setTimeout(() => { copyButton.textContent = "Copy invite link"; }, 2000);
      } catch {
        hooks.note(`Share this link: ${shareUrl}`);
      }
    } });
  put(
    el("p", { class: "from" }, "From ", el("strong", { text: group.restaurant.name })),
    el("div", { class: "group-share" },
      el("p", { class: "group-code" }, "Share code ", el("strong", { text: group.code })),
      copyButton),
    el("p", { class: "hint group-link", text: shareUrl }),
    el("p", { class: "hint", text: `${group.member_count} of ${group.max_members} people. Delivered to ${group.host_name}'s address.` }),
    group.members.map(memberBlock),
    el("form", { id: "group-add", class: "group-add", onsubmit: async (event) => {
      event.preventDefault();
      const added = await act(() => api("/api/group/items", { method: "POST", body: { dish_id: pick.value } }));
      if (added) show(added.group);
    } },
      el("div", { class: "field" }, el("label", { for: "group-dish", text: "Add a dish that fits your profile" }), pick),
      el("button", { type: "submit", class: "btn secondary", text: "Add", disabled: !dishes.length })),
    el("ul", { class: "rows" },
      el("li", { class: "total" }, el("span", { text: "Group total" }), el("span", { text: rupees(group.total) }))),
    group.eta_minutes !== null && el("p", { class: "facts", text: `Arrives in about ${group.eta_minutes} minutes` }),
    group.warnings.map((warning) => el("p", { class: "notice", text: warning })),
    el("p", { id: "group-error", class: "form-error", role: "alert", hidden: true }),
    group.is_host
      ? el("button", { type: "button", class: "btn primary wide", text: "Review group order",
        disabled: !group.can_order, onclick: review })
      : el("p", { class: "hint", text: `Only ${group.host_name} can place this order.` }),
    el("button", { type: "button", class: "btn quiet wide", text: group.is_host ? "Cancel group order" : "Leave group order",
      onclick: leave }));
}

async function leave() {
  const ok = await confirmDialog({
    title: current.is_host ? "Cancel group order?" : "Leave group order?",
    message: current.is_host
      ? "This will cancel the group order for everyone."
      : "You will be removed from this group order.",
    confirmText: current.is_host ? "Cancel order" : "Leave",
    cancelText: "Keep it",
  });
  if (!ok) return;
  const left = await act(() => api("/api/group/leave", { method: "POST" }));
  if (!left) return;
  hooks.note(left.message);
  current = null;
  groupData = { group: null };
  groupLoadedAt = Date.now();
  $("#group").replaceChildren();
  showStart();
}

// --- the host reviews, then says yes ----------------------------------------------

async function review() {
  const previewed = await act(() => api("/api/group/preview", { method: "POST" }));
  if (!previewed) return;
  pending = { confirmation_id: previewed.confirmation_id, group: previewed.group, asked: false };
  showConfirm();
}

function showConfirm() {
  const group = pending.group;
  const where = [group.deliver_to.address, group.deliver_to.city].filter(Boolean).join(", ");
  const second = pending.asked;   // an order over the limit needs a second, explicit yes
  $("#group").replaceChildren(
    el("div", { class: "preview" },
      el("h3", { text: `Group order from ${group.restaurant.name}` }),
      el("ul", { class: "rows" },
        group.members.filter((member) => member.items.length).map((member) => el("li", {},
          el("span", { text: `${member.name}: ${member.items.map((item) => `${item.quantity} x ${item.name}`).join(", ")}` }),
          el("span", { text: rupees(member.subtotal) }))),
        el("li", { class: "total" }, el("span", { text: "Total" }), el("span", { text: rupees(group.total) }))),
      el("p", { class: "facts", text: `Arrives in about ${group.eta_minutes} minutes` }),
      el("p", { class: "facts", text: `Deliver to: ${where || "no address on your profile yet"}` }),
      group.acknowledgement_reasons.map((reason) => el("p", { class: "notice", text: reason.message })),
      el("p", { id: "group-error", class: "form-error", role: "alert", hidden: true }),
      el("div", { class: "actions" },
        el("button", { type: "button", class: "btn primary",
          text: second ? "Yes, place it anyway" : "Yes, place group order", onclick: place }),
        el("button", { type: "button", class: "btn secondary", text: "Not yet",
          onclick: () => { pending = null; show(current); } }))));
}

async function place() {
  if (pending.group.requires_acknowledgement && !pending.asked) {
    pending.asked = true;
    return showConfirm();
  }
  try {
    const order = await api("/api/group/place", { method: "POST", body: {
      confirmation_id: pending.confirmation_id, acknowledge_high_value: pending.asked } });
    pending = null;
    current = null;
    groupData = { group: null };
    groupLoadedAt = Date.now();
    $("#group").replaceChildren();
    hooks.note("Group order placed.");
    hooks.placed(order);
    showStart();
  } catch (error) {
    pending = null;
    hooks.note(error.message);
    refresh();
  }
}
