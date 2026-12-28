// Unified Group Order flow attached directly to the host's cart via #join=<secret>.
// Host clicks "Invite friends to add dishes" / "Manage group order" inside Your cart;
// friends open /#join=<secret> (no login required) and add eligible dishes straight
// into the host's shared cart.
import { $, el, api, rupees, showToast } from "./dom.js";

const POLL_MS = 4000;
const FRIEND_NAME_KEY = "twiggy.friendName";
const KIND = { veg: "Vegetarian", egg: "Contains egg", nonveg: "Non-vegetarian" };
const HELPER_COPY = "Anyone with this link can add dishes from the same restaurant for 30 minutes. "
  + "Your limits still apply. Only you can place the order.";

let hooks = { onCartChanged() {}, onPollCart() {} };
let pollTimer = null;
let modalsWired = false;

export function initGroup(callbacks) {
  hooks = callbacks;
  if (modalsWired) return;
  modalsWired = true;
  const gModal = $("#group-modal");
  const jModal = $("#join-modal");
  $("#group-modal-close")?.addEventListener("click", () => gModal?.close());
  $("#join-modal-close")?.addEventListener("click", () => jModal?.close());
  gModal?.addEventListener("click", (event) => { if (event.target === gModal) gModal.close(); });
  jModal?.addEventListener("click", (event) => { if (event.target === jModal) jModal.close(); });
}

export function syncGroupPolling(isActive) {
  if (isActive) {
    if (pollTimer) return;
    pollTimer = setInterval(() => {
      if (!document.hidden) hooks.onPollCart();
    }, POLL_MS);
  } else {
    stopGroup();
  }
}

export function stopGroup() {
  clearInterval(pollTimer);
  pollTimer = null;
}

// --- Host modal: create / copy / replace / stop sharing ----------------------

function renderShareLinkView(secret) {
  const url = `${location.origin}/#join=${secret}`;
  const input = el("input", {
    id: "group-link-input",
    class: "group-link-input",
    type: "text",
    readonly: true,
    value: url,
    "aria-label": "Private invite link",
    onclick: () => input.select(),
  });
  const copyBtn = el("button", {
    type: "button",
    class: "btn primary wide pill-btn",
    text: "Copy link",
    onclick: async () => {
      try {
        await navigator.clipboard.writeText(url);
        copyBtn.textContent = "Copied ✓";
        showToast("Invite link copied!");
        setTimeout(() => { copyBtn.textContent = "Copy link"; }, 2000);
      } catch {
        input.select();
        showToast("Select and copy the link above.");
      }
    },
  });
  const stopBtn = el("button", {
    type: "button",
    class: "btn secondary wide pill-btn",
    text: "Stop sharing",
    onclick: () => stopSharing(stopBtn),
  });
  $("#group-modal-body").replaceChildren(
    el("p", { class: "modal-msg", text: HELPER_COPY }),
    el("div", { class: "mcp-field" },
      el("span", { class: "mcp-label", text: "Private invite link" }),
      input),
    el("div", { class: "group-modal-stack" }, copyBtn, stopBtn));
}

async function createOrRotate(triggerBtn) {
  const errorBox = $("#group-modal-error");
  if (errorBox) errorBox.hidden = true;
  triggerBtn.disabled = true;
  const originalText = triggerBtn.textContent;
  triggerBtn.textContent = "Creating link…";
  try {
    const res = await api("/api/cart/invite", { method: "POST" });
    renderShareLinkView(res.secret);
    hooks.onCartChanged();
  } catch (error) {
    triggerBtn.disabled = false;
    triggerBtn.textContent = originalText;
    if (errorBox) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    } else {
      showToast(error.message);
    }
  }
}

async function stopSharing(triggerBtn) {
  triggerBtn.disabled = true;
  try {
    await api("/api/cart/invite", { method: "DELETE" });
    stopGroup();
    $("#group-modal")?.close();
    hooks.onCartChanged();
    showToast("Sharing stopped. All items remain in your cart.");
  } catch (error) {
    triggerBtn.disabled = false;
    showToast(error.message);
  }
}

export function openGroupModal(cart) {
  const modal = $("#group-modal");
  const body = $("#group-modal-body");
  if (!modal || !body) return;
  const err = el("p", { id: "group-modal-error", class: "form-error", role: "alert", hidden: true });
  if (cart?.group_active) {
    const replaceBtn = el("button", {
      type: "button",
      class: "btn primary wide pill-btn",
      text: "Replace current link",
      onclick: () => createOrRotate(replaceBtn),
    });
    const stopBtn = el("button", {
      type: "button",
      class: "btn secondary wide pill-btn",
      text: "Stop sharing",
      onclick: () => stopSharing(stopBtn),
    });
    body.replaceChildren(
      el("p", { class: "modal-msg", text: HELPER_COPY }),
      el("p", { class: "hint", text: "Sharing is active for this cart. Create a new link to share again (replaces the old link), or stop sharing." }),
      err,
      el("div", { class: "group-modal-stack" }, replaceBtn, stopBtn));
  } else {
    const createBtn = el("button", {
      type: "button",
      class: "btn primary wide pill-btn",
      text: "Create invite link",
      onclick: () => createOrRotate(createBtn),
    });
    body.replaceChildren(
      el("p", { class: "modal-msg", text: HELPER_COPY }),
      err,
      el("div", { class: "group-modal-stack" }, createBtn));
  }
  if (typeof modal.showModal === "function" && !modal.open) modal.showModal();
}

// --- Friend flow: opening /#join=<secret> (no sign-in required) --------------

function extractJoinSecret() {
  const hash = (location.hash || "").replace(/^#/, "");
  if (hash) {
    const hashParams = new URLSearchParams(hash);
    const fromHash = (hashParams.get("join") || "").trim();
    if (fromHash) return fromHash;
  }
  const searchParams = new URLSearchParams(location.search);
  const fromQuery = (searchParams.get("join") || "").trim();
  return fromQuery || "";
}

function scrubJoinUrl() {
  const params = new URLSearchParams(location.search);
  params.delete("join");
  const qs = params.toString();
  history.replaceState(null, "", location.pathname + (qs ? `?${qs}` : ""));
}

function renderJoinModal(secret, data) {
  const modal = $("#join-modal");
  const body = $("#join-modal-body");
  if (!modal || !body) return;

  const rest = data.restaurant;
  const subParts = [`${rest.name} · ${rest.city}`];
  if (data.host_name) subParts.push(`Shared by ${data.host_name}`);
  if (data.remaining_budget !== null && data.remaining_budget !== undefined) {
    subParts.push(`Up to ${rupees(data.remaining_budget)} left`);
  }

  const allItems = data.items || [];
  const listBox = el("div", { class: "join-list" });
  const errBox = el("p", { class: "form-error", role: "alert", hidden: true });
  const savedName = (localStorage.getItem(FRIEND_NAME_KEY) || $("#who")?.textContent || "").trim();
  const nameInput = el("input", {
    id: "join-friend-name",
    type: "text",
    maxlength: "40",
    autocomplete: "name",
    placeholder: "Your name (e.g. Aarav)",
    value: savedName,
    oninput: () => {
      try { localStorage.setItem(FRIEND_NAME_KEY, nameInput.value.trim()); } catch { /* quota */ }
    },
  });
  const nameField = el("div", { class: "join-name-row" },
    el("label", { for: "join-friend-name", class: "mcp-label", text: "Your name (shown in host's chat)" }),
    nameInput);

  const renderRows = (query = "") => {
    const q = query.trim().toLowerCase();
    const filtered = q
      ? allItems.filter((item) => item.name.toLowerCase().includes(q))
      : allItems;
    if (!filtered.length) {
      listBox.replaceChildren(el("p", {
        class: "join-empty",
        text: allItems.length
          ? "No dishes matched that search."
          : "No shared menu options fit the remaining budget and restrictions.",
      }));
      return;
    }
    listBox.replaceChildren(...filtered.map((item) => {
      const allergens = (item.allergens || []).length
        ? item.allergens.map((a) => a.replaceAll("_", " ")).join(", ")
        : "No listed allergens";
      const qtySelect = el("select", {
        class: "join-qty",
        "aria-label": `Quantity for ${item.name}`,
      }, [1, 2, 3, 4, 5].map((n) => el("option", { value: String(n), text: `×${n}` })));
      const addBtn = el("button", {
        type: "button",
        class: "btn join-add-btn",
        text: "Add",
        onclick: async () => {
          errBox.hidden = true;
          addBtn.disabled = true;
          addBtn.textContent = "Adding…";
          const friendName = nameInput.value.trim();
          const quantity = Number(qtySelect.value) || 1;
          try {
            const added = await api("/api/cart/invite/add", {
              method: "POST",
              body: { secret, dish_id: item.dish_id, quantity, name: friendName || undefined },
            });
            modal.close();
            showToast(`Added ${added.quantity} × ${added.dish_name} to the shared cart`);
            hooks.onCartChanged();
          } catch (error) {
            addBtn.disabled = false;
            addBtn.textContent = "Add";
            errBox.textContent = error.message;
            errBox.hidden = false;
          }
        },
      });
      return el("div", { class: "join-row" },
        el("div", { class: "join-row-main" },
          el("div", { class: "join-row-title" },
            el("span", { class: `dot ${item.veg_type}`, role: "img", "aria-label": KIND[item.veg_type] || "" }),
            el("strong", { text: item.name }),
            el("span", { class: "join-row-price", text: `· ${rupees(item.price)}` })),
          el("div", { class: "join-allergens", text: allergens })),
        el("div", { class: "join-row-actions" }, qtySelect, addBtn));
    }));
  };

  const searchInput = allItems.length > 5
    ? el("input", {
      type: "search",
      class: "join-search",
      placeholder: `Search ${rest.name} menu…`,
      "aria-label": "Search dishes",
      oninput: (event) => renderRows(event.target.value),
    })
    : null;

  renderRows("");
  body.replaceChildren(...[
    el("p", { class: "join-sub", text: subParts.join(" · ") }),
    el("p", { class: "modal-msg", text: "Choose a dish to add to your friend’s cart. Only the host can review and place the order." }),
    nameField,
    searchInput,
    errBox,
    listBox,
  ].filter(Boolean));

  if (typeof modal.showModal === "function" && !modal.open) modal.showModal();
}

export async function checkJoinLink() {
  const secret = extractJoinSecret();
  if (!secret) return false;
  scrubJoinUrl();
  try {
    const data = await api("/api/cart/invite/read", { method: "POST", body: { secret } });
    renderJoinModal(secret, data);
    return true;
  } catch (error) {
    showToast(error.message || "This invitation is no longer active.");
    return false;
  }
}
