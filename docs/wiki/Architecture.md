# Architecture Overview

Flamehaven FileSearch balances a compact local-first retrieval stack with explicit API, provider, and storage boundaries. This
document describes the moving parts as of **v1.12.1**. What came with which version stands in [CHANGELOG.md](../../CHANGELOG.md).

---

## 1. High-Level Diagram

```
          ┌───────────────┐        ┌─────────────┐
Request → │ FastAPI Router│ ─────> │ Middleware  │ ──┐
          └───────────────┘        └─────────────┘   │
                                                     ▼
                                                ┌─────────────┐
                                                │ Endpoints   │
                                                │ (upload,    │
                                                │  search,    │
                                                │  metrics)   │
                                                └─────┬───────┘
                                                      │
                                                      ▼
                           ┌────────────────┐   ┌─────────────┐
                           │ FlamehavenFile │   │ Cache Layer │
                           │ Search (core)  │   │ (Gravitas)  │
                           └────────────────┘   └─────────────┘
                                 │                        │
                                 ▼                        ▼
                          ┌────────────┐        ┌────────────────┐
                          │ DSP v3.0   │        │ Chronos-Grid   │
                          │ (Vectorizer)│        │ (Vector Store) │
                          └────────────┘        └────────────────┘
```

---

## 2. Core Architecture

`FlamehavenFileSearch` is a thin orchestrator composed of four focused mixins:

```
core.py
  FlamehavenFileSearch(IngestMixin, LocalSearchMixin, CloudSearchMixin,
                       PassageMixin)
    __init__ / create_store / list_stores / delete_store / get_metrics

_ingest.py — IngestMixin
  upload_file / upload_files / _local_upload / _generate_file_vector

_search_local.py — LocalSearchMixin
  _local_search / _run_hybrid_rerank / _rebuild_bm25
  _get_doc_by_uri / _build_snippet / _build_rag_prompt / _provider_search

_search_cloud.py — CloudSearchMixin
  search / search_stream / search_multimodal
  + shared helpers: _resolve_search_params / _ensure_store /
    _query_vector_backend / _driftlock_validate /
    _extract_grounding_sources / _gemini_search_call

_retrieval.py — RetrievalMixin
  _ranked_passages: the one ranking of passages, for agents and for language models
  _meaning_hits / _with_more_passages / _that_fit

_passages.py — PassageMixin
  find_passages / confirm_passage: for a caller with its own language model
```

`FlamehavenFileSearch` supports three primary search modes:

- **Keyword Mode** – ranked by BM25 over words and word forms, then parts of words.
- **Semantic Mode** – ranked by the similarity of 1,000-dimensional vectors. The
  built-in ones (**Gravitas DSP Engine**) are hashes of words and parts of words:
  they compare spelling, not meaning. Rare words of the question count more.
- **Hybrid Mode** – BM25 + ChronosGrid semantic merged by their scores (the
  vectors count 0.3). See [Section 2a](#2a-hybrid-search) below.

With a language model the mode decides which passages come first. The model then also gets
the next best ones, up to 20 or as many as it can read (`LLM_CONTEXT_TOKENS`): the same
ones that `POST /api/passages` gives to an agent.

### LLM Provider Routing

Set `LLM_PROVIDER` to control which backend generates answers:

```
_use_provider_rag = (llm_provider != "gemini") or (keep_documents_here and api_key)

if _use_provider_rag:
    LocalSearchMixin._provider_search()   # BM25/semantic retrieval + external LLM
        → OllamaProvider  (POST /api/generate via httpx)
        → OpenAIProvider  (openai SDK or compatible endpoint)
        → AnthropicProvider (anthropic SDK)
        → GeminiProvider  (google-genai SDK; the API server always works like this)

elif _use_native_client:
    CloudSearchMixin._gemini_search_call()  # Gemini file_search API: only from Python, without keep_documents_here

else:
    LocalSearchMixin._local_search()         # local BM25 / semantic only
```

The active provider and model are exposed at `/health` as `llm_provider` and
`llm_model` (e.g. `"ollama/gemma4:27b"`), and in `/api/metrics` via
`config.llm_provider` / `config.local_model`.

### 2a. Hybrid Search

**Implementation:** `engine/hybrid_search.py`

```
BM25 (k1=1.5, b=0.75)
  tokenizer: split_words(): words of all scripts, without accents,
             Chinese characters by their Korean sound (letters.py)
  Lazy index per store — rebuilt only after uploads (_bm25_dirty flag)
  Corpus: main docs + chunk atoms (full 2-level coverage)

score(d) = sum(weight_i * score_i(d) / best score_i)   BM25 1.0, vectors 0.3

With vectors of a model (EMBEDDING_PROVIDER=ollama): BM25 counts as much as its best hit
has of the question (word_coverage, 0 to 1), the vectors 0.4, their scores spread from 0
to 1, and the vector of the question is made from the question as asked.

Fusion inputs:
  List A: BM25 scored results           (10 by default)
  List B: ChronosGrid semantic results  (20)
  ID key: stable URI string (collision-free across lists)

Output: (top-k docs, confidence) via _get_doc_by_uri() + word_coverage()
```

**Quality Gate:** `word_coverage` is the share of the question's words that the best
passage of the first document has. `SearchQualityGate.evaluate(confidence)` returns
`PASS` / `FORGE` / `INHIBIT` for it. FORGE augments results with keyword hits. INHIBIT
takes the keyword ranking and, if that is no better, adds `low_confidence: true`. `SearchMetaLearner` adjusts
the BM25 pool size every 100 queries via EMA alpha. See
[Hybrid_Search.md](Hybrid_Search.md#quality-gate--meta-learner).

### 2b. KnowledgeAtom 2-Level Indexing

**Implementation:** `engine/knowledge_atom.py`

Level 1 — File doc: `local://<store>/<quote(abs_path)>`
Level 2 — Chunk atoms: `local://<store>/<quote(abs_path)>#c0001`

`chunk_and_inject()`:
- Splits content into 800-char windows with 120-char overlap
- Skips chunks shorter than 80 chars (noise filter)
- Embeds each chunk via `embedding_generator.generate()`
- Injects into ChronosGrid for semantic retrieval
- Registers in `_atom_store_docs[store_name][atom_uri]` for URI lookup
- Both levels participate in BM25 corpus via `_rebuild_bm25()`

### Gravitas DSP Engine (v3.0)

Signed feature hashing of the terms and parts of words into 1,000 dimensions, with more
weight for the rare words of a question, see [Gravitas_DSP_Engine.md](Gravitas_DSP_Engine.md).

---

## 3. Storage

- **Chronos-Grid** holds the vectors in memory, as `int8` (1,000 bytes each), separately
  for each store. Everything a search needs is in memory.
- **`PERSIST_PATH`**: each store is one SQLite file. An upload writes only its own
  document, in one transaction: after a crash the store is as after the last complete
  save. New vectors are added to one `vectors-<version>.bin` for all stores; those that are
  missing at the start are generated again.
- **PostgreSQL** (`POSTGRES_ENABLED`) replaces the files; with
  `VECTOR_BACKEND=postgres` the database also compares the vectors (pgvector).
- API keys and usage are kept in two SQLite databases in `data/`.

---

## 4. FastAPI Layer & Middleware

A request passes, in this order:

1. **BodyLimitMiddleware** – refuses large bodies before they are read.
2. Usage tracking, **CORSHeadersMiddleware**, **RequestIDMiddleware**,
   **SecurityHeadersMiddleware**, **RequestLoggingMiddleware**.
3. The route: rate limit, API key (`security.py`: wrong keys per address, permission,
   store), then the search in a thread.

---

## 5. The Gates for Foreign Text

**Implementation:** `guard.py`, one file for everything that comes from documents or
from a language model:

```
file -> refuse_file() -> parser (skips hidden elements) -> clean_text() -> index
index -> build_prompt() [random marks, no access keys] -> language model
language model -> AnswerFilter [no images, no unknown addresses] -> user
```

What this does and does not achieve: [SECURITY.md](../../SECURITY.md).

---

## 6. Caching

Search responses are kept in memory (`TTLCache`) or in **Redis**. An upload or a
deletion in a store removes its answers.

---

## 7. Metrics & Observability

`flamehaven_filesearch/metrics.py` registers Prometheus collectors:

- Requests, searches, uploads, errors, rate limits.
- CPU, memory, and disk usage via `psutil`.
- Hits and misses of the cache.

---

## 8. Tests

`pytest tests/`, `black` and `ruff`, all in CI. `benchmarks/run.py` measures accuracy,
speed and attacks, see [Benchmarks.md](Benchmarks.md).

---

## 9. Document Parsing Engine

The `engine/` sub-package contains the full parsing stack:

```
engine/
  file_parser.py       — Dispatcher: BackendRegistry.get(ext) -> backend.extract()
  format_backends.py   — AbstractFormatBackend classes + BackendRegistry
  format_parsers.py    — Internal parsers: HTML, WebVTT, LaTeX, CSV, Image OCR
  parse_cache.py       — mtime-based parse result cache
  context_extractor.py — RAG chunk context window extractor
  text_chunker.py      — Structure-aware + token-aware RAG chunker (stdlib only)
  hybrid_search.py     — BM25 + fusion with the vector ranking
  letters.py           — Letters by which words are compared; table: hanja.txt
  sections.py          — Sections of papers: abstract, conclusion, ...
  knowledge_atom.py    — Chunk-level atom indexing with fragment URIs
  embedding_generator.py   — DSP v3.0 vectorizer
  chronos_grid.py      — Vector index + metadata store
  gravitas_pack.py     — Metadata compression
  intent_refiner.py    — Query analysis + search mode selection
```

**Extraction dispatch:**

Each file extension resolves to an `AbstractFormatBackend` subclass via
`BackendRegistry`. New formats plug in by subclassing and registering — no
changes to `file_parser.py` required.

**Extraction stack per backend:**
- PDF: `PDFBackend` — pymupdf → pypdf fallback
- DOCX/DOC: `DOCXBackend` / `DOCBackend` — python-docx + antiword
- XLSX: `XLSXBackend` — openpyxl multi-sheet
- PPTX: `PPTXBackend` — python-pptx text + tables
- HTML/VTT/LaTeX/CSV: stdlib-only backends (zero extra deps)
- Images: `ImageBackend` — pytesseract ([vision] extra)
- Unknown: `PlainTextBackend` — UTF-8 fallback

**Embedding**: the vector of a document is made from the beginning of its text, and
each part of it (section 2b) has its own.

---

## 10. Framework Integrations

`flamehaven_filesearch/integrations/` provides adapter classes for AI frameworks:

| Adapter | Interface | Framework |
|---|---|---|
| `FlamehavenLangChainLoader` | `BaseLoader` | LangChain |
| `FlamehavenLlamaIndexReader` | `BaseReader` | LlamaIndex |
| `FlamehavenHaystackConverter` | `BaseConverter` | Haystack |
| `FlamehavenCrewAITool` | `BaseTool` | CrewAI |

All adapters use the internal `extract_text()` + `chunk_text()` pipeline. No
external document-AI framework is installed as a dependency.

See [Framework_Integrations.md](Framework_Integrations.md) for full usage.
