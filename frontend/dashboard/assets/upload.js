import { $, api, count, el, fail, icon, storeNames } from "./common.js";

let files = []; // { file, done, note }

const size = (bytes) => (bytes < 1024 ? `${bytes} B`
  : bytes < 1024 ** 2 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`);
const waiting = () => files.filter((entry) => !entry.done);

function draw() {
  $("#lines").replaceChildren(...files.map((entry) => el("li", {},
    icon("file"),
    el("span", { textContent: entry.file.name }),
    el("span", { className: "quiet size", textContent: size(entry.file.size) }),
    entry.done
      ? el("span", { className: "done", textContent: "Added" })
      : el("button", { className: "plain", type: "button", textContent: "Remove", onclick: () => {
        files = files.filter((other) => other !== entry);
        draw();
      } }),
    ...(entry.note ? [el("p", { className: entry.done ? "note" : "note fh-error", textContent: entry.note })] : []))));
  const left = waiting().length;
  const added = files.length - left;
  $("#folder").toggleAttribute("data-lit", added > 0);
  $("#summary").textContent = added
    ? `${count(added, "document")} added to “${$("#store").value.trim()}”.${left ? ` ${count(left, "file")} not added.` : " They can be searched now."}`
    : files.length ? `${count(files.length, "file")}, ${size(files.reduce((sum, { file }) => sum + file.size, 0))}` : "No files chosen yet.";
  $("#add").disabled = !left;
  $("#add").textContent = left ? `Add ${count(left, "document")}` : "Add documents";
}

function choose(list) {
  files = [...waiting(), ...Array.from(list, (file) => ({ file }))];
  $("#message").hidden = true;
  draw();
}

async function upload() {
  const batch = waiting();
  const many = batch.length > 1;
  const form = new FormData();
  for (const { file } of batch) form.append(many ? "files" : "file", file);
  form.append("store", $("#store").value.trim());
  $("#message").hidden = true;
  $("#add").disabled = true;
  $("#add").textContent = "Adding";
  $("#summary").textContent = `The server reads ${count(batch.length, "file")}. Large files take a while.`;
  try {
    const data = await api(many ? "/api/upload/multiple" : "/api/upload/single", { form });
    take(batch, data);
  } catch (error) {
    if (error.data?.files) take(batch, error.data);
    else fail($("#message"), "The documents were not added", error);
  }
  draw();
}

// The answer lists the files in the order they were sent.
function take(batch, data) {
  batch.forEach((entry, i) => {
    const result = data.files ? data.files[i] : data;
    entry.done = result?.status === "success";
    entry.note = result?.error || result?.message || (entry.done ? "" : "The server gave no reason.");
  });
}

const nameFolder = () => { $("#folder-name").textContent = $("#store").value.trim() || "New store"; };
const wanted = new URLSearchParams(location.search).get("store");
if (wanted) $("#store").value = wanted;
nameFolder();
$("#store").addEventListener("input", nameFolder);
storeNames()
  .then((names) => $("#stores").replaceChildren(...names.map((value) => el("option", { value }))))
  .catch((error) => fail($("#message"), "The stores could not be read", error));

$("#files").addEventListener("change", (event) => {
  choose(event.target.files);
  event.target.value = "";
});
for (const [type, over] of [["dragover", true], ["dragleave", false], ["drop", false]]) {
  $("#drop").addEventListener(type, (event) => {
    event.preventDefault();
    $("#drop").toggleAttribute("data-over", over);
    if (type === "drop") choose(event.dataTransfer.files);
  });
}
$("#upload").addEventListener("submit", (event) => {
  event.preventDefault();
  upload();
});
