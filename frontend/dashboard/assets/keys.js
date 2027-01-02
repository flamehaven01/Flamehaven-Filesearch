import { $, $$, api, ask, askFor, count, day, el, enter, fail, say, useKey } from "./common.js";

const NO_LIMIT = 1e12;
const MAY = {
  search: "search", "documents:read": "open documents", upload: "add", "documents:delete": "delete documents",
  stores: "manage stores", admin: "everything",
};
let keys = [];
let used = {};

// Older versions wrote "+00:00Z", which is no date
const ends = ({ expires_at: time }) => (time ? new Date(time.replace("+00:00Z", "Z")) : null);
const over = (key) => key.is_active === false || (ends(key) && ends(key) <= new Date());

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

async function limit({ id, name }) {
  const address = `/api/admin/usage/quota/${encodeURIComponent(id)}`;
  try {
    const { daily, monthly, enforced } = await api(address);
    const set = ({ limit: most }) => (enforced && most < NO_LIMIT ? most : "");
    const field = (label, value) => ({ label, type: "number", min: 0, value, placeholder: "no limit" });
    const answer = await askFor(`Limit the key “${name}”`, {
      day: field(`Requests a day (${daily.requests.current.toLocaleString("en")} today)`, set(daily.requests)),
      month: field(`Requests a month (${monthly.requests.current.toLocaleString("en")} this month)`, set(monthly.requests)),
    }, "Set limits", "Days and months are those of UTC. A key that used up its limit is refused until the next one begins.");
    if (!answer) return;
    const most = (value) => (value === "" ? NO_LIMIT : Number(value));
    await api(address, {
      json: {
        daily_requests: most(answer.day),
        monthly_requests: most(answer.month),
        // set by a program, not on this page
        daily_tokens: enforced ? daily.tokens.limit : NO_LIMIT,
        monthly_tokens: enforced ? monthly.tokens.limit : NO_LIMIT,
      },
    });
    const text = [answer.day && `${count(Number(answer.day), "request")} a day`, answer.month && `${count(Number(answer.month), "request")} a month`];
    say($("#message"), `Limit of “${name}”: ${text.filter(Boolean).join(", ") || "none"}.`);
  } catch (error) {
    fail($("#message"), `The limits of “${name}” were not set`, error);
  }
}

function row(key) {
  const cell = (label, ...content) => el("td", { "data-label": label }, ...content);
  const all = key.permissions || [];
  const stores = all.filter((name) => name.startsWith("store:")).map((name) => name.slice(6));
  const may = all.includes("admin") ? MAY.admin
    : all.filter((name) => !name.startsWith("store:")).map((name) => MAY[name] || name).join(", ") || "nothing";
  const until = ends(key);
  const act = (textContent, onclick, kind = "") => el("button", { className: `plain ${kind}`, type: "button", textContent, ariaLabel: `${textContent} ${key.name}`, onclick });
  return el("tr", {},
    el("td", {}, el("span", { className: "name", textContent: key.name || "No name" }), el("br"), el("code", { textContent: key.id })),
    cell("May:", may, ...(stores.length && may !== MAY.admin ? [el("br"), el("span", { className: "quiet", textContent: `only in ${stores.join(", ")}` })] : [])),
    cell("Expires:", key.is_active === false ? "revoked" : until ? `${day(until.toISOString())}${over(key) ? ", expired" : ""}` : "never"),
    cell("Last used:", day(key.last_used) || "never"),
    cell("Requests, 30 days:", (used[key.id] || 0).toLocaleString("en")),
    el("td", { className: "end" }, ...(over(key) ? [] : [act("Limit", () => limit(key)), act("Revoke", () => revoke(key), "danger")])));
}

function draw() {
  const text = $("#filter").value.trim().toLowerCase();
  const old = keys.filter(over).length;
  const shown = keys.filter((key) => ($("#old").checked || !over(key)) && `${key.name} ${key.id}`.toLowerCase().includes(text));
  $("#title").textContent = keys.length > old ? count(keys.length - old, "key in use", "keys in use") : "No keys yet";
  $("#list").hidden = !keys.length;
  $("#filter-field").hidden = keys.length < 10;
  $("#old-field").hidden = !old;
  $("#old-label").textContent = `Show ${count(old, "revoked or expired key")}`;
  $("#keys").replaceChildren(...shown.map(row));
  if (!shown.length) $("#keys").append(el("tr", {}, el("td", { colSpan: 6, className: "quiet", textContent: text ? "No key with this name." : "None in use." })));
}

async function load() {
  try {
    ({ keys } = await api("/api/admin/keys"));
    used = (await api("/api/admin/usage?days=30")).by_key;
  } catch (error) {
    fail($("#message"), "The keys could not be read", error);
  }
  draw();
}

const chosen = () => $$("input[name=may]:checked").map(({ value }) => value);

async function make() {
  const name = $("#name").value.trim();
  const permissions = chosen().includes("admin") ? ["search", "upload", "stores", "admin"] : chosen();
  const stores = $("#only").value.split(",").map((part) => part.trim()).filter(Boolean);
  if (!name) return;
  if (!permissions.length) return say($("#message"), "Choose what the key may do", "", "error");
  if (!permissions.includes("admin")) permissions.push(...stores.map((store) => `store:${store}`));
  try {
    const { key } = await api("/api/admin/keys", {
      json: {
        name, permissions,
        rate_limit_per_minute: Number($("#rate").value),
        expires_in_days: Number($("#days").value) || null,
      },
    });
    $("#create").reset();
    everything();
    $("#make").open = false;
    $("#message").hidden = true;
    $("#new-key-text").textContent = key;
    $("#copy").textContent = "Copy key";
    $("#new-key").hidden = false;
    await load();
    $("#new-key").scrollIntoView({ block: "nearest" });
  } catch (error) {
    fail($("#message"), "The key was not made", error);
  }
}

// A key that may do everything is not held back by the rest
function everything() {
  const all = chosen().includes("admin");
  for (const box of $$("input[name=may]")) box.disabled = all && box.value !== "admin";
  $("#only").disabled = all;
}

await enter("admin");
await load();
$("#make").open = !keys.length;
api("/api/stores").then(({ stores }) => {
  const names = Object.keys(stores);
  if (names.length) $("#only-help").textContent += ` There are: ${names.join(", ")}.`;
}).catch(() => {}); // the admin key of the server may not list them

for (const box of $$("input[name=may]")) box.addEventListener("change", everything);
$("#filter").addEventListener("input", draw);
$("#old").addEventListener("change", draw);
$("#create").addEventListener("submit", (event) => {
  event.preventDefault();
  make();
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
  useKey($("#new-key-text").textContent);
  location.href = "./";
});
