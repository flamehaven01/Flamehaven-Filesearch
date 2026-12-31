import { $, api, ask, count, el, enter, fail, say } from "./common.js";

const EVERY = 30000; // milliseconds between two looks at the server

const DOCUMENTS = {
  memory: ["Only in memory", "All documents are gone when the server stops. Start it with PERSIST_PATH set to a folder to keep them.", true],
  disk: ["Saved to disk", "They are there again after a restart."],
  postgres: ["Saved in PostgreSQL", "They are there again after a restart, and other servers with the same database see them."],
  google: ["Held by Google", "The server uses the file search of Gemini."],
};

const answers = ({ model }) => (model
  ? [`Written by ${model}`, "The passages that fit a question are sent to it."]
  : ["Passages from the documents", "No language model is connected. Set LLM_PROVIDER to have answers written; the search works without."]);

function disk(system) {
  if (system?.disk_free_gb == null) return ["Not measured", "The operating system did not tell."];
  const full = system.disk_free_gb < 1 || system.disk_percent > 95;
  return [`${system.disk_free_gb.toLocaleString("en", { maximumFractionDigits: 0 })} GB free`,
    full ? "Documents cannot be saved when it is full. Free some space." : "On the disk that the server runs from.", full];
}

function errors(metrics) {
  if (!metrics) return ["Not shown on this computer", "From another computer this needs FLAMEHAVEN_METRICS_ENABLED=1."];
  const { errors_last_300s: now, errors_total: all } = metrics.prometheus;
  if (!all) return ["None", "Since the server was started."];
  return [now ? `${count(now, "error")} in the last 5 minutes` : "None in the last 5 minutes",
    `${count(all, "error")} since the start. The log of the server has the reasons.`, now > 0];
}

let me;
async function look() {
  let health;
  try {
    health = await api("/health");
  } catch (error) {
    $("#title").textContent = "The server does not answer";
    return fail($("#message"), "The state could not be read", error);
  }
  const metrics = await api("/api/metrics").catch(() => null);
  $("#title").textContent = `Running for ${health.uptime_formatted}`;
  $("#about").textContent = `Version ${health.version}`;
  const lines = { Documents: DOCUMENTS[me.server.documents_in], Answers: answers(me.server), Disk: disk(health.system), Errors: errors(metrics) };
  $("#states").replaceChildren(...Object.entries(lines).map(([name, [state, meaning, wrong]]) => el("div", {},
    el("dt", { textContent: name }),
    el("dd", {}, el("strong", { className: wrong ? "wrong" : "", textContent: state }), el("span", { textContent: meaning })))));
  $("#vectors").hidden = metrics?.config?.vector_backend !== "postgres";
}

function action(button, { title, text, yes, address, done, failed }) {
  $(button).addEventListener("click", async () => {
    if (!(await ask(title, text, yes))) return;
    $(button).disabled = true;
    try {
      await api(address, { method: "POST" });
      say($("#message"), done);
    } catch (error) {
      fail($("#message"), failed, error);
    } finally {
      $(button).disabled = false;
    }
  });
}

me = await enter("admin");
await look();
setInterval(look, EVERY);
action("#flush", {
  title: "Forget all kept answers?", text: "The next time a question is asked, it is searched again. Documents are not touched.",
  yes: "Forget answers", address: "/api/admin/cache/flush", done: "The kept answers are forgotten.", failed: "The kept answers are still there",
});
action("#vacuum", {
  title: "Clean up the vector table?", text: "This runs VACUUM ANALYZE in PostgreSQL. Searching goes on meanwhile.",
  yes: "Clean up", address: "/api/admin/vector/vacuum", done: "The table is cleaned up.", failed: "The table was not cleaned up",
});
action("#reindex", {
  title: "Build the vector index again?", text: "Search is slower until it is done.",
  yes: "Build index", address: "/api/admin/vector/reindex", done: "The index is built again.", failed: "The index was not built again",
});
