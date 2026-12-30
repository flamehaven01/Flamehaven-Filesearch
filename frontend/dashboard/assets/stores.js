import { $, api, ask, count, el, fail, icon, say, storeNames } from "./common.js";

async function remove(name) {
  if (!(await ask(`Delete “${name}”?`, "All documents in this store are removed from the search. This cannot be undone.", "Delete store"))) return;
  try {
    await api(`/api/stores/${encodeURIComponent(name)}`, { method: "DELETE" });
    await load();
    say($("#message"), `“${name}” is deleted.`);
  } catch (error) {
    fail($("#message"), `“${name}” was not deleted`, error);
  }
}

function row(name) {
  const link = (page, text) => el("a", { className: "plain", href: `${page}?store=${encodeURIComponent(name)}`, textContent: text });
  return el("tr", {},
    el("td", { className: "name" }, icon("folder"), name),
    el("td", { className: "end" }, link("./", "Search"), link("upload.html", "Add documents"),
      el("button", { className: "plain danger", type: "button", textContent: "Delete", onclick: () => remove(name) })));
}

async function load() {
  try {
    const names = await storeNames();
    $("#title").textContent = names.length ? count(names.length, "store") : "No stores yet";
    $("#stores").replaceChildren(...names.map(row));
    $("#frame").hidden = !names.length;
  } catch (error) {
    fail($("#message"), "The stores could not be read", error);
  }
}

$("#create").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = $("#name").value.trim();
  if (!name) return;
  try {
    await api("/api/stores", { json: { name } });
    $("#name").value = "";
    await load();
    say($("#message"), `“${name}” is ready for documents.`);
  } catch (error) {
    fail($("#message"), `“${name}” was not made`, error);
  }
});
load();
