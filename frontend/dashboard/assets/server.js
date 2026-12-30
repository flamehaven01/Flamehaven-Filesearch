import { $, api, ask, el, fail } from "./common.js";

const EVERY = 30000; // milliseconds between two measurements

function rows(body, lines) {
  $(body).replaceChildren(...lines.map(([name, value, meaning, wrong]) => el("tr", {},
    el("td", { textContent: name }),
    el("td", { className: `fh-number${wrong ? " wrong" : ""}`, textContent: value ?? "not measured" }),
    el("td", { textContent: meaning }))));
}

const percent = (value) => (value == null ? null : `${value.toFixed(1)} %`);
const number = (value) => value?.toLocaleString("en");

function showLoad({ prometheus: p, system }, health) {
  $("#title").textContent = health.status === "healthy" ? `Running for ${health.uptime_formatted}` : "The server is not ready";
  $("#updated").textContent = `Version ${health.version}, measured at ${new Date().toLocaleTimeString("en-GB")}`;
  rows("#load", [
    ["Requests", number(p?.requests_last_60s), "in the last minute, this page included"],
    ["Errors", number(p?.errors_last_60s), "in the last minute", p?.errors_last_60s > 0],
    ["Processor", percent(system?.cpu_percent), "in use on the whole computer"],
    ["Memory", percent(system?.memory_percent), "in use on the whole computer"],
    ["Disk", percent(system?.disk_percent), "full, on the disk of the server"],
  ]);
}

function showCache({ prometheus: p, cache }) {
  const kept = cache?.search_cache || {};
  const [hits, misses] = [p?.cache_hits_total, p?.cache_misses_total];
  rows("#cache", [
    ["Answered from memory", number(hits), "questions since the start of the server"],
    ["Searched", number(misses), "questions since the start of the server"],
    ["Share from memory", hits + misses ? percent((100 * hits) / (hits + misses)) : "no questions yet", "higher means less work"],
    ["Kept now", number(kept.current_size), kept.max_size ? `answers, at most ${number(kept.max_size)}` : "answers"],
    ["Kept for", kept.ttl_seconds && `${number(kept.ttl_seconds)} s`, kept.backend === "redis" ? "in Redis" : "in the memory of the server"],
  ]);
}

function showVectors({ config }) {
  const postgres = config?.vector_backend === "postgres";
  $("#vector-actions").hidden = !postgres;
  $("#vector-note").textContent = postgres
    ? "The vectors are in PostgreSQL. Search is slower while the index is built again."
    : "The vectors are in the memory of the server, so there is nothing to look after. This changes with VECTOR_BACKEND=postgres.";
}

async function showUsage() {
  try {
    const usage = await api("/api/admin/usage/detailed?hours=720");
    const [address, calls] = usage.top_endpoints?.[0] || [];
    rows("#usage", [
      ["Requests", number(usage.total_requests), "all keys together"],
      ["Answered", percent(usage.success_rate), "the rest was refused or failed"],
      ["Time for one", usage.avg_duration_ms == null ? null : `${usage.avg_duration_ms.toFixed(0)} ms`, "average"],
      ["Data", usage.total_bytes == null ? null : `${(usage.total_bytes / 1e6).toFixed(1)} MB`, "sent and received"],
      ["Tokens", number(usage.total_tokens), "estimated"],
      ...(address ? [["Used most", number(calls), `requests to ${address}`]] : []),
    ]);
  } catch (error) {
    $("#usage").replaceChildren(el("tr", {}, el("td", { colSpan: 3, className: "quiet", textContent: error.message })));
  }
}

async function measure() {
  $("#refresh").disabled = true;
  try {
    const health = await api("/health");
    $("#health-raw").textContent = JSON.stringify(health, null, 2);
    const metrics = await api("/metrics");
    $("#metrics-raw").textContent = JSON.stringify(metrics, null, 2);
    showLoad(metrics, health);
    showCache(metrics);
    showVectors(metrics);
    $("#message").hidden = true;
    await showUsage();
  } catch (error) {
    fail($("#message"), "The server could not be measured", error);
  } finally {
    $("#refresh").disabled = false;
  }
}

async function vectors(path, method) {
  const result = $("#vector-result");
  result.hidden = false;
  result.textContent = "Running";
  try {
    result.textContent = JSON.stringify(await api(path, { method }), null, 2);
  } catch (error) {
    result.textContent = error.message;
  }
}

$("#refresh").addEventListener("click", measure);
$("#flush").addEventListener("click", async () => {
  if (!(await ask("Forget all kept answers?", "The next question of each kind is searched again. Documents are not touched.", "Forget answers"))) return;
  try {
    await api("/api/admin/cache/flush", { method: "POST" });
    await measure();
    $("#cache-status").textContent = "Forgotten. New answers are kept from now on.";
  } catch (error) {
    fail($("#message"), "The kept answers are still there", error);
  }
});
$("#vector-stats").addEventListener("click", () => vectors("/api/admin/vector/stats", "GET"));
$("#vector-reindex").addEventListener("click", async () => {
  if (await ask("Build the vector index again?", "Search is slower until it is done.", "Build index")) vectors("/api/admin/vector/reindex", "POST");
});
$("#vector-vacuum").addEventListener("click", async () => {
  if (await ask("Clean up the vector table?", "This runs VACUUM ANALYZE in PostgreSQL.", "Clean up")) vectors("/api/admin/vector/vacuum", "POST");
});
measure();
setInterval(measure, EVERY);
