import { $, api, ask, count, el, fail, saveKey, say } from "./common.js";

let keys = [];
const day = (time) => (time ? time.slice(0, 10) : "never");

async function revoke({ id, name }) {
  if (!(await ask(`Revoke the key “${name}”?`, "Whoever uses it is refused from now on. This cannot be undone.", "Revoke key"))) return;
  try {
    await api(`/api/admin/keys/${encodeURIComponent(id)}`, { method: "DELETE" });
    await load();
    say($("#message"), `The key “${name}” is revoked.`);
  } catch (error) {
    fail($("#message"), `The key “${name}” was not revoked`, error);
  }
}

function row(key) {
  const cell = (label, ...content) => el("td", { "data-label": label }, ...content);
  return el("tr", {},
    el("td", {}, el("span", { className: "name", textContent: key.name || "No name" }), el("br"), el("code", { textContent: key.id })),
    cell("May:", (key.permissions || []).join(", ") || "nothing"),
    cell("Limit:", `${key.rate_limit_per_minute || 0} a minute`),
    cell("Made:", day(key.created_at)),
    cell("Last used:", day(key.last_used)),
    el("td", { className: "end" }, key.is_active === false
      ? el("span", { className: "quiet", textContent: "Revoked" })
      : el("button", { className: "plain danger", type: "button", textContent: "Revoke", onclick: () => revoke(key) })));
}

function draw() {
  const text = $("#filter").value.trim().toLowerCase();
  const shown = keys.filter(({ name, id }) => `${name} ${id}`.toLowerCase().includes(text));
  $("#keys").replaceChildren(...shown.map(row));
  if (!shown.length) $("#keys").append(el("tr", {}, el("td", { colSpan: 6, className: "quiet", textContent: "No key with this name." })));
}

async function load() {
  try {
    ({ keys = [] } = await api("/api/admin/keys"));
  } catch (error) {
    return fail($("#message"), "The keys could not be read", error);
  }
  const active = keys.filter((key) => key.is_active !== false).length;
  $("#title").textContent = keys.length ? count(active, "key in use", "keys in use") : "No keys yet";
  $("#list").hidden = !keys.length;
  $("#filter-field").hidden = keys.length < 10;
  draw();
}

$("#filter").addEventListener("input", draw);
$("#create").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = $("#name").value.trim();
  if (!name) return;
  const permissions = ["upload", "search", "stores", ...($("#admin").checked ? ["admin"] : [])];
  try {
    const { key } = await api("/api/admin/keys", { json: { name, permissions, rate_limit_per_minute: 100 } });
    $("#create").reset();
    $("#message").hidden = true;
    $("#new-key-text").textContent = key;
    $("#copy").textContent = "Copy key";
    $("#new-key").hidden = false;
    $("#create button").classList.add("fh-button--secondary"); // copying comes first now
    await load();
  } catch (error) {
    fail($("#message"), "The key was not made", error);
  }
});
$("#copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("#new-key-text").textContent);
    $("#copy").textContent = "Copied";
  } catch { // browsers allow copying only on https and localhost
    getSelection().selectAllChildren($("#new-key-text"));
    $("#copy").textContent = "Selected, press Ctrl+C";
  }
});
$("#use").addEventListener("click", () => {
  saveKey($("#new-key-text").textContent);
  say($("#message"), "This browser now uses the new key.");
});
load();
