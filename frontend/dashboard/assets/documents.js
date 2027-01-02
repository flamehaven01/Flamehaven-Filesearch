import { $, api, ask, askFor, count, day, el, enter, fail, fillStores, icon, link, opened, say } from "./common.js";

const PAGE = 100;
const outcome = $("#outcome");
let me;
let shown = [];
const store = () => $("#store").value;

// ---- The list
function row({ title, uri, path, characters, added_at: added }) {
  const cell = (label, ...content) => el("td", { "data-label": label }, ...content);
  return el("tr", {},
    el("td", {}, el("a", { className: "source", href: link("document.html", { store: store(), uri }) },
      icon("file"), title, ...(path && path !== title ? [el("small", { textContent: path })] : []))),
    cell("Text:", characters ? count(characters, "character")
      : el("span", { className: "wrong", textContent: "None read, only its name is found" })),
    cell("Added:", day(added) || "not recorded"),
    el("td", { className: "end" }, ...(me.may["documents:delete"] ? [el("button", {
      className: "plain danger", type: "button", textContent: "Delete", ariaLabel: `Delete ${title}`,
      onclick: () => remove({ title, uri }),
    })] : [])));
}

let asked = 0;
async function list(more = false) {
  if (!me.may["documents:read"] || !store()) return;
  const turn = ++asked;
  const find = $("#find").value.trim();
  try {
    const { total, documents } = await api("/api/documents", {
      query: { store: store(), find, limit: PAGE, skip: more ? shown.length : 0 },
    });
    if (turn !== asked) return; // another store or word was chosen meanwhile
    shown = more ? [...shown, ...documents] : documents;
    $("#documents").replaceChildren(...shown.map(row));
    $("#table").hidden = !total;
    $("#find-field").hidden = !find && total <= 10;
    $("#rest").hidden = shown.length >= total;
    $("#shown").textContent = `${shown.length.toLocaleString("en")} of ${count(total, "document")}`;
    $("#empty").hidden = Boolean(total);
    $("#empty").textContent = find ? "No document has this in its name." : "No documents in this store yet.";
  } catch (error) {
    $("#table").hidden = $("#rest").hidden = true;
    fail(outcome, "The documents could not be read", error);
  }
}

async function open(name) {
  await fillStores($("#store"), me, name);
  $("#store-name").textContent = store();
  $("#delete-store").disabled = !store();
  localStorage.setItem("fh_store", store());
  await list();
}

async function remove({ title, uri }) {
  if (!(await ask(`Delete “${title}”?`, `It is removed from the store “${store()}” and cannot be found any more. This cannot be undone.`, "Delete document"))) return;
  try {
    const { message } = await api("/api/documents", { method: "DELETE", query: { store: store(), uri } });
    await open(store());
    say(outcome, `“${title}” is deleted.`, message);
  } catch (error) {
    fail(outcome, `“${title}” was not deleted`, error);
  }
}

// ---- Adding files
const size = (bytes) => `${(bytes / 1024 ** 2).toFixed(1)} MB`;

function report(files, data) {
  const results = data.files || [data]; // in the order they were sent
  const failed = results.filter(({ status }) => status !== "success");
  const added = results.length - failed.length;
  const notes = results.map((result, i) => [files[i].name, result.error || result.message
    || (result.deduplicated ? "The store has this document already." : result.status === "success" ? "" : "The server gave no reason.")]);
  say(outcome, [
    added ? `${count(added, "file")} added.` : "",
    failed.length ? `${count(failed.length, "file")} not added.` : "",
  ].filter(Boolean).join(" "), el("ul", { className: "notes" }, ...notes.filter(([, note]) => note)
    .map(([name, note]) => el("li", {}, el("b", { textContent: name }), ` ${note}`))), failed.length ? "error" : "");
}

async function add(list) {
  const files = [...list];
  if (!files.length || $("#files").disabled) return;
  const form = new FormData();
  for (const file of files) form.append(files.length > 1 ? "files" : "file", file);
  const target = store();
  form.append("store", target);
  outcome.hidden = true;
  $("#files").disabled = $("#store").disabled = true;
  $("#drop-title").textContent = `Reading ${count(files.length, "file")}, ${size(files.reduce((sum, file) => sum + file.size, 0))}`;
  let done;
  try {
    const data = await api(files.length > 1 ? "/api/upload/multiple" : "/api/upload/single", { form });
    done = () => report(files, data);
  } catch (error) {
    done = () => (error.data?.files ? report(files, error.data)
      : fail(outcome, files.length > 1 ? "The files were not added" : `“${files[0].name}” was not added`, error));
  }
  $("#files").disabled = $("#store").disabled = false;
  $("#drop-title").textContent = "Drop files here, or choose them";
  await open(target).catch(() => {});
  done();
}

// ---- Stores
async function makeStore() {
  const answer = await askFor("Make a store", { name: { label: "Name", maxLength: 100, required: true } }, "Make store",
    "A store is a folder of documents that is searched as one.");
  if (!answer?.name) return;
  try {
    await api("/api/stores", { json: { name: answer.name } });
    await open(answer.name);
    say(outcome, `“${answer.name}” is ready for documents.`);
  } catch (error) {
    fail(outcome, `“${answer.name}” was not made`, error);
  }
}

async function deleteStore() {
  const name = store();
  if (!(await ask(`Delete the store “${name}”?`, "The store and all documents in it are deleted. This cannot be undone.", "Delete store"))) return;
  try {
    await api(`/api/stores/${encodeURIComponent(name)}`, { method: "DELETE" });
    await open();
    say(outcome, `The store “${name}” is deleted.`);
  } catch (error) {
    fail(outcome, `The store “${name}” was not deleted`, error);
  }
}

// ---- The page
me = await enter("documents:read", "upload", "stores");
$("#unseen").hidden = me.may["documents:read"];
$("#kept").hidden = me.server.documents_in !== "memory";
$("#max-size").textContent = me.server.max_file_mb;
$("#pictures").textContent = me.server.reads_pictures
  ? "Text in pictures is read too." : "Text in pictures is not read on this server.";
try {
  await open(opened().get("store"));
} catch (error) {
  fail(outcome, "The stores could not be read", error);
}
const said = sessionStorage.getItem("fh_deleted"); // on the page of the document
if (said) say(outcome, `“${said}” is deleted.`);
sessionStorage.removeItem("fh_deleted");

$("#store").addEventListener("change", () => {
  outcome.hidden = true;
  $("#find").value = "";
  open(store()).catch((error) => fail(outcome, "The stores could not be read", error));
});
let typing;
$("#find").addEventListener("input", () => {
  clearTimeout(typing);
  typing = setTimeout(list, 250);
});
$("#more").addEventListener("click", () => list(true));
$("#new-store").addEventListener("click", makeStore);
$("#delete-store").addEventListener("click", deleteStore);
$("#files").addEventListener("change", (event) => {
  const files = [...event.target.files];
  event.target.value = "";
  add(files);
});
for (const [type, over] of [["dragover", true], ["dragleave", false], ["drop", false]]) {
  $("#drop").addEventListener(type, (event) => {
    event.preventDefault();
    $("#drop").toggleAttribute("data-over", over);
    if (type === "drop") add(event.dataTransfer.files);
  });
}
