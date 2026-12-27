// Twiggy Genie: screen routing, auth, chat lifecycle, and wiring between panels.
import { $, el, api, streamChat, rupees } from "./dom.js";
import {
  TOOL_LABELS, renderReplyBody, addStep, finishStep, answerButtons, previewCard,
} from "./chat_render.js";
import {
  initPanels, refreshCart, trackOrder, resumeOrder, fillProfile, initProfileForm,
  clearProfileStatus, refreshOrders, prefetchOrders, clearOrdersCache, initExplore,
  refreshExplore, prefetchExplore, clearExploreCache,
} from "./panels.js";
import { initHistory, refreshHistory, setActiveChat, setHistoryOpen, clearHistory } from "./history.js";
import {
  initVoice, speak, stopSpeaking, isListening, finishVoiceAndSend, setVoiceStatus,
  canSpeak, toggleSpeak,
} from "./voice.js";
import {
  initGroup, startGroup, stopGroup, openGroupTab, prefetchGroup, clearGroupPlacesCache,
} from "./group.js";

const IDEAS = ["Something spicy under ₹300", "A dessert under ₹150", "A light lunch", "Track my order"];
const CONVERSATION_KEY = "twiggy.conversation";
const IDEA_KEY = "twiggy.idea";
const GROUP_CODE_KEY = "twiggy.groupCode";
const SUGGESTIONS_KEY = "twiggy.suggestions";

let conversationId = sessionStorage.getItem(CONVERSATION_KEY);
let userId = null;
let userName = "";
let busy = false;

// --- theme ----------------------------------------------------------------------

// The landing and sign-in pages are always light; the dark scheme is for the app.
let theme = localStorage.getItem("twiggy.theme")
  || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");

function applyTheme() {
  const inApp = document.body.dataset.view === "app";
  document.documentElement.dataset.theme = inApp ? theme : "light";
  const isDark = theme === "dark";
  $(".theme-sun").hidden = !isDark;
  $(".theme-moon").hidden = isDark;
  $("#theme").setAttribute("aria-label", isDark ? "Switch to light mode" : "Switch to dark mode");
}
$("#theme").addEventListener("click", () => {
  theme = theme === "dark" ? "light" : "dark";
  localStorage.setItem("twiggy.theme", theme);
  applyTheme();
});

// --- screen & app sub-view routing ----------------------------------------------

function setView(view) {
  document.body.dataset.view = view;
  for (const name of ["landing", "auth", "app"]) $("#" + name).hidden = name !== view;
  applyTheme();
  window.scrollTo(0, 0);
}

function setPanel(panel) {
  $("#app").dataset.panel = panel;
  $("#chat-view").hidden = panel !== "chat";
  $("#side-pane").hidden = panel !== "chat";
  $("#profile-view").hidden = panel !== "profile";
  $("#orders-view").hidden = panel !== "orders";
  $("#explore-view").hidden = panel !== "explore";
  $("#nav-explore").setAttribute("aria-pressed", String(panel === "explore"));
  $("#nav-orders").setAttribute("aria-pressed", String(panel === "orders"));
  $("#nav-profile").setAttribute("aria-pressed", String(panel === "profile"));
  setHistoryOpen(false);
  clearProfileStatus();
  if (panel === "orders") refreshOrders();
  if (panel === "explore") refreshExplore();
}

function setSideTab(tab) {
  const isCart = tab === "cart";
  $("#tab-cart").classList.toggle("active", isCart);
  $("#tab-group").classList.toggle("active", !isCart);
  $("#tab-cart").setAttribute("aria-selected", String(isCart));
  $("#tab-group").setAttribute("aria-selected", String(!isCart));
  $("#cart-pane").hidden = !isCart;
  $("#group-pane").hidden = isCart;
}

$(".brand").addEventListener("click", (event) => {
  if (document.body.dataset.view === "app") {
    event.preventDefault();
    newChat();
  }
});
$("#tab-cart").addEventListener("click", () => setSideTab("cart"));
$("#tab-group").addEventListener("pointerenter", () => prefetchGroup());
$("#tab-group").addEventListener("click", () => { setSideTab("group"); openGroupTab(); });
$("#nav-explore").addEventListener("pointerenter", () => prefetchExplore());
$("#nav-explore").addEventListener("click", () => setPanel("explore"));
$("#nav-profile").addEventListener("click", () => setPanel("profile"));
$("#nav-orders").addEventListener("pointerenter", () => prefetchOrders());
$("#nav-orders").addEventListener("click", () => setPanel("orders"));
$("#safeguards-edit").addEventListener("click", () => setPanel("profile"));

let mintedMcpToken = "";
function renderMcpModal() {
  const url = `${location.origin}/mcp`;
  const token = mintedMcpToken || "YOUR_TWIGGY_TOKEN";
  $("#mcp-dialog-url").textContent = url;
  $("#mcp-dialog-cmd").textContent =
    `claude mcp add --transport http twiggy ${url} --header "Authorization: Bearer ${token}"`;
}
$("#connect-ai-btn").addEventListener("click", () => {
  renderMcpModal();
  $("#mcp-dialog-status").textContent = mintedMcpToken
    ? "Your personal MCP token is ready in the command above."
    : "Click Generate token to create a personal bearer token for your account.";
  const dlg = $("#mcp-dialog");
  if (typeof dlg.showModal === "function") dlg.showModal();
});
$("#mcp-dialog-token").addEventListener("click", async () => {
  const btn = $("#mcp-dialog-token");
  const status = $("#mcp-dialog-status");
  btn.disabled = true;
  status.textContent = "Generating token…";
  try {
    const created = await api("/api/tokens", { method: "POST" });
    mintedMcpToken = created.token;
    renderMcpModal();
    status.textContent = "Token created and inserted above. Copy the command before closing.";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    btn.disabled = false;
  }
});
$("#mcp-dialog-copy").addEventListener("click", async () => {
  const btn = $("#mcp-dialog-copy");
  try {
    await navigator.clipboard.writeText($("#mcp-dialog-cmd").textContent);
    btn.textContent = "Copied ✓";
    setTimeout(() => { btn.textContent = "Copy command"; }, 1800);
  } catch {
    $("#mcp-dialog-status").textContent = "Select and copy the command above.";
  }
});
$("#mcp-dialog-close").addEventListener("click", () => $("#mcp-dialog").close());
$("#mcp-dialog").addEventListener("click", (event) => {
  if (event.target === $("#mcp-dialog")) $("#mcp-dialog").close();
});

$("#explore-back").addEventListener("click", () => { setPanel("chat"); $("#msg").focus(); });
$("#profile-back").addEventListener("click", () => { setPanel("chat"); $("#msg").focus(); });
$("#orders-back").addEventListener("click", () => { setPanel("chat"); $("#msg").focus(); });
for (const card of document.querySelectorAll("[data-craving]")) {
  card.addEventListener("click", () => send(card.dataset.craving));
}

// --- chat -----------------------------------------------------------------------

const messages = $("#messages");
const toBottom = () => { messages.scrollTop = messages.scrollHeight; };
const updateWelcome = () => { $("#chat-welcome").hidden = messages.children.length > 0; };

function speakerIcon() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", "15");
  svg.setAttribute("height", "15");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  const poly = document.createElementNS(ns, "polygon");
  poly.setAttribute("points", "11 5 6 9 2 9 2 15 6 15 11 19 11 5");
  svg.append(poly);
  for (const d of ["M15.54 8.46a5 5 0 0 1 0 7.07", "M19.07 4.93a10 10 0 0 1 0 14.14"]) {
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

function addMessage(role, text, { pending = false } = {}) {
  const body = el("div", { class: "msg-body" });
  renderReplyBody(body, text);
  let head = null;
  let speakBtn = null;
  if (role === "genie") {
    speakBtn = el("button", {
      type: "button",
      class: "msg-speak",
      "aria-label": "Read aloud",
      "aria-pressed": "false",
      title: "Read aloud",
      hidden: pending || !canSpeak() || !String(text || "").trim(),
    }, speakerIcon());
    head = el("div", { class: "msg-head" },
      el("span", { class: "msg-sender", text: "Genie" }),
      speakBtn);
  }
  const bubble = el("div", { class: `msg ${role}` }, head, body);
  if (role === "genie" && speakBtn) {
    bubble.dataset.speakText = pending ? "" : String(text || "");
    speakBtn.addEventListener("click", () => {
      const content = bubble.dataset.speakText || body.textContent || "";
      toggleSpeak(speakBtn, content);
    });
  }
  messages.append(bubble);
  updateWelcome();
  toBottom();
  return { bubble, body, speakBtn };
}

function note(text) {
  messages.append(el("div", { class: "msg note", text }));
  updateWelcome();
  toBottom();
}

function showReply({ bubble, body, speakBtn }, data) {
  conversationId = data.conversation_id;
  sessionStorage.setItem(CONVERSATION_KEY, conversationId);
  let text = data.reply;
  if (data.kind === "preview" && data.preview) {   // the card below shows the same order
    const start = text.indexOf("Here is your order");
    if (start >= 0) text = text.slice(0, start).trim();
  }
  renderReplyBody(body, text);
  body.hidden = !text;
  bubble.dataset.speakText = String(data.reply || text || "");
  if (speakBtn) speakBtn.hidden = !canSpeak() || !bubble.dataset.speakText.trim();
  if (data.kind === "refused") bubble.classList.add("refused");   // not about food or orders
  if (data.kind === "preview" && data.preview) bubble.append(previewCard(data.preview, send));
  if (data.kind === "second_yes") bubble.append(answerButtons(send));
  if (data.kind === "cancel_confirm") bubble.append(answerButtons(send, "Yes, cancel order", "No, keep order"));
  if (data.order) {
    clearSuggestionsCache();
    clearOrdersCache();
    trackOrder(data.order);
  }
  setActiveChat(conversationId);
  chatCache.delete(conversationId);
  refreshHistory();            // a new chat appears in the sidebar; this one moves to the top
  speak(data.reply);
}

function setBusy(value) {
  busy = value;
  const btn = $("#send");
  btn.disabled = value;
  btn.setAttribute("aria-label", value ? "Sending message" : "Send message");
}

async function send(raw) {
  const text = String(raw).trim();
  if (!text || busy) return;
  setPanel("chat");
  setBusy(true);
  showIdeas(false);
  for (const button of messages.querySelectorAll(".actions button")) button.disabled = true;
  const mine = addMessage("user", text);
  const reply = addMessage("genie", "Thinking…", { pending: true });
  reply.bubble.classList.add("pending");
  try {
    let final = null;
    let streamed = "";
    await streamChat({ message: text, conversation_id: conversationId }, (name, data) => {
      if (name === "tool_call") {
        addStep(reply.bubble, data);
        if (reply.bubble.classList.contains("pending")) {
          renderReplyBody(reply.body, (TOOL_LABELS[data.tool] || "Working") + "…");
        }
        toBottom();
      } else if (name === "tool_result") finishStep(reply.bubble, data);
      else if (name === "token" && data.text) {
        streamed += data.text;
        reply.bubble.classList.remove("pending");
        renderReplyBody(reply.body, streamed);
        toBottom();
      } else if (name === "message") final = data;
      else if (name === "error") throw new Error(data.message);
    });
    if (!final) throw new Error("No reply came back. Please try again.");
    showReply(reply, final);
  } catch (error) {
    if (error.status === 401) { showAuth(); return; }
    if (error.status === 404 && conversationId) {   // a conversation from another session
      conversationId = null;
      sessionStorage.removeItem(CONVERSATION_KEY);
      mine.bubble.remove();
      reply.bubble.remove();
      updateWelcome();
      setBusy(false);
      return send(text);
    }
    renderReplyBody(reply.body, error.message);
    reply.bubble.classList.add("error");
  } finally {
    reply.bubble.classList.remove("pending");
    setBusy(false);
    refreshCart();
    toBottom();
  }
}

$("#composer").addEventListener("submit", (event) => {
  event.preventDefault();
  if (isListening()) {
    finishVoiceAndSend();
    return;
  }
  const box = $("#msg");
  const text = box.value;
  box.value = "";
  box.rows = 1;
  setVoiceStatus("");
  send(text);
});
$("#msg").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    $("#composer").requestSubmit();
  }
});

const chatCache = new Map();
const chatInFlight = new Map();
const CHAT_FRESH_MS = 20000;

function prefetchChat(id) {
  if (!id) return null;
  const entry = chatCache.get(id);
  if (entry && Date.now() - entry.at < CHAT_FRESH_MS) return Promise.resolve(entry.data);
  if (chatInFlight.has(id)) return chatInFlight.get(id);
  const req = api(`/api/chat/${encodeURIComponent(id)}`)
    .then((saved) => {
      chatCache.set(id, { data: saved, at: Date.now() });
      return saved;
    })
    .catch(() => null)
    .finally(() => { chatInFlight.delete(id); });
  chatInFlight.set(id, req);
  return req;
}

function renderSavedConversation(saved) {
  messages.replaceChildren();
  let last = null;
  for (const message of saved.messages || []) {
    last = addMessage(message.role === "user" ? "user" : "genie", message.content);
    for (const step of message.trace || []) addStep(last.bubble, step, step);
  }
  if (saved.awaiting_confirmation && last) last.bubble.append(answerButtons(send));
  return (saved.messages || []).length > 0;
}

async function restoreConversation(name) {
  const targetId = conversationId;
  const first = (name || "").trim().split(/\s+/)[0];
  $("#chat-subtitle").textContent = first
    ? `Hi ${first} — tell me your budget, delivery time, or what to avoid. I’ll order only after you say yes.`
    : "Tell me your budget, delivery time, or what to avoid — I’ll order only after you say yes.";

  const cached = targetId ? chatCache.get(targetId) : null;
  let restored = false;
  if (cached) {
    restored = renderSavedConversation(cached.data);
    updateWelcome();
    showIdeas(!restored);
    setActiveChat(restored ? targetId : null);
    if (Date.now() - cached.at < CHAT_FRESH_MS) return;
  } else {
    messages.replaceChildren();
  }

  if (targetId) {
    const saved = await prefetchChat(targetId);
    if (conversationId !== targetId) return;
    if (saved) {
      restored = renderSavedConversation(saved);
    } else if (!cached) {
      chatCache.delete(targetId);
      conversationId = null;
      sessionStorage.removeItem(CONVERSATION_KEY);
      messages.replaceChildren();
      restored = false;
    }
  }
  updateWelcome();
  showIdeas(!restored);
  if (!restored) loadSuggestions();
  setActiveChat(restored ? conversationId : null);
}

async function openChat(id) {
  if (busy) return;
  stopSpeaking();
  setPanel("chat");
  conversationId = id;
  sessionStorage.setItem(CONVERSATION_KEY, id);
  await restoreConversation(userName);
  $("#msg").focus();
}

async function newChat() {
  if (busy) return;
  stopSpeaking();
  setPanel("chat");
  conversationId = null;
  sessionStorage.removeItem(CONVERSATION_KEY);
  await restoreConversation(userName);
  $("#msg").focus();
}

// --- ideas under the chat: time of day, weather, and "your usual" ---------------

function showIdeas(visible) {
  $("#chips").hidden = !visible;
  $("#chips-label").hidden = !visible;
}

function fixedIdeas() {
  $("#chips-label").textContent = "Ideas to try:";
  $("#chips").replaceChildren(...IDEAS.map((idea) =>
    el("button", { type: "button", class: "chip", text: idea, onclick: () => send(idea) })));
}

function clearSuggestionsCache() {
  sessionStorage.removeItem(SUGGESTIONS_KEY);
}

function readCachedSuggestions() {
  try {
    const parsed = JSON.parse(sessionStorage.getItem(SUGGESTIONS_KEY) || "null");
    if (parsed && parsed.user_id === userId && parsed.ideas) return parsed.ideas;
  } catch { /* ignore corrupt cache */ }
  return null;
}

function renderSuggestions(ideas) {
  const weather = ideas.weather && ideas.weather.condition !== "pleasant" ? ` ${ideas.weather.summary}.` : "";
  const usual = ideas.usual;
  $("#chips-label").textContent = `${ideas.greeting}!${weather} It's time for ${ideas.label}. `
    + (usual ? `Want your usual from ${usual.restaurant_name}, or one of these?` : "Picks that fit your profile:");
  const chips = [];
  if (usual) {
    chips.push(el("button", { type: "button", class: "chip usual",
      title: `Ordered ${usual.times_ordered} ${usual.times_ordered === 1 ? "time" : "times"} before`,
      text: `Your usual: ${usual.dish_name} · ${rupees(usual.price)}`,
      onclick: () => send(`Order my usual: ${usual.dish_name} from ${usual.restaurant_name}`) }));
  }
  for (const dish of ideas.suggestions) {
    chips.push(el("button", { type: "button", class: "chip", title: dish.why,
      text: `${dish.name} · ${rupees(dish.price)}`,
      onclick: () => send(`Add ${dish.name} from ${dish.restaurant_name}`) }));
  }
  $("#chips").replaceChildren(...chips);
}

async function loadSuggestions() {
  const cached = readCachedSuggestions();
  if (cached) renderSuggestions(cached);
  try {
    const ideas = await api("/api/suggestions?count=3");
    if (!ideas.suggestions.length && !ideas.usual) {
      clearSuggestionsCache();
      if (!$("#chips").hidden) fixedIdeas();
      return;
    }
    try { sessionStorage.setItem(SUGGESTIONS_KEY, JSON.stringify({ user_id: userId, ideas })); } catch { /* quota */ }
    if (!$("#chips").hidden) renderSuggestions(ideas);
  } catch {
    if (!cached && !$("#chips").hidden) fixedIdeas();
  }
}

// --- sign in and out ------------------------------------------------------------

let mode = "login";

function setMode(next) {
  mode = next;
  const signup = mode === "signup";
  for (const node of document.querySelectorAll(".signup-only")) node.hidden = !signup;
  $("#auth-title").textContent = signup ? "Create your account" : "Welcome back";
  $("#auth-lead").textContent = signup
    ? "Tell Genie your diet and city once. It remembers them for every order."
    : "Log in to order with Genie.";
  $("#auth-submit").textContent = signup ? "Create account" : "Log in";
  $("#switch-text").textContent = signup ? "Already have an account?" : "New to Twiggy?";
  $("#switch-mode").textContent = signup ? "Log in" : "Create an account";
  $("#password").autocomplete = signup ? "new-password" : "current-password";
  $("#auth-error").hidden = true;
}
$("#switch-mode").addEventListener("click", () => setMode(mode === "login" ? "signup" : "login"));

const OAUTH_ERRORS = {
  cancelled: "Google sign-in was cancelled.",
  not_configured: "Google sign-in is not configured on this server yet.",
  invalid_state: "Your Google sign-in session expired. Please try again.",
  exchange_failed: "Could not reach Google to finish sign-in. Please try again.",
  unverified_email: "Your Google account email must be verified to sign in.",
  account_conflict: "That email is already linked to a different Google account.",
};

// Capture a shared group-order link (?group=KP7M3X) and any OAuth error (?auth_error=...).
const startupParams = new URLSearchParams(location.search);
const inviteCode = (startupParams.get("group") || "").trim().toUpperCase();
const oauthError = (startupParams.get("auth_error") || "").trim();
if (/^[A-Z0-9]{4,12}$/.test(inviteCode)) sessionStorage.setItem(GROUP_CODE_KEY, inviteCode);
if (inviteCode || oauthError) history.replaceState(null, "", location.pathname);

async function loadAuthProviders() {
  try {
    const providers = await api("/api/auth/providers");
    const box = $("#google-auth");
    if (box) box.hidden = !providers?.google;
  } catch { /* keep Google button hidden if unreachable */ }
}

function showAuth(next = "login") {
  $("#who").textContent = "";
  loadAuthProviders();
  setMode(next);
  setView("auth");
  $(next === "signup" ? "#name" : "#email").focus();
}

function showLanding() {
  $("#who").textContent = "";
  setView("landing");
}

async function enter(account) {
  userId = account.user.id;
  userName = account.user.name || "";
  const label = account.user.name || account.user.email;
  $("#who").textContent = label;
  $("#nav-profile").setAttribute("aria-label", `Your profile, ${label}`);
  $("#profile-heading").textContent = label;
  $("#profile-avatar").textContent = (label.trim()[0] || "T").toUpperCase();
  setView("app");
  setPanel("chat");
  setSideTab("cart");
  fillProfile(account.profile);
  const pendingGroup = sessionStorage.getItem(GROUP_CODE_KEY) || "";
  sessionStorage.removeItem(GROUP_CODE_KEY);
  const tasks = [
    restoreConversation(userName),
    refreshHistory(),
    refreshCart(),
    resumeOrder(),
  ];
  if (pendingGroup) tasks.push(startGroup(pendingGroup));
  const [, historyResult] = await Promise.allSettled(tasks);
  $("#msg").focus();
  const idea = sessionStorage.getItem(IDEA_KEY);   // picked on the landing page
  sessionStorage.removeItem(IDEA_KEY);
  if (idea) send(idea);

  // Quietly warm Explore nearby, Past orders, and the latest chat ONE AT A TIME
  // so background prefetches never saturate DB_POOL_MAX=5 or block real clicks.
  const chats = historyResult.status === "fulfilled" && Array.isArray(historyResult.value)
    ? historyResult.value : [];
  setTimeout(async () => {
    if (!userId) return;
    await prefetchExplore();
    if (!userId) return;
    await prefetchGroup();
    if (!userId) return;
    await prefetchOrders();
    const nextChat = chats.find((c) => c.conversation_id !== conversationId);
    if (userId && nextChat) await prefetchChat(nextChat.conversation_id);
  }, 500);
}

for (const button of document.querySelectorAll("[data-auth]")) {
  button.addEventListener("click", () => showAuth(button.dataset.auth));
}
for (const button of document.querySelectorAll("[data-idea]")) {
  button.addEventListener("click", () => {
    sessionStorage.setItem(IDEA_KEY, button.dataset.idea);
    showAuth("signup");
  });
}
$("#mcp-url").textContent = location.origin + "/mcp";
$("#new-chat").addEventListener("click", newChat);

$("#auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const fields = event.target.elements;
  const problem = $("#auth-error");
  problem.hidden = true;
  for (const input of [fields.email, fields.password]) input.removeAttribute("aria-invalid");
  const body = { email: fields.email.value.trim(), password: fields.password.value };
  if (mode === "signup") Object.assign(body, { name: fields.name.value.trim(), diet: fields.diet.value, city: fields.city.value });
  $("#auth-submit").disabled = true;
  try {
    const account = await api(`/api/auth/${mode}`, { method: "POST", body });
    fields.password.value = "";
    conversationId = null;
    sessionStorage.removeItem(CONVERSATION_KEY);
    await enter(account);
  } catch (error) {
    problem.textContent = error.message;
    problem.hidden = false;
    if (fields[error.field]) fields[error.field].setAttribute("aria-invalid", "true");
  } finally {
    $("#auth-submit").disabled = false;
  }
});

$("#logout").addEventListener("click", async () => {
  try { await api("/api/auth/logout", { method: "POST" }); } catch { /* already signed out */ }
  userId = null;
  mintedMcpToken = "";
  conversationId = null;
  sessionStorage.removeItem(CONVERSATION_KEY);
  clearSuggestionsCache();
  stopSpeaking();
  stopGroup();
  clearHistory();
  clearOrdersCache();
  clearExploreCache();
  chatCache.clear();
  showLanding();
});

// --- start ----------------------------------------------------------------------

initPanels({
  send,
  note,
  onTrack: () => { setPanel("chat"); setSideTab("cart"); },
  onProfileSaved: () => {
    clearSuggestionsCache();
    clearExploreCache();
    clearGroupPlacesCache();
    if (!$("#chips").hidden) loadSuggestions();
  },
});
initHistory({ open: openChat, prefetch: prefetchChat, removed: () => { chatCache.clear(); newChat(); } });
initVoice({ onText: (text) => { const box = $("#msg"); box.value = ""; box.rows = 1; send(text); } });
initGroup({
  note,
  placed: (order) => { clearSuggestionsCache(); setPanel("chat"); setSideTab("cart"); trackOrder(order); },
  onJoin: () => { setPanel("chat"); setSideTab("group"); },
});
initProfileForm();
initExplore();
setMode("login");
try {
  await enter(await api("/api/auth/me"));
} catch {
  loadAuthProviders();
  if (oauthError) {
    showAuth("login");
    const problem = $("#auth-error");
    problem.textContent = OAUTH_ERRORS[oauthError] || "Google sign-in failed. Please try again.";
    problem.hidden = false;
  } else if (sessionStorage.getItem(GROUP_CODE_KEY)) {
    showAuth("signup");
  } else {
    showLanding();
  }
}
