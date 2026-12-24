// Twiggy Genie: sign-in, the chat with its tool trace, and the glue to the panels.
import { $, el, api, streamChat, rupees } from "./dom.js";
import { initPanels, refreshCart, trackOrder, resumeOrder, fillProfile, initProfileForm, refreshOrders } from "./panels.js";
import { initHistory, refreshHistory, setActiveChat, setHistoryOpen, clearHistory } from "./history.js";
import { initVoice, speak, stopSpeaking, isListening, finishVoiceAndSend, setVoiceStatus } from "./voice.js";
import { initGroup, startGroup, stopGroup } from "./group.js";

const TOOL_LABELS = {
  search_restaurants: "Searching restaurants", get_menu: "Reading a menu",
  add_to_cart: "Adding to cart", update_cart_item: "Changing a quantity",
  remove_from_cart: "Removing from cart", clear_cart: "Emptying the cart",
  view_cart: "Checking the cart", preview_order: "Preparing the order preview",
  place_order: "Placing the order", track_order: "Tracking the order",
  cancel_order: "Cancelling the order", get_order_history: "Looking at past orders",
  get_profile: "Reading your profile", get_suggestions: "Picking ideas for right now",
};
const IDEAS = ["Something spicy under ₹300", "A dessert under ₹150", "A light lunch", "Track my order"];
const CONVERSATION_KEY = "twiggy.conversation";

let conversationId = sessionStorage.getItem(CONVERSATION_KEY);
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

// --- which screen & app sub-view is showing -------------------------------------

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
  $("#nav-orders").setAttribute("aria-pressed", String(panel === "orders"));
  $("#nav-profile").setAttribute("aria-pressed", String(panel === "profile"));
  setHistoryOpen(false);
  if (panel === "orders") refreshOrders();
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

$("#tab-cart").addEventListener("click", () => setSideTab("cart"));
$("#tab-group").addEventListener("click", () => setSideTab("group"));
$("#nav-profile").addEventListener("click", () => setPanel("profile"));
$("#nav-orders").addEventListener("click", () => setPanel("orders"));
$("#profile-back").addEventListener("click", () => { setPanel("chat"); $("#msg").focus(); });
$("#orders-back").addEventListener("click", () => { setPanel("chat"); $("#msg").focus(); });

// --- chat -----------------------------------------------------------------------

const messages = $("#messages");
const toBottom = () => { messages.scrollTop = messages.scrollHeight; };

function updateWelcome() {
  $("#chat-welcome").hidden = messages.children.length > 0;
}

function renderReplyBody(container, text) {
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

function addMessage(role, text) {
  const body = el("div", { class: "msg-body" });
  renderReplyBody(body, text);
  const bubble = el("div", { class: `msg ${role}` }, body);
  messages.append(bubble);
  updateWelcome();
  toBottom();
  return { bubble, body };
}

function note(text) {
  messages.append(el("div", { class: "msg note", text }));
  updateWelcome();
  toBottom();
}

function traceList(bubble) {
  let box = $(".trace", bubble);
  if (!box) {
    box = el("details", { class: "trace" }, el("summary", { text: "Steps" }), el("ol"));
    bubble.prepend(box);
  }
  return box;
}

function addStep(bubble, call, result) {
  const box = traceList(bubble);
  const detail = call.arguments?.query || call.arguments?.cuisine || call.arguments?.dish_id
    || call.arguments?.restaurant_id || "";
  const item = el("li", {}, (TOOL_LABELS[call.tool] || call.tool) + (detail ? ` (${detail})` : "") + " ",
    el("span", { class: "outcome", text: "…" }));
  $("ol", box).append(item);
  if (result) finishStep(bubble, result);
  $("summary", box).textContent = `What Genie did (${$("ol", box).children.length} steps)`;
  toBottom();
}

function finishStep(bubble, result) {
  const outcome = [...bubble.querySelectorAll(".trace .outcome")].find((node) => node.textContent === "…");
  if (!outcome) return;
  outcome.className = result.ok ? "outcome ok" : "outcome failed";
  outcome.textContent = result.ok ? "done" : `refused: ${String(result.error || "").replaceAll("_", " ").toLowerCase()}`;
}

function answerButtons() {
  return el("div", { class: "actions" },
    el("button", { type: "button", class: "btn primary", text: "Yes, place order", onclick: () => send("yes") }),
    el("button", { type: "button", class: "btn secondary", text: "No", onclick: () => send("no") }));
}

function previewCard(preview) {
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
    answerButtons());
}

function showReply({ bubble, body }, data) {
  conversationId = data.conversation_id;
  sessionStorage.setItem(CONVERSATION_KEY, conversationId);
  let text = data.reply;
  if (data.kind === "preview" && data.preview) {   // the card below shows the same order
    const start = text.indexOf("Here is your order");
    if (start >= 0) text = text.slice(0, start).trim();
  }
  renderReplyBody(body, text);
  body.hidden = !text;
  if (data.kind === "refused") bubble.classList.add("refused");   // not about food or orders
  if (data.kind === "preview" && data.preview) bubble.append(previewCard(data.preview));
  if (data.kind === "second_yes") bubble.append(answerButtons());
  if (data.order) trackOrder(data.order);
  setActiveChat(conversationId);
  refreshHistory();            // a new chat appears in the sidebar; this one moves to the top
  speak(data.reply);
}

function setBusy(value) {
  busy = value;
  $("#send").disabled = value;
  $("#send").textContent = value ? "Sending…" : "Send";
}

async function send(raw) {
  const text = String(raw).trim();
  if (!text || busy) return;
  setPanel("chat");
  setBusy(true);
  showIdeas(false);
  for (const button of messages.querySelectorAll(".actions button")) button.disabled = true;
  const mine = addMessage("user", text);
  const reply = addMessage("genie", "Thinking…");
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

async function restoreConversation(name) {
  messages.replaceChildren();
  let restored = false;
  if (conversationId) {
    try {
      const saved = await api(`/api/chat/${encodeURIComponent(conversationId)}`);
      let last = null;
      for (const message of saved.messages) {
        last = addMessage(message.role === "user" ? "user" : "genie", message.content);
        for (const step of message.trace || []) addStep(last.bubble, step, step);
      }
      // An order that was still waiting for a yes can be answered after coming back.
      if (saved.awaiting_confirmation && last) last.bubble.append(answerButtons());
      restored = saved.messages.length > 0;
    } catch {
      conversationId = null;
      sessionStorage.removeItem(CONVERSATION_KEY);
    }
  }
  $("#chat-greeting").textContent = name ? `Hi ${name}, I’m Genie` : "Hi, I’m Genie";
  updateWelcome();
  showIdeas(!restored);
  if (!restored) loadSuggestions();
  setActiveChat(restored ? conversationId : null);
}

// Open one of the past chats from the sidebar.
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

// --- ideas under the chat: dishes for the time of day, or a few fixed ones ----------

function showIdeas(visible) {
  $("#chips").hidden = !visible;
  $("#chips-label").hidden = !visible;
}

function fixedIdeas() {
  $("#chips-label").textContent = "Ideas to try:";
  $("#chips").replaceChildren(...IDEAS.map((idea) =>
    el("button", { type: "button", class: "chip", text: idea, onclick: () => send(idea) })));
}

async function loadSuggestions() {
  try {
    const ideas = await api("/api/suggestions?count=3");
    if (!ideas.suggestions.length && !ideas.usual) return fixedIdeas();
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
  } catch {
    fixedIdeas();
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

const IDEA_KEY = "twiggy.idea";
const GROUP_CODE_KEY = "twiggy.groupCode";
let userName = "";

// Capture a shared group-order link (?group=KP7M3X) so friends auto-join after sign-in.
const inviteCode = (new URLSearchParams(location.search).get("group") || "").trim().toUpperCase();
if (/^[A-Z0-9]{4,12}$/.test(inviteCode)) {
  sessionStorage.setItem(GROUP_CODE_KEY, inviteCode);
  history.replaceState(null, "", location.pathname);
}

function showAuth(next = "login") {
  $("#who").textContent = "";
  setMode(next);
  setView("auth");
  $(next === "signup" ? "#name" : "#email").focus();
}

function showLanding() {
  $("#who").textContent = "";
  setView("landing");
}

async function enter(account) {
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
  await restoreConversation(userName);
  refreshHistory();
  refreshCart();
  resumeOrder();
  const pendingGroup = sessionStorage.getItem(GROUP_CODE_KEY) || "";
  sessionStorage.removeItem(GROUP_CODE_KEY);
  startGroup(pendingGroup);
  $("#msg").focus();
  const idea = sessionStorage.getItem(IDEA_KEY);   // picked on the landing page
  sessionStorage.removeItem(IDEA_KEY);
  if (idea) send(idea);
}

// Landing page buttons: open sign-in, optionally remembering an idea to send after it.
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
  conversationId = null;
  sessionStorage.removeItem(CONVERSATION_KEY);
  stopSpeaking();
  stopGroup();
  clearHistory();
  showLanding();
});

// --- start ----------------------------------------------------------------------

initPanels({
  send,
  note,
  onTrack: () => { setPanel("chat"); setSideTab("cart"); },
});
initHistory({ open: openChat, removed: newChat });
initVoice({ onText: (text) => { const box = $("#msg"); box.value = ""; box.rows = 1; send(text); } });
initGroup({
  note,
  placed: (order) => { setPanel("chat"); setSideTab("cart"); trackOrder(order); },
  onJoin: () => { setPanel("chat"); setSideTab("group"); },
});
initProfileForm();
fixedIdeas();
setMode("login");
try {
  await enter(await api("/api/auth/me"));
} catch {
  if (sessionStorage.getItem(GROUP_CODE_KEY)) showAuth("signup");
  else showLanding();
}
