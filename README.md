<div align="center">

<img src="assets/logo.png" alt="FLAMEHAVEN FileSearch" width="200">

# FLAMEHAVEN FileSearch

### Self-hosted document search engine with local indexing, hybrid retrieval, and explicit provider boundaries.

[![CI](https://github.com/flamehaven01/Flamehaven-Filesearch/actions/workflows/ci.yml/badge.svg)](https://github.com/flamehaven01/Flamehaven-Filesearch/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/flamehaven-filesearch.svg)](https://pypi.org/project/flamehaven-filesearch/)
[![PyPI downloads](https://img.shields.io/pypi/dm/flamehaven-filesearch.svg?label=PyPI%20downloads)](https://pypi.org/project/flamehaven-filesearch/)
[![GitHub stars](https://img.shields.io/github/stars/flamehaven01/Flamehaven-Filesearch?style=flat&label=stars)](https://github.com/flamehaven01/Flamehaven-Filesearch/stargazers)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)

[Quick Start](#quick-start) • [Features](#features) • [Security](#security) • [Documentation](#documentation) • [Contributing](#contributing)

</div>

---

## What It Is

FLAMEHAVEN FileSearch indexes local documents, stores retrieval artifacts on infrastructure you control, and serves search through a Python SDK or FastAPI API.

The repository combines:

- local ingestion and parsing for 34 documented file formats
- BM25 and hybrid retrieval over chunked document stores
- optional answer generation through Gemini, Ollama, OpenAI-compatible, OpenAI, or Anthropic providers
- self-hosted deployment paths for Docker, Python, and API-server usage

What it does not claim:

- third-party provider modes are not zero-trust or air-gapped
- retrieval quality depends on parser coverage, provider choice, and corpus quality
- local indexing does not by itself guarantee secure deployment

<table>
<tr>
<td width="33%" align="center">
<h3>Retrieval Core</h3>
<p>BM25, semantic, and hybrid retrieval<br/>
Built-in vectors compare spelling, not meaning<br/>
Zero heavy ML dependency in the default vectorizer</p>
</td>
<td width="33%" align="center">
<h3>Deployment Choices</h3>
<p>Docker and Python SDK entry points<br/>
Cloud-provider and local-provider modes<br/>
Explicit API and admin boundaries</p>
</td>
<td width="33%" align="center">
<h3>Trust Surface</h3>
<p>28 attacks in the repository, run against a real server<br/>
Benchmarks that you can repeat<br/>
Operational caveats kept visible in-repo</p>
</td>
</tr>
</table>

---

## Features

| Capability | Detail |
|---|---|
| **Search modes** | Keyword (BM25), semantic (vectors; similar spelling counts, so a typing error still finds the word), and hybrid (both rankings merged). English and Korean word forms |
| **Sections of a paper** | Ask for the conclusion, the methods or the limitations of a paper and get that section ([how](docs/wiki/Hybrid_Search.md#sections-of-a-paper)) |
| **Is the answer there?** | `search_confidence` says how much of the question was found; `low_confidence` marks results that probably do not answer it, and `missing_words` names the words of the question that the first document does not have ([how often they are right](docs/wiki/Benchmarks.md)) |
| **For AI agents** | An agent with its own model gets up to 20 passages to read, has its quote checked, and can have the question remembered so that it is found without a model next time ([how](docs/wiki/Search_for_AI_Agents.md)) |
| **Your own synonyms** | A file says that "vacation" is also searched as "annual leave" ([how](docs/wiki/Hybrid_Search.md#your-own-synonyms)) |
| **34 file formats** | PDF, DOCX/DOC, XLSX, PPTX, RTF, HTML, CSV, LaTeX, WebVTT, images and plain text, see [Document Parsing](docs/wiki/Document_Parsing.md) |
| **Built-in vectors** | Hashes of words and parts of words: no model, no download, the same text always gives the same vector. Ollama embeddings are optional |
| **Answers** | Gemini, OpenAI, Anthropic, Ollama or any OpenAI-compatible server; without one you get the best passages |
| **Safe with documents of others** | Hidden text is left out, documents cannot pose as the question, answers cannot carry data out in a link or image, see [Security](#security) |
| **Access** | API keys with permissions, for all stores or for one; limits and quotas per key; OAuth2/OIDC |
| **Obsidian vaults** | Frontmatter, aliases, tags, wikilinks, search for a note by its name |
| **Frameworks** | Adapters for LangChain, LlamaIndex, Haystack, CrewAI |
| **Dashboard** | Search, open the document at the passage, add and delete documents, give out keys, all in the browser |
| **Storage** | A folder (SQLite files) or PostgreSQL with pgvector; optional Redis cache |

What changed in each release: [CHANGELOG.md](CHANGELOG.md).

---

## Quick Start

### Docker

```bash
git clone https://github.com/flamehaven01/Flamehaven-Filesearch.git
cd Flamehaven-Filesearch
docker build -t flamehaven-filesearch .

docker run -d -p 8000:8000 \
  -e GEMINI_API_KEY="your_gemini_api_key" \
  -e FLAMEHAVEN_ADMIN_KEY="a_long_random_value" \
  -v "$(pwd)/data:/app/data" \
  flamehaven-filesearch
```

With a model on your own computer instead of Gemini (`ollama pull gemma4:26b` first), replace the line with `GEMINI_API_KEY` by:

```bash
  -e LLM_PROVIDER=ollama \
  -e LOCAL_MODEL=gemma4:26b \
  -e OLLAMA_BASE_URL=http://host.docker.internal:11434 \
```

Without either line there is no language model, and answers are the best passages of the documents.

Without Docker:

```bash
pip install "flamehaven-filesearch[api,parsers]"
export FLAMEHAVEN_ADMIN_KEY="a_long_random_value"
export PERSIST_PATH="./data/index"
flamehaven-api
```

The server runs at `http://localhost:8000`, the dashboard at `http://localhost:8000/dashboard/`.

### REST API

```bash
# 1. Create a key. "store:handbook" limits it to that store; leave it out for all stores
curl -X POST http://localhost:8000/api/admin/keys \
  -H "Authorization: Bearer $FLAMEHAVEN_ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name": "intranet", "permissions": ["upload", "search", "stores", "store:handbook"]}'

# 2. Create the store and upload a document
curl -X POST http://localhost:8000/api/stores \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -d '{"name": "handbook"}'
curl -X POST http://localhost:8000/api/upload/single \
  -H "Authorization: Bearer $API_KEY" \
  -F "file=@handbook.pdf" -F "store=handbook"

# 3. Search
curl -X POST http://localhost:8000/api/search \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -d '{"query": "How many days may I work from home?", "store_name": "handbook", "search_mode": "hybrid"}'
```

### Python

```python
from flamehaven_filesearch import Config, FlamehavenFileSearch

# without a language model: the answer is the best passage
fs = FlamehavenFileSearch(config=Config(persist_path="./index"), allow_offline=True)
fs.create_store("handbook")
fs.upload_file("handbook.pdf", store_name="handbook")
result = fs.search("How many days may I work from home?", store_name="handbook", search_mode="hybrid")

print(result["answer"])
print([source["title"] for source in result["sources"]], result["search_confidence"])
```

---

## Installation

```bash
# Core package (HTML, CSV, LaTeX, WebVTT, plain-text parsing included — zero extra deps)
pip install flamehaven-filesearch

# + Document parsers: PDF (pymupdf/pypdf), DOCX, XLSX, PPTX, RTF
pip install flamehaven-filesearch[parsers]

# + Image OCR (Pillow + pytesseract; requires Tesseract system binary)
pip install flamehaven-filesearch[vision]

# + A language model: google (Gemini), openai, anthropic or ollama
pip install flamehaven-filesearch[google]

# + REST API server (FastAPI + uvicorn)
pip install flamehaven-filesearch[api]

# + HNSW vector index
pip install flamehaven-filesearch[vector]

# + PostgreSQL backend
pip install flamehaven-filesearch[postgres]

# Everything
pip install flamehaven-filesearch[all]

# Build from source
git clone https://github.com/flamehaven01/Flamehaven-Filesearch.git
cd Flamehaven-Filesearch
pip install -e ".[api,parsers]"
```

### Framework Integrations

Framework SDKs (LangChain, LlamaIndex, etc.) are imported lazily — install only
what you need:

```python
# LangChain  (pip install langchain-core)
from flamehaven_filesearch.integrations import FlamehavenLangChainLoader
docs = FlamehavenLangChainLoader("report.pdf", chunk=True).load()

# LlamaIndex  (pip install llama-index-core)
from flamehaven_filesearch.integrations import FlamehavenLlamaIndexReader
nodes = FlamehavenLlamaIndexReader(chunk=True).load_data(["report.pdf", "slides.pptx"])

# Haystack  (pip install haystack-ai)
from flamehaven_filesearch.integrations import FlamehavenHaystackConverter
result = FlamehavenHaystackConverter().run(sources=["report.pdf"])

# CrewAI  (pip install crewai)
from flamehaven_filesearch.integrations import FlamehavenCrewAITool
tool = FlamehavenCrewAITool()           # pass to your agent's tools list
```

---

## Trust Boundary

- Document parsing and indexing happen locally inside the process you run.
- Answer generation can cross an external-provider boundary when `LLM_PROVIDER` is set to a cloud service.
- Ollama mode keeps generation local, but still depends on your own model/runtime configuration.
- Security posture depends on how you deploy the API server, manage admin keys, and expose the service.
- [SECURITY.md](SECURITY.md) says what is checked and what is not.

---

## Configuration

### LLM Provider Selection

One environment variable chooses the language model:

| `LLM_PROVIDER` | Required variables | Notes |
|---|---|---|
| `gemini` (default) | `GEMINI_API_KEY` | Documents stay on the server; Gemini gets the passages that were found and writes the answer. Without the key: no language model, answers are passages |
| `ollama` | `LOCAL_MODEL`, `OLLAMA_BASE_URL` | Local inference via Ollama — Gemma 4/3, Llama 3.2, Qwen 2.5, Mistral, Phi-4 … |
| `openai` | `OPENAI_API_KEY` | OpenAI or any OpenAI-compatible endpoint |
| `anthropic` | `ANTHROPIC_API_KEY` | Anthropic Claude |
| `openai_compatible` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` | vLLM, LM Studio, Kimi, etc. |

Outside Docker each model needs its own package: `pip install "flamehaven-filesearch[ollama]"`, or `[google]`, `[openai]` (also for `openai_compatible`) or `[anthropic]`. Without `[google]` answers are passages, as without a key. Without one of the others `/health`, searches and uploads answer 503, and the log names the command that installs it (up to v1.12.0, a server without `[ollama]` started, and each search ended with "gave no answer"). The Docker image contains all of them.

```bash
# Gemini (default)
export GEMINI_API_KEY="your_google_gemini_api_key"

# Ollama (fully local)
export LLM_PROVIDER=ollama
export LOCAL_MODEL=gemma4:26b          # or gemma4:e4b, qwen2.5:7b, llama3.2 …
export OLLAMA_BASE_URL=http://localhost:11434

# OpenAI
export LLM_PROVIDER=openai
export OPENAI_API_KEY="sk-..."
export DEFAULT_MODEL=gpt-4o-mini       # optional override

# Anthropic
export LLM_PROVIDER=anthropic
export ANTHROPIC_API_KEY="sk-ant-..."
```

### Required Environment Variables

```bash
export FLAMEHAVEN_ADMIN_KEY="your_secure_admin_password"
# For written answers also the credentials of one provider above
```

### Optional Configuration

```bash
export HOST="0.0.0.0"              # Bind address
export PORT="8000"                  # Server port
export PERSIST_PATH="./data/index"   # Keeps the documents; without it they are lost at a restart
export CACHE_BACKEND="redis"        # Shared cache, needs flamehaven-filesearch[redis]
export REDIS_HOST="localhost"       # Redis server
export REDIS_PORT="6379"            # Redis port
export MAX_OUTPUT_TOKENS="1024"     # Max answer tokens
export TEMPERATURE="0.5"            # Model temperature (0.0–1.0)
export MAX_SOURCES="5"              # Max source documents per answer
```

### Obsidian / Local Vault Configuration

For Markdown-heavy vaults, enable Obsidian light mode:

```bash
export OBSIDIAN_LIGHT_MODE=true
export OBSIDIAN_CHUNK_MAX_TOKENS=256
export OBSIDIAN_CHUNK_MIN_TOKENS=32
export OBSIDIAN_CONTEXT_WINDOW=1
export OBSIDIAN_RESPLIT_CHUNK_CHARS=1200
export OBSIDIAN_RESPLIT_OVERLAP_CHARS=160
```

This path preserves note structure and improves retrieval on dense vaults with many related notes. Operational details: [Obsidian Light Mode](docs/wiki/Obsidian_Light_Mode.md)

All settings: [Configuration Reference](docs/wiki/Configuration.md).

---

## Performance

Measured on one Windows PC with 8 processors, with the built-in vectors and without a language model:

| | v1.6.5 | v1.9.0 |
|---|---|---|
| Right document first, `hybrid` / `keyword` / `semantic` (43 questions not used while improving the search, 178 documents) | 77% / 28% / 30% | 86% / 86% / 86% |
| Search in 1,000 documents, `hybrid` / `keyword` | 207 ms / 80 ms (commit `ec6f555`, shortly after v1.6.5) | 22 ms / 16 ms (v1.8.0 in the same turns: 66 ms / 28 ms) |
| Add a small file to 214 real documents | 2,349 ms (v1.7.0) | 43 ms |
| Attacks stopped, of 28 | 0 | 28 |

v1.10.0, v1.11.0 and v1.12.0 find the right document exactly as often as v1.9.0 and stop the same 28 attacks. Their speed was not measured again.

**The search matches words**, not meanings. [Your own synonyms](docs/wiki/Hybrid_Search.md#your-own-synonyms) can name other words for the same thing. On 15 kinds of text (116 documents, 395 questions), v1.9.0 `hybrid` showed the right passage for 89% of the questions asked in the words of the document, 28% of those in other words, and 20% of those about a meaning the text does not state ([details](docs/wiki/Benchmarks.md#fifteen-kinds-of-text)).

How it was measured, what does not work well, and how to repeat it: [Benchmarks](docs/wiki/Benchmarks.md).

---

## Architecture

```mermaid
flowchart TD
    Client(["Client\n(HTTP / SDK)"])

    subgraph API["REST API Layer (FastAPI)"]
        Upload["/api/upload"]
        Search["/api/search"]
        Admin["/api/admin"]
    end

    subgraph Engine["Engine Layer"]
        FP["FileParser\n+ BackendRegistry\n(34 formats)"]
        Cache["ParseCache\n(mtime-based)"]
        Chunker["TextChunker\n+ KnowledgeAtom\n(chunk atoms)"]
        DSP["DSP v3.0\nEmbedding Generator\n(no model)"]
        BM25["BM25 + Vectors\nHybrid Search"]
        Scorer["IntentRefiner\n(keywords)"]
    end

    subgraph Storage["Storage Layer"]
        SQLite[("SQLite folder or\nPostgreSQL")]
        Vec[("Vector Store\n(local / pgvector)")]
        Redis[("Redis Cache\n(optional)")]
    end

    subgraph LLM["LLM Provider (env: LLM_PROVIDER)"]
        Gemini["Gemini\n(cloud)"]
        Ollama["Ollama\n(local)"]
        OAI["OpenAI /\nAnthropic /\nCompatible"]
    end
    Metrics["Metrics Logger"]

    Client --> Upload & Search & Admin
    Upload --> Gate["guard.py\nno programs, no hidden text"]
    Gate --> FP
    FP <-->|"cache hit/miss"| Cache
    FP --> Chunker
    Chunker --> DSP
    DSP --> Vec
    FP --> SQLite

    Search --> Scorer
    Scorer --> DSP
    DSP --> Vec
    Scorer -->|"gemini"| Gemini
    Scorer -->|"ollama"| Ollama
    Scorer -->|"openai/anthropic"| OAI
    LLM --> Out["guard.py\nno foreign links or images"]
    Out --> Client

    Admin --> Metrics
    Admin --> SQLite
    Storage <-->|"read / write"| Redis
```

> Full layer detail: [Architecture.md](docs/wiki/Architecture.md)

---

## Security

Documents are text from strangers, and a language model may follow what is written in them. So every document passes four gates (`flamehaven_filesearch/guard.py`):

1. **No programs, no archive bombs.** What an Office file unpacks to is limited.
2. **No hidden text.** Invisible characters, hidden HTML elements, Markdown comments, white or tiny text in Word and PDF files do not enter the index.
3. **Documents stay documents.** The prompt marks them with a random code that changes with every question. Access keys of known formats are replaced in prompts, answers and passages.
4. **Answers carry nothing out.** Images are removed, and links to addresses that are not in your documents.

Around it: API keys for single stores, a stop after 20 wrong keys per minute, size limits before a body is read, security headers, a log with request numbers.

`python benchmarks/run.py attacks` runs 28 attacks against a real server: v1.6.5 stops none of them, v1.12.0 stops all. That is no proof of safety. A model can still be persuaded by text that everybody can see, so check answers that matter. Limits, and how to report a problem: [SECURITY.md](SECURITY.md).

Use HTTPS (nginx, Traefik) and a random admin key:

```bash
export FLAMEHAVEN_ADMIN_KEY=$(openssl rand -base64 32)
```

---

## Roadmap

[ROADMAP.md](ROADMAP.md)

---

## Troubleshooting

<details>
<summary><b>401, 403 or 429</b></summary>

- **401**: no key, a wrong one or an expired one. The header is `Authorization: Bearer sk_live_...`; keys are created with the value of `FLAMEHAVEN_ADMIN_KEY`.
- **403**: the key does not have the permission, or is for another store. Opening a whole document needs `documents:read` and deleting one `documents:delete`; keys from before v1.12.1 have neither.
- **429**: the limit of the key or of the address, or too many wrong keys. `Retry-After` says how long to wait.

```bash
# Create a new key
curl -X POST http://localhost:8000/api/admin/keys \
  -H "Authorization: Bearer $FLAMEHAVEN_ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"debug","permissions":["search"]}'
```
</details>

<details>
<summary><b>Slow searches</b></summary>

1. Most of the time is usually the language model: compare with a server that has neither `LLM_PROVIDER` nor `GEMINI_API_KEY`.
2. Check that NumPy is installed. `[api]` brings it; with the core package alone, add it with `pip install numpy`. Without it a `semantic` search over 12,800 passages takes about 0.2 s instead of less than 0.05 s.
3. The first search after an upload builds the keyword index again. Upload many files with `/api/upload/multiple`.
</details>

<details>
<summary><b>High memory usage</b></summary>

All documents and vectors are held in memory. Split them into several servers, lower `MAX_FILE_SIZE_MB`, or limit the cache with `CACHE_MAX_SIZE`.
</details>

More: [Troubleshooting Guide](docs/wiki/Troubleshooting.md).

---

## Documentation

| Topic | Description |
|-------|-------------|
| [Document Parsing](docs/wiki/Document_Parsing.md) | Supported formats, internal parsers, RAG chunking |
| [Hybrid Search](docs/wiki/Hybrid_Search.md) | How documents are ranked, and how `search_confidence` is computed |
| [Search for AI Agents](docs/wiki/Search_for_AI_Agents.md) | Passages, checked quotes and remembered questions for Claude Code, Codex and other agents |
| [Obsidian Light Mode](docs/wiki/Obsidian_Light_Mode.md) | Markdown-first vault ingest, exact note resolution, dense-note retrieval tuning |
| [Framework Integrations](docs/wiki/Framework_Integrations.md) | LangChain, LlamaIndex, Haystack, CrewAI adapters |
| [API Reference](docs/wiki/API_Reference.md) | REST endpoints, payloads, rate limits |
| [Architecture](docs/wiki/Architecture.md) | How all layers fit together |
| [Configuration Reference](docs/wiki/Configuration.md) | Full list of environment variables and config fields |
| [Production Deployment](docs/wiki/Production_Deployment.md) | Docker, systemd, reverse proxy, scaling tips |
| [Troubleshooting](docs/wiki/Troubleshooting.md) | Step-by-step debugging playbook |
| [Built-in vectors](docs/wiki/Gravitas_DSP_Engine.md) | What they can do and what not |
| [pgvector](docs/PGVECTOR_TUNING.md) | Tuning the PostgreSQL backend |
| [Benchmarks](docs/wiki/Benchmarks.md) | Accuracy, speed, attacks, and how to repeat them |
| [Release and Tagging](docs/wiki/Release_and_Tagging.md) | Release checklist and tag policy |

These Markdown files live inside the repository so they stay versioned alongside the code. Feel free to contribute improvements via pull requests.

### Additional Resources

- **[Interactive API Docs](http://localhost:8000/docs)** - OpenAPI/Swagger interface (when server is running)
- **[CHANGELOG](CHANGELOG.md)** - Version history and release notes
- **[Docs Hub](docs/wiki/README.md)** - Versioned documentation index
- **[CONTRIBUTING](CONTRIBUTING.md)** - How to contribute code
- **[Examples](examples/)** - Sample integrations and use cases

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup and guidelines. The tests:

```bash
pip install -e ".[dev,api]"
pytest tests/
black --check flamehaven_filesearch/ tests/ examples/
ruff check flamehaven_filesearch/ tests/ examples/
```

### Contributors

<a href="https://github.com/flamehaven01/Flamehaven-Filesearch/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=flamehaven01/Flamehaven-Filesearch" />
</a>

---

## Community & Support

- **Discussions:** [GitHub Discussions](https://github.com/flamehaven01/Flamehaven-Filesearch/discussions)
- **Bug reports:** [GitHub Issues](https://github.com/flamehaven01/Flamehaven-Filesearch/issues)
- **Security:** security@flamehaven.space
- **General:** info@flamehaven.space

---

## License

Distributed under the MIT License. See [LICENSE](LICENSE) for more information.

---

## Acknowledgments

Built with amazing open source tools:

- [FastAPI](https://fastapi.tiangolo.com/) - Modern Python web framework
- [Google Gemini](https://ai.google.dev/) - Default language model
- [SQLite](https://www.sqlite.org/) - Lightweight, embedded database
- [Redis](https://redis.io/) - In-memory caching (optional)

---

<div align="center">

Built by the Flamehaven Core Team

</div>
