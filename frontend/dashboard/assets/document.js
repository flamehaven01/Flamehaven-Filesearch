import { $, api, ask, count, day, el, enter, fail, link, opened } from "./common.js";

// Passages have single spaces where the document may have line breaks:
// the text with single spaces, and where each of its characters stands
function spaced(text) {
  const places = [];
  let out = "";
  for (const { 0: word, index } of text.matchAll(/\S+/g)) {
    if (out) {
      out += " ";
      places.push(index - 1);
    }
    out += word;
    for (let i = 0; i < word.length; i += 1) places.push(index + i);
  }
  return [out, places];
}

function placeOf(text, passage) {
  const wanted = passage.replace(/\.\.\.$/, "").trim();
  const [plain, places] = spaced(text);
  const start = wanted ? plain.indexOf(wanted) : -1;
  return start < 0 ? null : [places[start], places[start + wanted.length - 1] + 1];
}

function show(text, passage) {
  const place = passage && placeOf(text, passage);
  const mark = place && el("mark", { textContent: text.slice(...place) });
  $("#text").replaceChildren(...(mark ? [text.slice(0, place[0]), mark, text.slice(place[1])] : [text]));
  if (!text.trim()) $("#text").append(el("p", { className: "quiet", textContent: "No text could be read from this file, so only its name can be found." }));
  if (mark) mark.scrollIntoView({ block: "center" });
  $("#place").hidden = !passage;
  $("#place").textContent = mark ? "The passage that was found is marked." : "The passage could not be marked: the document has changed since the search.";
}

const me = await enter("documents:read");
const [store, uri] = [opened().get("store"), opened().get("uri")];

async function load() {
  try {
    const doc = await api("/api/documents/text", { query: { store, uri } });
    $("#title").textContent = document.title = doc.title;
    $("#about").replaceChildren("In the store ", el("a", { href: link("documents.html", { store }), textContent: store }),
      ...[doc.path !== doc.title && doc.path, count(doc.characters, "character"), doc.added_at && `added ${day(doc.added_at)}`]
        .filter(Boolean).map((fact) => `, ${fact}`));
    show(doc.text, opened().get("find"));
  } catch (error) {
    $("#delete").hidden = $("#page").hidden = true;
    if (error.status === 404) fail($("#message"), "This document is not there any more", new Error("It was deleted, or the store was."));
    else fail($("#message"), "The document could not be opened", error);
  }
}

$("#delete").addEventListener("click", async () => {
  const title = $("#title").textContent;
  if (!(await ask(`Delete “${title}”?`, `It is removed from the store “${store}” and cannot be found any more. This cannot be undone.`, "Delete document"))) return;
  try {
    await api("/api/documents", { method: "DELETE", query: { store, uri } });
    sessionStorage.setItem("fh_deleted", title);
    location.replace(link("documents.html", { store }));
  } catch (error) {
    fail($("#message"), `“${title}” was not deleted`, error);
  }
});
addEventListener("hashchange", () => location.reload());
if (me) load();
