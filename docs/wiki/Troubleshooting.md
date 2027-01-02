# Troubleshooting Guide

This guide expands on the quick tips in `README.md`. Work through the checklist
from top to bottom whenever something behaves unexpectedly.

---

## 1. Environment & Installation

| Symptom | Root Cause | Resolution |
|---------|------------|------------|
| `ModuleNotFoundError: flamehaven_filesearch` | Old pip resolver or partially installed extras | `python -m pip install -U pip` then `pip install -e ".[dev,api]"` |
| `ImportError: No module named 'google'` | `google-genai` extra missing | `pip install flamehaven-filesearch[google]` or set `allow_offline=True` |
| `httpx not installed` in the log, and `/health`, searches and uploads answer 503; up to v1.12.0, a search that ends with "ollama/... gave no answer" | `ollama` extra missing | `pip install flamehaven-filesearch[ollama]` |
| `poetry` / `pipx` virtualenv conflicts | PATH still points to global interpreter | Activate the venv explicitly (`source .venv/bin/activate` or `.\.venv\Scripts\Activate`) |

### Verify installation

```bash
python -m pip check                 # dependency integrity
flamehaven-api --help
python - <<'PY'
from flamehaven_filesearch import FlamehavenFileSearch
print("Version:", FlamehavenFileSearch().config.default_model)
PY
```

---

## 2. API Key & Authentication

1. Run `python - <<'PY'` snippet below to ensure whitespace was trimmed.
   ```python
   import os
   key = os.getenv("GEMINI_API_KEY")
   print("Key length:", len(key or ""))
   print("Contains space:", " " in (key or ""))
   ```
2. Keys copied from emails often include smart quotes—paste them into a plain
   text editor first.
3. For CI, use repository secrets and pass them as `env` in workflows instead of
   committing `.env`.

---

## 3. Server Startup Issues

| Symptom | Fix |
|---------|-----|
| `RuntimeError: Event loop is closed` on Windows | Use `python -m uvicorn flamehaven_filesearch.api:app --reload --loop asyncio` |
| `Address already in use` | Another process occupies `:8000`. Kill it or set `PORT=8080`. |
| `PERSIST_PATH ... is in use by another process` | Another server or script has the folder open. Stop it, send the files to its API, or use another folder. No file needs to be deleted. |
| Logs show `Service not initialized` | Startup hook failed. Run `ENVIRONMENT=development flamehaven-api` to get verbose tracebacks. |

**Checklist:**

- [ ] `pip check` passes.
- [ ] For written answers: `GEMINI_API_KEY`, or `LLM_PROVIDER` and its key, exported.
- [ ] `./data` and the folder in `PERSIST_PATH` writable.
- [ ] `uvicorn` reachable (`which uvicorn`).

---

## 4. Upload Problems

### Hidden & Path Traversal Files

The validators reject filenames containing path separators, reserved names, or
leading dots. The response body includes `detail` explaining the decision. If
you genuinely need to import such files, rename them before upload.

### Refused or shortened files

- "Not a text file": a binary file with an extension that has no parser.
- "The file has no text that can be read": often a scan. Run text recognition on it
  first, e.g. `ocrmypdf in.pdf out.pdf`.
- "The file is damaged ...": open it in its own program and save it again.
- "The file unpacks to ...": raise `MAX_UNPACKED_SIZE_MB` if you trust the file.
- Text is missing from the results: hidden, white or tiny text is not indexed. The log
  says how many invisible characters were left out.

### Large Files (>50MB)

| Option | Description |
|--------|-------------|
| Increase limit | `export MAX_FILE_SIZE_MB=200` before starting the API |
| Split PDFs | Use `pypdf` or `gs` to split into chapters |
| Batch CLI | Call `FlamehavenFileSearch.upload_files([...])` so errors are grouped |

---

## 5. Search Quality

1. **Cache Miss vs Hit** – Check logs for `Cache MISS` messages. First queries
   will be slower (~2-3 s). Repeated queries should drop below 10 ms.
2. **Temperature** – For more deterministic answers set
   `searcher.search(..., temperature=0.1)`.
3. **Max Sources** – Reduce `config.max_sources` to avoid noisy citations.
4. **Prompt Hygiene** – Avoid overly long queries; the validator clamps to 1 000
   characters. Shorter, direct questions produce better answers.

---

## 6. Rate Limiting

Default limits: `10/minute` for uploads, `100/minute` for searches/metrics.

- To override, set environment variable `UPLOAD_RATE_LIMIT=30/minute` (and
  similar for other endpoints) before launching the API.
- During pytest runs the custom `rate_limit_key` isolates suites via the
  `PYTEST_CURRENT_TEST` marker.
- HTTP 429 with "Retry-After": the limit of the address, the
  `rate_limit_per_minute` of the API key, a quota set by an administrator, or 20 wrong
  keys from the address within a minute (`FAILED_KEYS_PER_MINUTE`).
- HTTP 403 "This key may not use this store": the key has `store:NAME` for another store.

---

## 7. Logging & Diagnostics

| Use Case | Command |
|----------|---------|
| Structured logs | `ENVIRONMENT=production flamehaven-api` (default) |
| Human-readable logs | `ENVIRONMENT=development flamehaven-api` |
| Trace request IDs | `curl -H "X-Request-ID: debug-123" ...` |
| Export Prometheus snapshot (server started with `FLAMEHAVEN_METRICS_ENABLED=1`) | `curl -H "Authorization: Bearer $FLAMEHAVEN_ADMIN_KEY" http://localhost:8000/prometheus > metrics.prom` |

If logs are missing, ensure your container runtime pipes STDOUT/STDERR to the
host (e.g., `docker logs`).

---

## 8. Docker & Deployment

| Issue | Resolution |
|-------|------------|
| `ModuleNotFoundError` in container | Rebuild after `pyproject.toml` edits: `docker build --no-cache ...` |
| Volume permissions | Run `docker run -u $(id -u):$(id -g)` or adjust the owner of the data folder |
| The dashboard says "Not shown" for errors | Set `FLAMEHAVEN_METRICS_ENABLED=1` |
| Since v1.12.1 a key gets 403 for documents, or the dashboard does not list them | No older key may open or delete documents. Make a key with `documents:read` and, if needed, `documents:delete` |
| Health endpoint unreachable | Ensure reverse proxy forwards `/health` without authentication |

---

## 9. Support Channels

- **GitHub Discussions** for “How do I…” questions.
- **GitHub Issues** for reproducible bugs (include logs & `curl /health` output).
- **Security vulnerabilities**: email `security@flamehaven.space`.

When filing issues, attach:

```
Environment: macOS 14.6, Python 3.11.9, flamehaven-filesearch 1.12.1
Command: curl ...
Expected: ...
Actual: ...
Logs: (attach relevant snippet)
```

Having this information drastically shortens turnaround time.
