// Shared by all pages. Names of stores, files and keys come from users:
// they go into the page as text (el, textContent), never as HTML.
const KEY = "fh_bearer_token";
export const $ = (selector) => document.querySelector(selector);
export const $$ = (selector) => [...document.querySelectorAll(selector)];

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
export const day = (time) => time?.slice(0, 10);

// What a page is opened with stands behind "#": that part of an address is not
// sent to the server and is in no log.
export const link = (page, values) => `${page}#${new URLSearchParams(values)}`;
export const opened = () => new URLSearchParams(location.hash.slice(1));

// ---- Requests
const savedKey = () => localStorage.getItem(KEY) || "";

export async function api(path, { json, form, method, query } = {}) {
  const headers = savedKey() ? { Authorization: `Bearer ${savedKey()}` } : {};
  if (json) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(query ? `${path}?${new URLSearchParams(query)}` : path, {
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
  let detail = typeof data.detail === "string" ? data.detail : data.message;
  detail ||= `The server answered ${response.status}.`;
  const id = response.headers.get("X-Request-ID");
  if (response.status >= 500 && id && !detail.includes(id)) detail += ` (request ${id} in the server log)`;
  throw Object.assign(new Error(detail), { status: response.status, data });
}

// ---- Messages
export function say(node, title, text = "", kind = "") {
  node.className = "message";
  node.dataset.kind = kind;
  node.replaceChildren(el("strong", { textContent: title }), text);
  node.hidden = false;
}

export const fail = (node, title, error) => say(node, title, error.message, "error");

// Resolves with the button's value or the text of the field; "" is Cancel
function dialog(title, content, action, field) {
  const box = el("dialog", {},
    el("form", { method: "dialog" },
      el("h2", { textContent: title }), content,
      el("div", { className: "row" },
        el("button", { className: "fh-button fh-button--secondary", value: "", textContent: "Cancel", formNoValidate: true }),
        el("button", { className: "fh-button", value: "yes", textContent: action }))));
  // Enter in a field presses the first button of a form, which is Cancel here
  box.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.target.tagName !== "INPUT" || event.isComposing) return;
    event.preventDefault();
    box.querySelector("button[value=yes]").click();
  });
  document.body.append(box);
  box.showModal();
  field?.focus();
  return new Promise((resolve) => box.addEventListener("close", () => {
    box.remove();
    resolve(box.returnValue === "yes");
  }));
}

export const ask = (title, text, action) => dialog(title, el("p", { textContent: text }), action);

export async function askFor(title, fields, action, note = "") {
  const inputs = Object.entries(fields).map(([name, props]) => {
    const { label, ...rest } = props;
    const input = el("input", { className: "fh-input", autocomplete: "off", ...rest });
    return [name, input, el("label", { className: "fh-field" }, label, input)];
  });
  const content = el("div", { className: "block" }, ...inputs.map(([, , label]) => label),
    ...(note ? [el("p", { textContent: note })] : []));
  if (!(await dialog(title, content, action, inputs[0][1]))) return null;
  return Object.fromEntries(inputs.map(([name, input]) => [name, input.value.trim()]));
}

// ---- The key: who opens the page, and what is there for them
export function useKey(value) {
  if (value) localStorage.setItem(KEY, value);
  else localStorage.removeItem(KEY);
}

function keyForm(title, text, kind) {
  const input = el("input", { className: "fh-input", id: "access-key", type: "password", autocomplete: "off", required: true });
  say($("#message"), title, el("form", {
    className: "row",
    onsubmit: (event) => {
      event.preventDefault();
      useKey(input.value.trim());
      location.reload();
    },
  }, el("p", { className: "quiet", textContent: text }),
  el("label", { className: "fh-field" }, "Access key", input),
  el("button", { className: "fh-button", textContent: "Open" })), kind);
  input.focus();
}

const HOME = { search: "./", "documents:read": "documents.html", upload: "documents.html", stores: "documents.html", admin: "keys.html" };

// Waits until it is known what the key may do and shows only that. The promise
// stays open if the page is not for this key: nothing after it runs.
export async function enter(...needs) {
  const never = new Promise(() => {});
  if (!savedKey()) {
    keyForm("This server needs an access key", "Whoever runs it can make one for you. It is kept in this browser.");
    return never;
  }
  let me;
  try {
    me = await api("/api/me");
  } catch (error) {
    if (error.status === 401) keyForm("The server does not know this key", "It may have been revoked, or it has expired.", "error");
    else fail($("#message"), "The page could not be opened", error);
    return never;
  }
  const may = (names) => names.some((name) => me.may[name]);
  for (const node of $$("[data-needs]")) node.hidden = !may(node.dataset.needs.split(" "));
  $("#who").replaceChildren(el("span", { textContent: me.name }),
    el("button", { className: "plain", type: "button", textContent: "Change key", onclick: changeKey }));
  $("#who").hidden = false;
  if (!may(needs)) {
    for (const node of $$("main [data-needs]")) node.hidden = true;
    const other = Object.keys(HOME).find((name) => me.may[name]);
    const only = !me.may.search && me.may.admin;
    say($("#message"), only ? "This key only manages keys and the server" : "This page is not for your key", el("p", {},
      only ? "To search and to add documents, make a key for yourself. " : "It may not do what this page is for. ",
      ...(other ? [el("a", { href: HOME[other], textContent: only ? "Make a key" : "Open what it may do" })] : [])));
    return never;
  }
  $("#page").hidden = false;
  return me;
}

async function changeKey() {
  const answer = await askFor("Use another key", { key: { label: "Access key", type: "password" } }, "Use key",
    "Leave it empty to forget the key on this computer.");
  if (!answer) return;
  useKey(answer.key);
  location.href = "./";
}

// ---- Stores: { name: number of documents, or undefined if not known }
export async function fillStores(select, me, wanted) {
  const { stores, documents } = await api("/api/stores");
  const names = [...new Set([...Object.keys(stores), ...(me.only_stores || [])])].sort((a, b) => a.localeCompare(b));
  select.replaceChildren(...names.map((name) => el("option", {
    value: name,
    textContent: documents?.[name] == null ? name : `${name} (${documents[name].toLocaleString("en")})`,
  })));
  const chosen = [wanted, localStorage.getItem("fh_store")].find((name) => names.includes(name));
  if (chosen) select.value = chosen;
  return documents || {};
}

// ---- State of the server
function showState(running) {
  $(".state").dataset.ok = running ? "yes" : "no";
  $(".state").textContent = running ? "Server is running" : "Server does not answer";
}

fetch("/health").then((r) => r.json()).catch(() => null)
  .then((data) => showState(data?.status === "healthy"));
