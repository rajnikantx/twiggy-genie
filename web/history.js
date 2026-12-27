// The left sidebar: the user's past chats, newest first, and the way back into one.
import { $, el, api, confirmDialog } from "./dom.js";

let hooks = { open() {}, removed() {}, prefetch() {} };
let activeId = null;

// On narrow screens the sidebar is a drawer opened by the "Chats" button.
export function setHistoryOpen(open) {
  document.body.dataset.history = open ? "open" : "closed";
  $("#history-toggle").setAttribute("aria-expanded", String(open));
  $("#scrim").hidden = !open;
}

export function initHistory(callbacks) {
  hooks = callbacks;
  $("#history-toggle").addEventListener("click",
    () => setHistoryOpen(document.body.dataset.history !== "open"));
  $("#scrim").addEventListener("click", () => setHistoryOpen(false));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") setHistoryOpen(false);
  });
}

function mark() {
  for (const item of $("#chat-list").children) {
    const on = item.dataset.id === activeId;
    item.classList.toggle("active", on);
    const button = $(".chat-open", item);
    if (on) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
  }
}

export function setActiveChat(id) {
  activeId = id;
  mark();
}

function when(iso) {
  const then = new Date(iso);
  const days = Math.floor((new Date().setHours(0, 0, 0, 0) - new Date(then).setHours(0, 0, 0, 0)) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  return then.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

async function remove(chat) {
  const ok = await confirmDialog({
    title: "Delete this chat?",
    message: chat.title,
    confirmText: "Delete",
    cancelText: "Cancel",
  });
  if (!ok) return;
  try {
    await api(`/api/chat/${encodeURIComponent(chat.conversation_id)}`, { method: "DELETE" });
  } catch { /* already gone */ }
  if (chat.conversation_id === activeId) hooks.removed();
  refreshHistory();
}

function row(chat) {
  const warm = () => { if (hooks.prefetch) hooks.prefetch(chat.conversation_id); };
  return el("li", { class: "chat-row", "data-id": chat.conversation_id },
    el("button", { type: "button", class: "chat-open",
      onpointerenter: warm, onfocus: warm,
      onclick: () => { setHistoryOpen(false); hooks.open(chat.conversation_id); } },
      el("span", { class: "chat-row-title", text: chat.title }),
      el("span", { class: "chat-row-when", text: when(chat.updated_at) })),
    el("button", { type: "button", class: "chat-delete", "aria-label": `Delete chat: ${chat.title}`,
      text: "×", onclick: () => remove(chat) }));
}

export async function refreshHistory() {
  let chats;
  try { chats = (await api("/api/chats")).chats; } catch { return []; }
  $("#chat-list").replaceChildren(...chats.map(row));
  $("#chat-list-empty").hidden = chats.length > 0;
  mark();
  return chats;
}

export function clearHistory() {
  activeId = null;
  $("#chat-list").replaceChildren();
  $("#chat-list-empty").hidden = false;
  setHistoryOpen(false);
}
