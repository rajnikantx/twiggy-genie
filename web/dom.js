// Small helpers shared by the page scripts. Text from the server is always
// set with textContent, never as HTML.

export const $ = (selector, root = document) => root.querySelector(selector);

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) node.append(child);
  }
  return node;
}

export const rupees = (amount) => "₹" + Number(amount).toLocaleString("en-IN");

let toastTimer = null;
export function showToast(message, durationMs = 3600) {
  const box = $("#toast");
  if (!box || !message) return;
  clearTimeout(toastTimer);
  box.textContent = message;
  box.hidden = false;
  toastTimer = setTimeout(() => {
    box.hidden = true;
    toastTimer = null;
  }, durationMs);
}

// In-page confirmation modal (replaces native browser window.confirm).
export function confirmDialog({ title = "Confirm", message = "", confirmText = "Confirm", cancelText = "Cancel" } = {}) {
  const dialog = $("#confirm-dialog");
  if (!dialog?.showModal) return Promise.resolve(window.confirm(message ? `${title}\n\n${message}` : title));
  $("#confirm-title").textContent = title;
  const msg = $("#confirm-message");
  msg.textContent = message;
  msg.hidden = !message;
  const okBtn = $("#confirm-ok");
  const cancelBtn = $("#confirm-cancel");
  okBtn.textContent = confirmText;
  cancelBtn.textContent = cancelText;

  return new Promise((resolve) => {
    let settled = false;
    const finish = (accepted) => {
      if (settled) return;
      settled = true;
      okBtn.removeEventListener("click", onOk);
      cancelBtn.removeEventListener("click", onCancel);
      dialog.removeEventListener("cancel", onCancel);
      dialog.removeEventListener("click", onBackdrop);
      if (dialog.open) dialog.close();
      resolve(accepted);
    };
    const onOk = () => finish(true);
    const onCancel = (event) => { if (event?.type === "cancel") event.preventDefault(); finish(false); };
    const onBackdrop = (event) => { if (event.target === dialog) finish(false); };
    okBtn.addEventListener("click", onOk);
    cancelBtn.addEventListener("click", onCancel);
    dialog.addEventListener("cancel", onCancel);
    dialog.addEventListener("click", onBackdrop);
    dialog.showModal();
    cancelBtn.focus();
  });
}

async function failure(response) {
  let body = null;
  try { body = await response.json(); } catch { /* not JSON */ }
  const error = new Error(body?.error?.message || `Request failed (${response.status}).`);
  error.status = response.status;
  error.code = body?.error?.code;
  error.field = body?.error?.field;
  return error;
}

// JSON request to our own API. The session cookie is sent by the browser.
export async function api(path, { method = "GET", body } = {}) {
  const response = await fetch(path, {
    method, credentials: "same-origin",
    headers: body !== undefined ? { "Content-Type": "application/json" } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) throw await failure(response);
  return response.status === 204 ? null : response.json();
}

// One chat turn as a stream of server-sent events: onEvent(name, data).
export async function streamChat(body, onEvent) {
  const response = await fetch("/api/chat", {
    method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "Accept": "text/event-stream" },
    body: JSON.stringify({ ...body, stream: true }),
  });
  if (!response.ok || !response.body) throw await failure(response);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let name = "message", data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) name = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (data) onEvent(name, JSON.parse(data));
    }
  }
}
