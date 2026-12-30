// Shared by all pages. Names of stores, files and keys come from users:
// they go into the page as text (el, textContent), never as HTML.
const KEY = "fh_bearer_token";
export const $ = (selector) => document.querySelector(selector);

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name.startsWith("data-") || name === "scope") node.setAttribute(name, value);
    else node[name] = value;
  }
  node.append(...children);
  return node;
}

export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", `assets/icons.svg#${name}`);
  svg.append(use);
  return svg;
}

export const count = (n, one, many = `${one}s`) => `${n.toLocaleString("en")} ${n === 1 ? one : many}`;

// ---- Requests
const savedKey = () => localStorage.getItem(KEY) || "";

function explain(status, detail) {
  if (status === 401) {
    return savedKey()
      ? "The server did not accept your access key here. The admin key of the server opens only the pages Keys and Server; for the rest, make a key for yourself on the page Keys."
      : "Put it under “Access key” in the menu. Whoever runs this server can make one for you on the page Keys.";
  }
  return detail;
}

export async function api(path, { json, form, method } = {}) {
  const headers = savedKey() ? { Authorization: `Bearer ${savedKey()}` } : {};
  if (json) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, {
      method: method || (json || form ? "POST" : "GET"),
      headers,
      body: json ? JSON.stringify(json) : form,
    });
  } catch {
    showState(false);
    throw new Error("The server does not answer. Check that it is running, then try again.");
  }
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  if (response.status === 401) $(".access").open = true;
  const detail = typeof data.detail === "string" ? data.detail : data.message;
  const error = new Error(explain(response.status, detail || `The server answered ${response.status}.`));
  throw Object.assign(error, { status: response.status, data });
}

export async function storeNames() {
  const read = ({ stores }) => (Array.isArray(stores) ? stores : Object.keys(stores || {}));
  try {
    return read(await api("/api/stores"));
  } catch (error) {
    if (error.status !== 403) throw error;
    return read(await api("/api/metrics")); // a key that may not list stores
  }
}

// ---- Messages
export function say(node, title, text = "", kind = "") {
  node.className = "message";
  node.dataset.kind = kind;
  node.replaceChildren(el("strong", { textContent: title }), text);
  node.hidden = false;
}

export function fail(node, title, error) {
  if (error.status === 401 && !savedKey()) say(node, "This server needs an access key", error.message);
  else say(node, title, error.message, "error");
}

export function ask(title, text, action) {
  const box = el("dialog", {},
    el("form", { method: "dialog" },
      el("h2", { textContent: title }),
      el("p", { textContent: text }),
      el("div", { className: "row" },
        el("button", { className: "fh-button fh-button--secondary", value: "", textContent: "Cancel" }),
        el("button", { className: "fh-button", value: "yes", textContent: action }))));
  document.body.append(box);
  box.showModal();
  return new Promise((resolve) => box.addEventListener("close", () => {
    box.remove();
    resolve(box.returnValue === "yes");
  }));
}

// ---- The rail: access key and state of the server
function showState(running) {
  $(".state").dataset.ok = running ? "yes" : "no";
  $(".state").textContent = running ? "Server is running" : "Server does not answer";
}

export function saveKey(value) {
  if (value) localStorage.setItem(KEY, value);
  else localStorage.removeItem(KEY);
  $("#access-key").value = value;
  $("#access-state").textContent = value ? "saved" : "none";
}

saveKey(savedKey());
$(".access").open = !savedKey();
$("#access-key").addEventListener("change", (event) => {
  saveKey(event.target.value.trim());
  location.reload();
});

export const health = fetch("/health").then((r) => r.json()).catch(() => null);
health.then((data) => showState(data?.status === "healthy"));
