import { $, $$, api, count, el, enter, fail, fillStores, icon, link, opened, say } from "./common.js";

const HELP = {
  keyword: "Finds documents with the words of your question.",
  hybrid: "Puts the words first and adds passages that are written alike.",
  semantic: "Goes by passages that are written alike. It compares spelling, not meaning, unless the server uses Ollama embeddings.",
};
const mode = () => $("input[name=mode]:checked").value;
let me;
let documents = {};

function showHelp() {
  $("#mode-help").textContent = documents[$("#store").value] === 0
    ? "This store has no documents yet." : HELP[mode()];
}

// ---- The result
function marked(text, words) {
  if (!words.length) return [text];
  const escaped = words.map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  const parts = text.split(new RegExp(`(?<![\\p{L}\\p{N}])((?:${escaped})[\\p{L}\\p{N}]*)`, "giu"));
  return parts.map((part, i) => (i % 2 ? el("mark", { textContent: part }) : part));
}

// A source can be a passage: "Report.pdf#c0018" is part 18 of Report.pdf
const whole = ({ title, uri }) => ({ title: (title || uri).replace(/#c\d+$/, ""), uri: uri.replace(/#c\d+$/, "") });
const pathOf = (store, uri) => {
  const start = `local://${store}/`; // the path behind it is encoded
  return uri.startsWith(start) ? decodeURIComponent(uri.slice(start.length)) : "";
};

function source(store, { title, uri }, find) {
  if (!uri.startsWith("local://") || !me.may["documents:read"]) return el("span", { className: "source" }, icon("file"), title);
  const path = pathOf(store, uri);
  return el("a", { className: "source", href: link("document.html", { store, uri, ...(find && { find }) }) },
    icon("file"), title, ...(path && path !== title ? [el("small", { textContent: path })] : []));
}

function nothing(store) {
  return el("div", { className: "nothing" },
    el("h2", { textContent: "Nothing found" }),
    el("p", { textContent: "Try other words for the same thing, or fewer of them. The document may also be in another store." }),
    ...(me.may["documents:read"] ? [el("a", { className: "fh-button fh-button--secondary", href: link("documents.html", { store }), textContent: "See what is in this store" })] : []));
}

function doubt({ low_confidence: unsure, missing_words: missing }) {
  const lacks = missing?.length ? `The first document does not have: ${missing.join(", ")}.` : "";
  if (!unsure) return lacks ? [el("p", { className: "quiet", textContent: lacks })] : [];
  const note = el("div");
  say(note, "This may not be the answer", lacks || "Your question fits these documents only loosely.");
  return [note];
}

function others(store, sources, title) {
  const once = new Map(sources.map(whole).map((doc) => [doc.uri, doc]));
  if (!once.size) return [];
  return [el("div", { className: "others" }, el("h3", { textContent: title }),
    ...[...once.values()].map((doc) => source(store, doc)))];
}

function answer(data, store) {
  const { passages, sources } = data;
  if (!passages) { // written by a language model
    return el("div", { className: "passages" },
      el("h2", { textContent: `Answer written by ${data.model || "a language model"}` }), ...doubt(data),
      el("p", { className: "best", textContent: data.answer }),
      ...others(store, sources, "Written from these documents. Check them before you rely on it."));
  }
  const words = (data.search_intent?.keywords || []).filter(Boolean);
  const quoted = new Set(passages.map(({ uri }) => uri));
  const from = count(quoted.size, "document");
  return el("div", { className: "passages" },
    el("h2", { textContent: `${count(passages.length, "passage")} from ${from}` }), ...doubt(data),
    ...passages.map((passage, i) => el("article", {},
      source(store, passage, passage.text),
      ...(passage.headings ? [el("p", { className: "quiet", textContent: passage.headings.join(" > ") })] : []),
      el("p", { className: i ? "" : "best" }, ...marked(passage.text, words)))),
    ...others(store, sources.filter((s) => !quoted.has(whole(s).uri)), "Also found"));
}

function show(data, store) {
  const found = Boolean(data.answer && data.sources?.length);
  $("#result-store").textContent = store;
  $("#result").toggleAttribute("data-lit", found && !data.low_confidence);
  $("#result-body").replaceChildren(found ? answer(data, store) : nothing(store));
  $("#result").hidden = false;
  document.body.classList.remove("home");
}

function request(query, store) {
  const options = me.server.model ? { temperature: $("#temperature").value, max_tokens: $("#tokens").value } : {};
  const chosen = Object.entries(options).filter(([, value]) => value !== "");
  const picture = $("#picture").files[0];
  if (!picture) {
    const json = { query, store_name: store, search_mode: mode() };
    for (const [name, value] of chosen) json[name] = Number(value);
    return api("/api/search", { json });
  }
  const form = new FormData();
  form.append("query", query);
  form.append("store_name", store);
  for (const [name, value] of chosen) form.append(name, value);
  form.append("image", picture, picture.name);
  return api("/api/search/multimodal", { form });
}

async function search() {
  const query = $("#query").value.trim();
  if (!query) return $("#query").focus();
  const store = $("#store").value;
  $("#failure").hidden = true;
  $("#run").disabled = true;
  $("#run").textContent = "Searching";
  try {
    const { semantic_results: _, ...data } = await request(query, store);
    show(data, store);
    // "Back" from a document shows the result again
    history.replaceState({ query, store, data }, "");
  } catch (error) {
    $("#result").hidden = true;
    fail($("#failure"), "The search did not run", error);
  } finally {
    $("#run").disabled = false;
    $("#run").textContent = "Search";
  }
}

// ---- The form
me = await enter("search");
const lastMode = localStorage.getItem("fh_mode");
if (lastMode in HELP) $(`input[value=${lastMode}]`).checked = true;
$("#picture-field").hidden = !me.server.search_by_picture;
for (const field of $$("[data-model]")) field.hidden = !me.server.model;
$("#more").hidden = !me.server.search_by_picture && !me.server.model;
const before = history.state;
try {
  documents = await fillStores($("#store"), me, before?.store || opened().get("store"));
} catch (error) {
  fail($("#failure"), "The stores could not be read", error);
}
if (before?.data) {
  $("#query").value = before.query;
  show(before.data, before.store);
} else $("#query").focus();
showHelp();

for (const input of $$("input[name=mode]")) {
  input.addEventListener("change", () => {
    localStorage.setItem("fh_mode", mode());
    showHelp();
  });
}
$("#store").addEventListener("change", () => {
  localStorage.setItem("fh_store", $("#store").value);
  showHelp();
});
$("#search").addEventListener("submit", (event) => {
  event.preventDefault();
  search();
});
$("#query").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if (!$("#run").disabled) search();
});
