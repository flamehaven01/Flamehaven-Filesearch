import { $, api, count, el, fail, health, icon, say, storeNames } from "./common.js";

const HELP = {
  keyword: "Finds documents with the words of your question.",
  hybrid: "Puts the words first and adds passages that are written alike.",
  semantic: "Goes by passages that are written alike. It compares spelling, not meaning, unless the server uses Ollama embeddings.",
};
const asked = new URLSearchParams(location.search);
const mode = () => $("input[name=mode]:checked").value;

// ---- The form
async function fillStores() {
  let names = [];
  try {
    names = await storeNames();
  } catch (error) {
    fail($("#message"), "The stores could not be read", error);
  }
  if (!names.length) names = ["default"];
  $("#store").replaceChildren(...names.map((name) => el("option", { value: name, textContent: name })));
  const wanted = asked.get("store") || localStorage.getItem("fh_store");
  if (names.includes(wanted)) $("#store").value = wanted;
}

function showHelp() {
  $("#mode-help").textContent = HELP[mode()];
  localStorage.setItem("fh_mode", mode());
}

const lastMode = localStorage.getItem("fh_mode");
if (lastMode in HELP) $(`input[value=${lastMode}]`).checked = true;
showHelp();
fillStores();
health.then((server) => {
  if (server?.llm_provider && server.llm_provider !== "gemini") {
    $("#model").replaceChildren(el("option", { value: "", textContent: server.llm_model || server.llm_provider }));
  }
});

// ---- The result
function marked(text, words) {
  if (!words.length) return [text];
  const escaped = words.map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  const parts = text.split(new RegExp(`(?<![\\p{L}\\p{N}])((?:${escaped})[\\p{L}\\p{N}]*)`, "giu"));
  return parts.map((part, i) => (i % 2 ? el("mark", { textContent: part }) : part));
}

// A source can be a passage: "Report.pdf#c0018" is part 18 of Report.pdf
function documents(sources) {
  const names = [...new Set(sources.map(({ title, uri }) => (title || uri).replace(/#c\d+$/, "")))];
  return el("div", { className: "documents" },
    el("h2", { textContent: `Found in ${count(names.length, "document")}` }),
    el("ol", {}, ...names.map((name) => el("li", {}, icon("file"), name))));
}

function nothing(store) {
  return el("div", { className: "nothing" },
    el("h2", { textContent: "Nothing found" }),
    el("p", { textContent: "Try other words for the same thing, or fewer of them. If the store is new, it may not have the document yet." }),
    el("a", { className: "fh-button fh-button--secondary", href: `upload.html?store=${encodeURIComponent(store)}`, textContent: "Add documents" }));
}

function passages(data) {
  const written = !data.model?.startsWith("local-fallback");
  const words = written ? [] : (data.search_intent?.keywords || []).filter(Boolean);
  const texts = written ? [data.answer] : data.answer.split(/\n\n+/);
  const missing = data.missing_words || [];
  const notes = [];
  const lacks = missing.length ? `The first document does not have: ${missing.join(", ")}.` : "";
  if (data.low_confidence) {
    const note = el("div");
    say(note, "This may not be the answer", lacks || "Your question fits these documents only loosely.");
    notes.push(note);
  } else if (lacks) {
    notes.push(el("p", { className: "quiet", textContent: lacks }));
  }
  return el("div", { className: "passages" },
    el("h2", { textContent: written ? `Answer written by ${data.model || "the language model"}` : "Passages from your documents" }),
    ...notes,
    ...texts.map((text, i) => el("p", { className: i ? "" : "best" }, ...marked(text, words))));
}

function show(data, store) {
  const sources = data.sources || [];
  const found = Boolean(data.answer && sources.length);
  $("#result-store").textContent = data.store || store;
  $("#result").toggleAttribute("data-lit", found && !data.low_confidence);
  $("#result-body").replaceChildren(found
    ? el("div", { className: "found" }, passages(data), documents(sources))
    : nothing(store));
  $("#result").hidden = false;
}

function request(query, store) {
  const options = { model: $("#model").value, temperature: $("#temperature").value, max_tokens: $("#tokens").value };
  const chosen = Object.entries(options).filter(([, value]) => value !== "");
  const picture = $("#picture").files[0];
  if (!picture) {
    const json = { query, store_name: store, search_mode: mode() };
    for (const [name, value] of chosen) json[name] = name === "model" ? value : Number(value);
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
  localStorage.setItem("fh_store", store);
  $("#message").hidden = true;
  $("#run").disabled = true;
  $("#run").textContent = "Searching";
  try {
    show(await request(query, store), store);
    document.body.classList.remove("home");
  } catch (error) {
    $("#result").hidden = true;
    fail($("#message"), "The search did not run", error);
  } finally {
    $("#run").disabled = false;
    $("#run").textContent = "Search";
  }
}

for (const input of document.querySelectorAll("input[name=mode]")) input.addEventListener("change", showHelp);
$("#search").addEventListener("submit", (event) => {
  event.preventDefault();
  search();
});
$("#query").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if (!$("#run").disabled) search();
});
