# API Reference

All endpoints return JSON unless otherwise noted. Default base URL:
`http://localhost:8000`.

---

## 🔐 Authentication

Protected endpoints require API key authentication by default.

**Header:** `Authorization: Bearer <your_api_key>`

OAuth2/OIDC JWTs are supported when `OAUTH_ENABLED=1`.
Use `Authorization: Bearer <jwt_token>`.
When both API keys and OAuth are enabled, prefer `X-API-Key` for API keys to
avoid ambiguity with JWTs.

Admin routes require an OAuth role listed in `OAUTH_REQUIRED_ROLES` or a scope
that maps to `admin` (e.g., `filesearch:admin`).

| Access Level | Required Permission |
|--------------|---------------------|
| Search       | `search`            |
| Upload       | `upload`            |
| Store Mgmt   | `stores`            |
| See and open whole documents | `documents:read` |
| Delete single documents | `documents:delete` |
| Admin        | `admin` (includes all of the above) |

A key without the needed permission gets HTTP 403, an expired key HTTP 401.
`POST /api/admin/keys` creates keys with `upload`, `search` and `stores`; ask for
`documents:read`, `documents:delete` and `admin` explicitly in `permissions`.

`documents:read` and `documents:delete` exist since v1.12.1, and no older key has them. In
v1.12.0 `search` opened documents and `stores` deleted them. OAuth tokens: scopes
`filesearch:documents:read` and `filesearch:documents:delete`, only with the prefix.

The permission `store:NAME` limits a key to that store: other stores give HTTP 403 and
are not listed. It can be given several times, together with the permissions above. A key without any `store:` may use all stores, and so may `admin`. OAuth
tokens: scope `filesearch:store:NAME`.

Requests beyond the key's
`rate_limit_per_minute` get HTTP 429 with `Retry-After`. So does an address that sent 20 wrong keys within a
minute (`FAILED_KEYS_PER_MINUTE`); keys that it used before go on working.

---

## 📤 Upload API

### `POST /api/upload/single`

**Body (`multipart/form-data`):** `file` (required), `store` (default `default`),
`path` (optional).

`path` (e.g. `docs/README.md`; default: the file name) identifies the document in
its store. Uploading again with the same `path` replaces the document. Send it to
keep files with the same name in different folders apart.

**Response fields:**

- `persisted`: whether the store was written to `PERSIST_PATH`; `null` if that is
  not set, in which case the document is lost when the server stops.
- `deduplicated`: `true` if the store already had this content under this name.
- `message`: set if no text could be read from the file or it was not saved.

HTTP 400: a binary file that is no supported document, an Office file that unpacks to
more than `MAX_UNPACKED_SIZE_MB`, or a PDF or Office file that is damaged, has a password
or has no text, such as a scan. HTTP 413: larger than `MAX_FILE_SIZE_MB`. Text that a
reader of the file cannot see is not indexed, see
[Document_Parsing.md](Document_Parsing.md#hidden-text).

### `POST /api/upload/multiple`

Same rules for several `files`. Each entry of `files` in the response has its own
`status` (`success` or `failed`) and `error`. Two files with the same name in one
request: the second one fails. All files together may have `MAX_REQUEST_SIZE_MB`.

---

## ⚡ Search API

### `POST /api/search`

Semantic search uses the in-process index by default and can be routed to the
PostgreSQL vector backend when `VECTOR_BACKEND=postgres`.

**Body (`application/json`):**

```json
{
  "query": "SR9 resonance and DI2 capsule integrity",
  "store_name": "default",
  "search_mode": "hybrid"
}
```

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `query` | `string` | **Required** | The search query. |
| `store_name` | `string` | `default` | Store to search. HTTP 404 if there is no such store. |
| `search_mode` | `string` | `keyword` | `keyword` (words, ranked by BM25), `semantic` (ranked by vector similarity), or `hybrid` (both). |
| `model`, `max_tokens`, `temperature` | | from the configuration | Passed to the language model. |
| `vector_backend` | `string` | `auto` | `auto`, `memory`, `postgres`, or `chronos`. |

**Response:**

```json
{
  "status": "success",
  "answer": "...",
  "sources": [
    { "title": "audit_report.pdf", "uri": "local://docs/..." }
  ],
  "passages": [
    { "title": "audit_report.pdf", "uri": "local://docs/...", "text": "..." }
  ],
  "refined_query": "SR9 resonance and DI2 capsule integrity check",
  "search_mode": "hybrid",
  "vector_backend": "auto",
  "search_intent": "informational_technical",
  "search_confidence": 0.82,
  "missing_words": [],
  "semantic_results": [...],
  "request_id": "..."
}
```

`search_confidence` [0, 1] — how much of the question is found in the first source:
the share of the question's words that its best passage has. Rare words count more,
words such as "what" or "how" do not count. The same in all search modes, so the
values can be compared. Not present in answers of Gemini's own file search.
- `0.84` to `0.92` — the question is the title of the document (`exact_note_match`)
- `0.0` — nothing found (`sources` is then empty)
- Multimodal search gives the cosine similarity of the best hit instead;
  `confidence_method` is then `vector_similarity`, otherwise `word_coverage`

`answer` without a language model: the best passage of the first source (up to 800
characters) and up to four more of 300 characters, each after an empty line. The second
one is the next best passage of the first source, if it has another one with words of
the question (since v1.11.0); the others come from the next sources.

`passages` — the parts of such an `answer` in the same order, each with the `title` and
`uri` of its document and, if the document has them, the `headings` above it. The `uri`
opens the document with `GET /api/documents/text`. Not present when a language model
wrote the answer.

`evidence` — only when a language model wrote the answer, except with Gemini's own file
search: `title` and `uri` of every passage that it was given, up to 20, the best first.
The answer can be from any of them; `sources` has the first `max_sources`.

`answer` has no images, and no links to addresses that stand neither in the documents nor
in the question; an unknown bare address is replaced by `[link removed]`. Access keys of
known formats are replaced by `[AWS key removed]` and the like
([which ones](../../SECURITY.md)).

HTTP 502 means that the language model gave no answer (wrong key, wrong model
name, not reachable); the server log has the reason.

`low_confidence` — `true` when `search_confidence` is 0.45 or less, otherwise not
present: the store probably has no answer. It compares words, not meaning. A right
answer in other words can be marked, also with Ollama embeddings, and a question
about a known topic whose answer is missing is often not marked. See
[Benchmarks.md](Benchmarks.md#accuracy) for how often.

```json
{
  "status": "success",
  "answer": "...",
  "search_confidence": 0.21,
  "low_confidence": true
}
```

`missing_words` — words of the question, as typed, that the first source has nowhere,
in no form: for "What did the bridge cost?" and a document that does not speak of money
`["cost"]`. Show them next to the answer, or have your program ask again. This is
information, not a warning: a document can answer in other words. Empty when every word
is there; not present when nothing was found, in multimodal search, and in answers of
Gemini's own file search. Corrected typing errors are in `corrections` instead.

### `POST /api/passages`

Up to 20 passages (`limit`: 1 to 50) for a program that reads them with its own language
model. Body: `query`, `store_name`, `rewrites` (up to 5 other wordings of the question),
`limit`, `skip`. One answer has at most 26 kB of passages; `more` says how many are left,
`skip` gets them. Permission `search`.

### `POST /api/passages/confirm`

Whether a `quote` stands word for word in the passage `passage_id`; with `remember` (the
question it answers) later searches find the passage by the words of that question. Body:
`passage_id`, `quote`, `store_name`, `remember`. Permission `search`, with `remember` also
`upload`.

Both fully: [Search_for_AI_Agents.md](Search_for_AI_Agents.md).

### `POST /api/search/multimodal`

Multimodal search with text + optional image input. Disabled by default.
Enable with `MULTIMODAL_ENABLED=1`.

**Image Constraints:**
- **Max Size:** 10MB (configurable via `MULTIMODAL_IMAGE_MAX_MB`)
- **Timeout:** 30s for vision processing (configurable)
- **Supported Types:** `image/png`, `image/jpeg`, `image/gif`, `image/webp`, `image/bmp`

If `VISION_ENABLED=1`, image uploads can be pre-processed by a vision delegate
before embedding (implementation is pluggable: Pillow, Tesseract, or Noop).

**Body (`multipart/form-data`):**

- `query` (required)
- `store_name` (optional)
- `model` (optional)
- `max_tokens` (optional)
- `temperature` (optional)
- `image` (optional file)
- `vector_backend` (optional)

**Response:**

```json
{
  "status": "success",
  "answer": "...",
  "search_mode": "multimodal",
  "vector_backend": "auto",
  "semantic_results": [],
  "multimodal": {
    "image_provided": true,
    "image_ignored": false,
    "weights": {
      "text": 1.0,
      "image": 1.0
    }
  },
  "request_id": "..."
}
```

---

## 📦 Batch Operations

### `POST /api/batch-search`

Process multiple queries in a single request.

**Body:**

```json
{
  "queries": [
    { "query": "What is SR9?", "store": "default" },
    { "query": "How to check DI2?", "store": "default", "priority": 5 }
  ],
  "mode": "parallel",
  "max_results": 5
}
```

`mode` is `sequential` (default) or `parallel`. Up to 100 queries. `max_results`
limits the sources of each query (1-10, never more than `MAX_SOURCES`).
`GET /api/batch-search/status` gives these limits to a program.

---

## 🗂️ Store Management

Making and deleting stores needs the permission `stores`. Every key may list the stores
that it may use.

### `POST /api/stores`

Create a new named store.

**Body:**
```json
{ "name": "my-project" }
```

**Response:**
```json
{
  "status": "success",
  "store_name": "my-project",
  "resource": "stores/my-project",
  "request_id": "..."
}
```

### `GET /api/stores`

List all stores. `documents` has the number of documents in each; it is `null` with
Gemini's own file search.

**Response:**
```json
{
  "status": "success",
  "count": 2,
  "stores": { "default": "stores/default", "my-project": "stores/my-project" },
  "documents": { "default": 12, "my-project": 3 }
}
```

### `DELETE /api/stores/{store_name}`

Delete a store and all its indexed content.

**Response:** `{ "status": "success" }`

---

## 📄 Documents

Not available with Gemini's own file search.

### `GET /api/documents`

The documents of a `store` by title. Permission `documents:read`. `find` keeps those with this
text in their title or path; `limit` (1 to 1000, default 100) and `skip` get them in
parts, `total` counts all of them.

```json
{
  "status": "success",
  "store": "default",
  "total": 1,
  "documents": [
    {
      "title": "guide.md",
      "uri": "local://default/docs%2Fguide.md",
      "path": "docs/guide.md",
      "characters": 5120,
      "added_at": "2026-12-31T09:00:00+00:00"
    }
  ],
  "request_id": "..."
}
```

`characters` is 0 when no text could be read from the file: only its name is found then.
`added_at` is `null` for documents that were added before it was recorded.

### `GET /api/documents/text`

One document, by `store` and `uri`: the fields above and its `text`, as the search reads
it. Access keys in it are replaced as in answers. Permission `documents:read`. The
[audit log](Production_Deployment.md#audit-log) says who opened which document.

### `DELETE /api/documents`

Deletes one document, by `store` and `uri`, from the index and from the disk or the
database. Permission `documents:delete`; a key with `stores` can still delete the whole
store.

### `GET /api/me`

What the key of the request may do (`may`), the stores it is limited to (`only_stores`,
`null` for all) and what the server offers: where documents are kept (`documents_in`:
`memory`, `disk`, `postgres` or `google`), the connected language `model` or `null`,
`reads_pictures`, `search_by_picture` and `max_file_mb`. Every key may ask.

> **Dashboard:** the page **Documents** lists, opens, adds and deletes documents, and makes and deletes stores.

---

## 🛠️ Admin & Cache Control

### `GET /api/admin/keys` and `DELETE /api/admin/keys/{key_id}`

Lists the API keys that you created, without the keys themselves, and revokes one of
them. A revoked key stops working at once; its entry stays in the list.

### `GET /api/admin/cache/stats`
Returns real-time cache statistics, including **GravitasPacker** compression ratios.

### `POST /api/admin/cache/flush`
Clears the system cache (Admin permission required).

### `GET /api/admin/usage`

Requests made with the API keys of the current user.

Query params: `days` (default: 30).

**Response:**
```json
{
  "period_days": 30,
  "total_requests": 11900,
  "by_endpoint": {"/api/search": 9800, "/api/upload/single": 2100},
  "by_key": {"key_ab12": 11900}
}
```

### `GET /api/admin/usage/detailed`

Usage of all keys, or of `api_key_id`, for the past `hours` (default: 24):
`total_requests`, `total_tokens`, `total_bytes`, `avg_duration_ms`, `success_rate`
(percent) and `top_endpoints`.

### `GET /api/admin/usage/trend`

The same by day, for the past `days` (default: 30), of all keys or of `api_key_id`. Each
entry of `data` has `day`, `requests`, `tokens`, `bytes`, `avg_duration_ms` and
`success_rate`.

### `GET /api/admin/usage/alerts`

Keys that used 80% or more of a quota in the past `hours` (default: 24): `api_key_id`,
`alert_type`, `threshold_pct`, `current_usage`, `quota_limit` and `triggered_at`.

### `GET`, `POST /api/admin/usage/quota/{api_key_id}` and `/api/admin/usage/quota/global`

Reads or sets `daily_requests`, `daily_tokens`, `monthly_requests` and
`monthly_tokens` of one key or of all keys together. `enforced` in the answer of `GET`
is `false` until a quota is set. Beyond the quota, requests get HTTP 429. Days and
months are UTC.

### `GET /api/admin/vector/stats`

Returns index statistics for the PostgreSQL pgvector backend. This and the other
`/api/admin/vector/` addresses answer HTTP 400 without `VECTOR_BACKEND=postgres`.

### `GET /api/admin/vector/export`

The number of vectors, in all and by store, and whether the database answers.

### `POST /api/admin/vector/reindex`

Rebuilds the HNSW vector index. Causes brief query degradation during rebuild. PostgreSQL backend only.

### `POST /api/admin/vector/vacuum`

Runs `VACUUM ANALYZE` on the vector table. Recommended after bulk deletes or large ingestion runs.

> **Dashboard:** the page **Keys** shows the requests of each key and sets its limits. The page **Server** cleans up and rebuilds the vector table of PostgreSQL.

---

## 📊 Observability

### `GET /health`

No authentication required. HTTP 503 with `"status": "unhealthy"` if the search
engine could not start.

**Response:**

```json
{
  "status": "healthy",
  "version": "1.12.1",
  "uptime_seconds": 3600.0,
  "uptime_formatted": "1h 0m 0s",
  "uptime": "1h 0m 0s",
  "searcher_initialized": true,
  "timestamp": "2026-04-20T12:00:00Z",
  "system": {
    "cpu_percent": 12.5,
    "memory_percent": 45.2,
    "memory_available_mb": 8192.0,
    "disk_percent": 30.1,
    "disk_free_gb": 120.5
  },
  "llm_provider": "ollama",
  "llm_model": "ollama/gemma4:26b"
}
```

`llm_provider` and `llm_model` let the frontend and monitoring
systems detect the active backend without reading env vars. `llm_model` is
`"<provider>/<model>"`, or `null` when there is no language model and answers are
passages.

### `GET /metrics` (alias: `GET /api/metrics`)

Returns structured JSON including config, cache stats, Prometheus counters, and
Chronos-Grid stats. `config` block now includes `llm_provider`, `local_model`,
`ollama_base_url`.

### `GET /prometheus`
Metrics in the Prometheus format, including:
- `http_requests_total`, `http_request_duration_seconds`
- `search_requests_total`, `search_duration_seconds`
- `file_uploads_total`, `errors_total`, `rate_limit_exceeded_total`

Notes:
- Disabled by default. Enable with `FLAMEHAVEN_METRICS_ENABLED=1`.
- Requires an admin key (`FLAMEHAVEN_ADMIN_KEY`, or a key with `admin`), also on the
  computer of the server. This also applies to `/metrics`.
- `FLAMEHAVEN_METRICS_LOCAL_ACCESS=1` lets programs on the computer of the server in
  without a key. Do not set it if a proxy runs there: without a forwarding header its
  visitors look like local programs.

---

## 🔌 WebSocket Streaming

### `WS /ws/search`

Stream search results token-by-token. Available when the server is running.

**Handshake message (client → server):**

```json
{
  "token": "sk_live_...",
  "query": "What is the refund policy?",
  "store": "default",
  "model": "gemini-3.5-flash-lite",
  "max_tokens": 1000,
  "temperature": 0.7
}
```

**Server messages:**

```json
{"type": "chunk",  "text": "...partial answer..."}
{"type": "done",   "query": "...", "store": "...", "total_chars": 123}
{"type": "error",  "message": "..."}
{"type": "auth_error", "message": "Invalid or missing token"}
```

- Auth token validated on connect (10s timeout).
- `query`, `max_tokens` and `temperature` have the same limits as in `POST /api/search`.
- Streaming uses thread executor + async queue to avoid blocking the event loop.

---

## 🏗️ SDK Usage

```python
from flamehaven_filesearch import FlamehavenFileSearch

# Initialize with API Key
fs = FlamehavenFileSearch(api_key="your_key")

# Perform Hybrid Search
result = fs.search(
    "vacation policy", 
    search_mode="hybrid",
)

print(result["answer"])
print([source["title"] for source in result["sources"]])
```
