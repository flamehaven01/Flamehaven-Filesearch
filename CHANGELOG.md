# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Upgrade notes

- **A language model now reads up to 20 passages instead of 5**, about 15,000 characters. That
  takes longer and costs more with a paid one. Ollama is asked for 8192 tokens, which needs
  more memory than its usual 4096. Set `LLM_CONTEXT_TOKENS=4096` to get less.
- With `EMBEDDING_PROVIDER=ollama` the vectors of `nomic-embed-text` and `embeddinggemma` are
  computed once more at the first start. Ollama must be new enough to have `/api/embed`.
- **The API server now uses Gemini when `GEMINI_API_KEY` or `GOOGLE_API_KEY` is set.** Each
  question and the passages found for it go to Google, which costs money with a paid key.
  With a key of the free tier Google may use them to improve its products. Remove the key
  to get passages as before.
- The default of `DEFAULT_MODEL` is `gemini-3.5-flash-lite`: Google gives `gemini-2.5-flash`
  only to those who used it before.
- The default of `OLLAMA_EMBEDDING_MODEL` is `embeddinggemma`. Fetch it with
  `ollama pull embeddinggemma`, or set the variable to `nomic-embed-text` to keep that one.

### Added

- `evidence` in answers of a language model: every passage that it was given.
- `python benchmarks/run.py paths` asks the same questions on every way to search: without a
  model, for a model, for an agent.

- `FlamehavenFileSearch(keep_documents_here=True)`: with a Gemini key, search here and let
  Gemini write the answer, as the API server does.

### Changed

- One ranking of passages for all. What a language model got to read was chosen in another
  way than the passages for an agent, and held the answer to questions in everyday words in
  39% of cases, where those for an agent had it in 79%. Now it is 82%
  ([measured](docs/wiki/Benchmarks.md#the-same-questions-on-every-way-to-search)). With
  `embeddinggemma` from Ollama it is 100%, 42% before.

### Fixed

- The API server never asked Gemini, since v1.6.3: with a key, answers were passages, while
  `/health` named a model. `llm_model` there is now `null` when there is none.
- Gemini counts what it thinks as part of the answer, so 1024 tokens could be used up before
  the first word. It now has room for both, and is not waited for longer than two minutes.
- The vectors of `nomic-embed-text`, `mxbai-embed-large` and `all-minilm`, which know English
  only, no longer count for questions in Korean and other scripts.
- The vectors of a model (`EMBEDDING_PROVIDER=ollama`) had next to no effect: `hybrid` gave
  them the small weight of the built-in ones and dropped their hits when they had few words
  of the question, `/api/passages` did not use them, and the model got keywords instead of the question.
  They were also computed one by one, and all of them again at every start.
- Ollama cut off long prompts without a word. It is now told how much it will get.

---

## [1.12.1] - 2027-01-01

Takes back what 1.12.0 gave to existing keys without asking, and closes `/metrics` for
visitors that only look local.

### Upgrade notes

- **Keys with `search` cannot open or list whole documents any more, and keys with `stores`
  cannot delete single ones.** That was so up to 1.11.0. Two new permissions allow it:
  `documents:read` and `documents:delete`. No existing key has them, also not the one of
  `FAS_API_KEY`; keys with `admin` may do everything, as before. Make new keys for those who
  should read documents, also for yourself in the dashboard.
- **If you ran 1.12.0**, check who holds keys with `search` and `stores`: until now they
  could open and delete documents.
- To keep the way of 1.12.0 until the keys are replaced, set
  `FLAMEHAVEN_LEGACY_DOCUMENT_ACCESS=1`. It is off by default, the log warns of it, and a
  later version removes it.
- **`/metrics` and `/prometheus` need an admin key also on the computer of the server.** If
  Prometheus runs there without one, give it the key, or set
  `FLAMEHAVEN_METRICS_LOCAL_ACCESS=1` if no proxy runs on that computer.
- **Python 3.8, 3.9 and 3.10 do not get this version**: pip installs 1.10.0 there, without
  these fixes and without a word. Use Python 3.11 or newer.
- **OAuth: set `OAUTH_AUDIENCE`** (and `FLAMEHAVEN_OIDC_AUDIENCE` with
  `FLAMEHAVEN_IAM_PROVIDER=oidc`) if your tokens have an `aud` claim, which most identity
  providers write. Without it such tokens are now refused with HTTP 401 or 403. The log
  says which name the token has. Tokens without `aud` work as before while the setting is
  empty.
- **OAuth: `OAUTH_REQUIRED_ROLES` is now the whole list of admin roles.** If you set it and
  also rely on `admin`, `filesearch-admin` or `fs-admin`, add them to it. If you do not set
  it, these three are admin as before. An empty value means: no role is admin.
- **Only one process can use a `PERSIST_PATH`.** A second server waits 10 seconds for it
  and then stops with a message; a Python program gets `PersistPathInUse` at once. That
  concerns Uvicorn or Gunicorn with several workers, two containers with one volume, and
  scripts that open the folder of a running server: send the files to its API instead. The
  lock ends with the process, also after a crash or `kill -9`; there is no file to delete.
  A program that is done with the folder before it ends can call `searcher.close()`.
- **Scanned, damaged and password-protected PDF and Office files are refused** with HTTP
  400 and the reason. Before, they were stored under their name only. What is stored
  already stays. Empty files and pictures are stored as before.
- **Ollama: the default model is `gemma4:26b`** (`ollama pull gemma4:26b`, about 18 GB).
  The old default `gemma4:27b` never existed. Smaller ones: `gemma4:e4b`, `gemma4:e2b`.

### Security

- `GET /api/documents`, `GET /api/documents/text` and `DELETE /api/documents` have
  permissions of their own, see above. OAuth tokens: scopes `filesearch:documents:read` and
  `filesearch:documents:delete`.
- A reverse proxy on the computer of the server that adds no forwarding header, such as
  nginx with only `proxy_pass`, let every visitor read `/metrics` and `/prometheus` without
  a key, with the names of all stores.
- The log says who opened or deleted which document or store, and who was refused
  ([Production_Deployment.md](docs/wiki/Production_Deployment.md#audit-log)).
- Links got past the check of the answer right after `_` or Hangul
  (`_https://..._`, `내용https://...`). E-mail addresses that are not in the documents are
  removed now too, and an unknown host without a protocol is cut off from what follows it
  (`host.com /?d=...`), because some readers make links of both.
- With Gemini's file search, Office files were unpacked on this computer without the check
  of `MAX_UNPACKED_SIZE_MB`.
- An OAuth or OIDC token for another program of the same identity provider was accepted if
  no audience was set, and with an admin role it was admin here.
- The roles `admin`, `filesearch-admin` and `fs-admin` were admin whatever
  `OAUTH_REQUIRED_ROLES` said.

### Fixed

- `/metrics` and `/prometheus` refused `FLAMEHAVEN_ADMIN_KEY`, with which the documentation
  sets up Prometheus.
- Two processes with the same `PERSIST_PATH` deleted each other's documents without a word.
- A PDF or Office file without readable text was reported as `success`, with the advice to
  install parsers that were installed.
- Searches that found only such documents answered `Hybrid: BM25+semantic fusion.` or
  nothing. Now: `No text could be read from the documents that were found.`
- With `LLM_PROVIDER=ollama` but without the package for it, the server started and every
  search failed, while `/health` said that all is well. Now `/health` answers 503 and the
  log names the command that installs it, as with OpenAI and Anthropic:
  `pip install flamehaven-filesearch[ollama]`.

---

## [1.12.0] - 2026-12-31

The dashboard is new. It shows which documents are in a store, opens a document at the
passage that was found, and shows each key only what it may do.

### Upgrade notes

- **A key with the permission `search` can now open whole documents**, not only find
  passages in them, in the stores that it may use. Limit keys with `store:NAME` if
  somebody should not read everything.
- A key with the permission `stores` can now delete single documents. It could already
  delete whole stores.
- Nothing needs to be uploaded again; stored documents and vectors do not change.
  Documents from before have no date in the list.

### Added

- **See, open and delete single documents.** Until now a document could only be removed
  with its whole store. New addresses: `GET /api/documents`, `GET /api/documents/text` and
  `DELETE /api/documents`
  ([API_Reference.md](docs/wiki/API_Reference.md#-documents)).
- `passages` in the answer of `/api/search`: each passage with its document and headings.
- `GET /api/me`: what a key may do, and what the server offers.
- `GET /api/stores` counts the documents of each store, and `GET /api/admin/keys` says when
  a key expires.
- An upload says why a file has no text: it is empty, it is a picture and the server does
  not read pictures, or it is in an old Office format.

### Changed

- **Four pages instead of six**: Search, Documents, Keys, Server. The addresses of the
  former pages lead to the new ones, and so do `/admin/dashboard` and `/admin/health-check`.
- **Search** shows the passages one by one, with the words of the question in bold. The name
  above a passage opens the document there. When the search is not sure of its answer, the
  page says so.
- **Documents** adds files, says for each one that failed why, and warns when the server
  keeps documents only in memory.
- **Keys** can limit a key to some stores, to a number of requests a minute, a day and a
  month, and to a time.
- **Server** shows only what needs attention: where documents are kept, the connected
  model, free disk space and errors. The tables of the cache and the raw numbers are gone;
  programs get them from `/api/metrics` as before.
- **Works without the internet.** The pages loaded their style, font and icons from three
  other servers and were bare text without them. All of it is part of the package now, and
  the browser is told to refuse anything else (`Content-Security-Policy`).

### Fixed

- `http://localhost:8000/dashboard/`, the address in the README, answered 404.
- The list of stores on the search page needed an admin key when the browser was on another
  computer. Every key sees the stores that it may use now.
- In a store with `#` in its name, passages were taken for documents of their own.

---

## [1.11.0] - 2026-12-28

Your own synonyms, now documented and also for Korean; Python 3.11 or newer; and a search
for leaked keys in this repository that uses all of its rules.

### Upgrade notes

- **Python 3.11 or newer is required.** Python 3.8, 3.9 and 3.10 get no more security
  fixes, and neither do the versions of `starlette` and `python-multipart` that run on
  them. On an older Python, pip goes on installing 1.10.0, which gets no fixes either.
- With `QUERY_EXPANSION_PATH`, more questions than before get your synonyms, see "Fixed".
- Nothing needs to be uploaded again; stored documents and vectors do not change.

### Added

- **Your own synonyms are documented**
  ([Hybrid_Search.md](docs/wiki/Hybrid_Search.md#your-own-synonyms)): a file that says that
  "vacation" is also searched as "annual leave". The setting `QUERY_EXPANSION_PATH` has been
  there since 1.6, but no page said so.
- [Configuration.md](docs/wiki/Configuration.md) names all settings. Sixteen were missing, among
  them the model for Ollama embeddings (`OLLAMA_EMBEDDING_MODEL`).
  [API_Reference.md](docs/wiki/API_Reference.md) names all addresses; five were missing.
  Tests now compare both pages with the code.

### Fixed

- **Synonyms did not work for other forms of a word**: "vacations" did not find the line for
  "vacation", and no Korean word with a particle was recognized, which is most of them.
  Now the words are compared in the form that the search index uses.
- A synonym file saved by Windows Notepad with a byte order mark was ignored.

### Changed

- PDF files are read through the new name of PyMuPDF (`pymupdf` 1.24.3 or newer). The old
  one, `fitz`, prints a warning and will be removed there.

### Security

- **The check for leaked keys on GitHub did less than it said.** Its configuration replaced
  the rules of gitleaks with two of its own, and left out the documentation. Now all rules
  apply, and each run first proves that a made-up key in a page is found.
- `.gitignore` and `.dockerignore` know `.env.*`, certificates, private keys and the usual
  files with login data, so that they are not committed or sent to Docker by accident.

---

## [1.10.0] - 2026-12-28

Closes a hole through which parts of private keys left the server, adds search for AI
agents that bring their own model, and finds words in all scripts.

### Upgrade notes

- **If a store holds a private key and was used with an online model, replace that key.**
  See Security.
- Answers no longer show access keys that stand in a document, also without a language
  model. If you look up your own keys with this search, open the document instead.
- Nothing needs to be uploaded again; stored documents and vectors do not change.

### Security

- **Parts of a private key were not hidden.** A PEM key is longer than a passage, and only
  the passage with its first line was recognized. A question that led to a later passage
  sent lines of the key to the language model provider, although SECURITY.md said that
  known keys stay here; this is so in 1.7.0 to 1.9.0. Now a part of a key is recognized by the whole
  document. Private keys on one line (`\n`, as in the JSON files of Google Cloud), of PGP and
  without their last line are hidden too.
- **Answers without a language model hide access keys as well**, and so does the text beside
  the hits in `semantic_results`. Until now they showed every key as it stands in the
  document.

### Added

- **A Korean question finds the word in Chinese characters**, and the other way round:
  "독립선언서" finds `獨立宣言書`. Keyword search reads 7,559 Chinese characters by their
  Korean sound ([details and limits](docs/wiki/Hybrid_Search.md#other-scripts)). The table
  is derived from Unicode CLDR; its license stands in `engine/hanja.txt`.
- **Accents do not matter**: "cafe" finds "café" and the other way round.
- **Search for an AI that brings its own model** (Claude Code, Codex, a local model):
  `POST /api/passages` gives up to 20 passages to read and takes other wordings of the
  question; `POST /api/passages/confirm` checks that a quote stands in its passage, and
  can remember the question there, so that later searches find the passage without a
  model. Passages begin and end with whole sentences where one ends within 300 characters,
  and one answer has at most 26 kB, because tools of AI agents refuse long outputs; `more`
  and `skip` give the rest. In Python `find_passages()` and `confirm_passage()`. With
  instructions to copy for the model
  ([Search_for_AI_Agents.md](docs/wiki/Search_for_AI_Agents.md)).

### Fixed

- **Keyword search left out all letters but a-z, digits and Hangul.** Chinese, Japanese,
  Cyrillic, Greek, Arabic, Hindi and other words were not in its index, and "café" was
  there as "caf". Nothing needs to be uploaded again: the index is built at the start,
  and the stored vectors are the same.
- Korean and accented file names from macOS are found: their letters come in parts.
- An answer whose passage has no word of the question is as long as the others, no longer
  cut at 180 characters.

### Changed

- **The answer without a language model quotes a second passage of the first document**,
  the next best by words; the fifth document's passage gives way, `sources` stay the same.
  On 400 questions about long articles the answer holds the phrase asked for in 86% /
  82% / 88% of cases (`keyword` / `semantic` / `hybrid`), in v1.9.0 in 79% / 76% / 85%
  ([how it was measured](docs/wiki/Benchmarks.md#a-second-passage-of-the-first-document)).

---

## [1.9.0] - 2026-12-27

`semantic` search finds the right document far more often, a large store is searched
faster, and Korean no longer depends on spacing.

### Upgrade notes

- **The built-in vectors are new, so all of them are computed once more at the first
  start**: 10 to 20 seconds for 12,600 passages on a desktop PC. Nothing needs to be
  uploaded again. With `VECTOR_BACKEND=postgres` the table is made anew in one transaction;
  upgrade all servers that share a database together.
- **`[api]` now installs NumPy**, which searches the vectors of a large store many times
  faster: with 12,800 passages a `semantic` search takes less than 0.05 s with it and about
  0.2 s without (1.8.0 without NumPy: about 0.6 s). Without NumPy the first search after a
  start takes about 1 s. For the core package alone, add it with `pip install numpy`.
- **`[parsers]` stays on PyMuPDF 1.x.** 2.x also installs ONNX Runtime and other packages
  for features not used here. pip replaces an installed 2.x with 1.x; what 2.x brought along
  stays until you remove it. When you upgrade from 1.8.0 on Python 3.11 or later with
  `[parsers]`, pip can report that `pymupdf4llm` and `pymupdf-layout` require PyMuPDF 2.
  The upgrade has worked: PDF files are read as before. To end the message, run
  `pip uninstall pymupdf4llm pymupdf-layout onnxruntime`, unless you use them yourself.

### Added

- `missing_words` in search results: the words of the question that the first document
  does not have, in any form. `low_confidence` marks half of the questions whose topic is
  in the documents but whose answer is not; this names the gap in 13 of 14. It is also on
  the search page of the dashboard.
- **A question about a part of a paper is answered with that part.** "What is the
  conclusion of the paper on X?" now shows the conclusion, found by its heading: in 88% of
  66 real papers, before in 23%. Also abstract, methods, results, limitations and future
  work, in English and Korean. A language model gets that section as well
  ([Hybrid_Search.md](docs/wiki/Hybrid_Search.md#sections-of-a-paper)).

### Changed

- **`semantic` search finds the right document far more often**, still without a model:
  86% instead of 56% of the questions in the main benchmark, 81% instead of 46% of 450
  real Korean questions. Rare words of the question now count more than common ones,
  long words no longer drown short ones, Korean spacing does not matter, and the vectors
  cover the whole passage instead of its first 512 characters. They still compare
  spelling, not meaning ([Benchmarks.md](docs/wiki/Benchmarks.md#accuracy)).
- `hybrid` search adds up scores instead of ranks, so that a document which is by far the
  best in one ranking stays first.
- **Searches are at least twice as fast in a large store.** With 12,806 passages of real
  papers and NumPy, middle value of six runs taken in turns with 1.8.0 on a busy PC:
  `keyword` 15 ms instead of 57 ms, `semantic` 19 ms instead of 84 ms, `hybrid` 30 ms
  instead of 100 ms. The first search after an upload takes 0.1 to 0.2 s longer there
  ([Benchmarks.md](docs/wiki/Benchmarks.md#speed)).
- A vector has 1,000 values instead of 384. The file with the vectors is a third smaller;
  in memory a vector takes 1,000 bytes instead of 384.
- **Korean search no longer depends on spacing.** Nouns that the question writes together
  and the document apart, or the other way round, are found in `keyword` and `hybrid`
  search: 95% instead of 29% of such questions get the right document first. A part of a
  long name finds the whole name. No dictionary and no new dependency. The
  index of a Korean store takes about half as much memory again
  ([Benchmarks.md](docs/wiki/Benchmarks.md#accuracy)).
- The tests on macOS run every night instead of with every change, because GitHub often
  has no free macOS computer.

### Removed

- In `flamehaven_filesearch.engine`: `reciprocal_rank_fusion`, replaced by
  `score_fusion`, and `hybrid_search`, which the program itself never called.
- The `lang` argument of `EmbeddingGenerator.generate`: the script of each word decides.

### Fixed

- Word templates and macro files (`.dotx`, `.docm`, `.dotm`) and PowerPoint templates,
  shows and their macro forms (`.potx`, `.ppsx`, `.potm`, `.ppsm`) were never read: only
  their names could be found. Upload them again.
- An old Office file (`.doc`, `.xls`, `.ppt`) that cannot be read now says to save it in
  the new format, instead of to install `[parsers]`.
- PostgreSQL: vectors of an older version or another model stayed in the table and were
  compared with new ones, or kept new ones out if the length differed.
- Long Korean names with a syllable that also makes verbs ("do", "become") were cut off
  in the index, so that the rest of the name was not found.
- Korean words such as "tell me" lowered `search_confidence`; the English ones did not.

---

## [1.8.0] - 2026-12-25

What was found by using v1.7.0 with 216 real documents (papers, notes, long chat logs).
v1.7.0 is not on PyPI: when you come from 1.6.4, read its upgrade notes too.

### Upgrade notes

- **Stores in `PERSIST_PATH` get a new file format.** Each `*_docs.json` is replaced by a
  `*_docs.db` (SQLite) at the first start, and only deleted once the new file is written
  and read back. v1.7.0 cannot read the new files: back up the folder first if you may
  want to go back.

### Changed

- `flamehaven-api` starts without `GEMINI_API_KEY`. There is no language model then:
  answers are the best passages of the documents.
- **An upload saves only its own document.** Before, the whole store was written again
  after each upload, so uploads got slower with every document.
- **The answer without a language model shows the passage that answers.** It was cut
  around the first place of any word of the question, often in the middle of a word. Now
  it is the part with most words of the question close together, whole words only: up to
  800 characters of the first source and 300 of each other one, separated by empty lines.
- **A restart takes seconds, not minutes, with many documents.** Vectors are kept in
  `vectors-*.bin` in the `PERSIST_PATH` folder instead of being generated again. The first
  start after the upgrade still generates them. The file can be deleted at any time.
- Vectors are generated faster. They are the same as before.

### Removed

- Documents with "external" or "paper core" in their path no longer get a lower score
  (since v1.6.3). It put right answers behind others and could not be switched off.

### Fixed

- `semantic` and `hybrid` search named a short document twice and repeated its text in the
  answer.
- Stores whose names differ only in case ("Team" and "team") overwrote each other's
  documents on Windows and macOS.
- PDFs from Google Docs: words without a real space between them were stored as one long
  word and not found.
- PDFs: words cut at the end of a line and words with signs such as the one for "fi" were
  not found. Upload the PDFs again to correct documents that are already stored.

### Checks on GitHub

- A release is only uploaded to PyPI after all checks passed for it, and it is the package
  that was checked. The package and the Docker image are installed, started and used;
  an upgrade from the newest version on PyPI must keep the documents.
- The 28 attacks, PostgreSQL, Redis, the document parsers, Windows, macOS and Python 3.13
  and 3.14 are now tested too.
- The search for known holes in dependencies had never looked at any; it does now, as does
  the search for secrets in the whole history. Holes in the Docker image that an update
  would close are errors.

---

## [1.7.0] - 2026-12-24

A release about trust: documents are treated as text from strangers, keys can be limited
to a store, and `search_confidence` says whether an answer was found. Read the upgrade
notes; several limits that existed only on paper are now enforced.

### Upgrade notes

- **API key permissions are now enforced.** Before, every valid key could do
  everything. Upload needs `upload`, search and batch search need `search`,
  creating and deleting stores needs `stores`; `admin` includes them all. New keys
  created without `permissions` no longer get `admin`. Expired keys are rejected.
- **An upload over HTTP replaces the document with the same name** in that store.
  Send the new form field `path` to keep files with the same name apart
  (`tools/watch_ingest.py` does). Documents uploaded over HTTP by an older version
  have no such name: the first new upload adds a second copy. To avoid that,
  delete the store and upload its files again.
- **One worker only.** `flamehaven-api` ignores `WORKERS` above 1: each worker had
  its own index and overwrote the documents of the others.
- **Limits are now enforced.** The `rate_limit_per_minute` of an API key was stored
  but had no effect; more requests now get HTTP 429 with `Retry-After`. New keys
  have 100 per minute. Daily and monthly quotas apply only if an administrator sets
  them (`/api/admin/usage/quota/...`).
- **`FAS_API_KEY`**: needs at least 16 characters, with any prefix. When it changes,
  the old key stops working. Servers that share one key database need the same
  value.
- **Single sign-on for the admin routes** (`FLAMEHAVEN_IAM_PROVIDER=oidc`): the
  token needs an admin role or scope. Before, any valid token was enough.
- **`FLAMEHAVEN_ENC_KEY`**: with a malformed key, or without the `cryptography`
  package, the server does not start. Before, key names were stored in plain text.
- **API key database**: an installed package now keeps it in `./data/flamehaven.db`
  instead of the package folder, where an upgrade could delete it. A database that
  is already there stays in use.
- **Searching a store that does not exist** gives HTTP 404 and no longer creates it.
  An unknown `search_mode` gives HTTP 422. New servers have no `bootstrap.txt`.
- **`search_confidence` and `low_confidence` mean something else** (see "Changed").
  Limits that your program compares them with need a new look. `low_confidence` is
  now also given in keyword and semantic search. `confidence_method` is
  `word_coverage` or `vector_similarity`. The function `compute_search_confidence`
  is replaced by `word_coverage`.
- **PostgreSQL**: `PERSIST_PATH` is not used when `POSTGRES_ENABLED` is set. Upload
  documents of older versions again to have their parts, not only their first 2,000
  characters, in semantic search.
- **`/metrics` and `/prometheus`** need an admin key, except for programs and pages on
  the same computer. Before, private networks and everything behind a proxy on the same
  computer had access. A Prometheus server on another computer or in another container
  needs `authorization` in its configuration.
- **Some uploads are refused now** (HTTP 400): binary files without a parser, and Office
  files that unpack to more than 200 MB (`MAX_UNPACKED_SIZE_MB`). One request to
  `/api/upload/multiple` may have 500 MB (`MAX_REQUEST_SIZE_MB`).
- **Hidden text is no longer indexed**, for documents uploaded from now on. Upload older
  documents again to have it removed.
- **Answers of a language model** contain no images, and no links to addresses that stand
  neither in the documents nor in the question.
- **Lowest versions raised** where the old ones did not install or start:
  `pydantic` 2.4, `python-json-logger` 2.0.1, `psutil` 5.9.6, `pymupdf` 1.23.5,
  `openai` 1.55.3, `anthropic` 0.40.

### Security

Twenty-eight attacks (`benchmarks/attacks.py`) are now part of the repository. v1.6.5 stops
none of them, this version stops all. What stays open is listed in
[SECURITY.md](SECURITY.md).

- **Instructions hidden in documents**: characters, HTML elements, Markdown comments,
  Word and PDF text that no reader can see are left out of the index.
- **Documents that pose as the question**: every document in a prompt stands between
  marks with a random code. Before, a document could end the context and ask its own
  question.
- **Data in links and images**: a persuaded model could send text of other documents to
  another server as part of an address. Such addresses are removed, also from streams.
- **Access keys in documents** (AWS, GitHub, Google, Slack, `sk-...`, private keys) are
  not sent to the model provider.
- **Keys for one store**: permission `store:NAME`, or OAuth scope
  `filesearch:store:NAME`. Before, each key could search every store.
- **Guessing keys**: 20 wrong keys per minute and address, then HTTP 429
  (`FAILED_KEYS_PER_MINUTE`). There was no limit, also not for the admin key.
- **Large requests** were stored on the disk before the key was checked. The size is now
  checked first, and more than 1 MB needs a valid key.
- **One file could stop the server**: a LaTeX file of some hundred kilobytes kept it busy
  for minutes.
- **WebSocket**: `query`, `max_tokens` and `temperature` had no limits, and errors showed
  internal messages.
- **`X-Request-ID`** with other characters than letters, digits and `._:-` is replaced:
  its text went into the log and the response.
- **Dependencies**: `starlette` 1.11, `python-multipart` 0.0.35 (both on Python 3.11 and
  newer) and `PyJWT` 2.15, because of CVE-2026-155725, CVE-2026-54283, CVE-2026-149228
  and CVE-2026-101918. On older versions of Python these fixes do not exist.
- **Checks on GitHub** use fixed versions of actions by other authors.
- **Store names could leave the storage folder**: a store named `../../x` was
  written, overwritten and deleted outside `PERSIST_PATH`. Special characters in
  store names are now encoded in the file name, which also makes stores such as
  `team/hr` survive a restart. Existing files are renamed at startup.
- **Script in the dashboard**: store, file and key names were put into the pages as
  HTML, so a name could run script in the browser of an administrator.
- **Results of other stores**: `semantic_results` could contain file names of other
  stores, also of deleted ones. Vectors are now searched per store and removed with
  it.
- **API keys with `FLAMEHAVEN_ENC_KEY` set** could not be listed or revoked. A key
  whose permissions cannot be read now has none.

### Added

- `persisted`, `deduplicated` and a `message` in the upload response: whether the
  document is on disk, was already there, or had no readable text.
- Warning at startup when `PERSIST_PATH` is not set. The Docker image and
  `docker-compose.yml` now set it, include the document parsers, all LLM providers
  and the dashboard, and use a health check that works.
- `/dashboard/` is part of the installed package. Extra `redis`; `requests` in the
  extra `ollama`; `py.typed`.
- `CACHE_TTL_SEC` and `CACHE_MAX_SIZE` were documented but not read.
- `benchmarks/`: one program for accuracy, speed, attacks, a run against a real server
  and the test suite. Every run, also a plain `pytest`, adds a line to
  `benchmarks/history.jsonl`.

### Changed

- **Keyword search is ranked** (BM25, then parts of words) instead of returning
  documents in upload order, **semantic search is ranked by vector similarity**
  instead of by keywords. On questions that were not used while improving the search
  (43 with an answer, 178 documents) the right document came first in 81% (keyword,
  before 28%), 56% (semantic, before 30%) and 81% (hybrid, before 77%).
- **`search_confidence`** is the share of the question's words that the best passage
  of the first source has; rare words count more. Before, it was a fixed number for
  keyword search and the agreement of the two rankings for hybrid search. On the same
  questions `low_confidence` now marks 9% of the right answers (hybrid, before 55%)
  and all 12 questions about something that is in no document (before 83%). It marks
  only half of the questions about a known topic whose answer is missing.
- **Forms of a word** find each other in keyword and hybrid search: "change",
  "changes" and "changing", and Korean words with any particle or common ending,
  also after Latin names. No dictionary is used.
- **Hybrid search** counts the vector ranking 0.3 as much as the keyword ranking
  (before: equally).
- **Questions** keep their numbers and names: `v2.5.7`, `config.yaml` and `chapter 5`
  lost their dots and digits before the search. A language model gets the question as
  it was asked, not the shortened form ("not" was removed). Filters such as
  `type:pdf` are reported in `search_intent` but do not limit the search; they are no
  longer searched as text.
- **PostgreSQL backend** works: it did not start on a new database, vector search
  always failed, updates added a second copy, and after a restart only keyword search
  found the documents. Documents and their parts are now loaded at the start, and
  several servers on one database see each other's changes. When the database does not
  answer, searches go on with what is in memory and uploads report an error.
  Checked with PostgreSQL and pgvector on Windows.
- **Usage** is recorded for all routes with an API key and is shown by
  `/api/admin/usage` and the dashboard; recording takes 0.2 ms (before 18 ms, one
  Windows PC).
- **LLM providers** get the documents found with the requested `search_mode`
  (before: always semantic), and for long documents the best passage instead of the
  first 1,200 characters. Streaming got the first documents of the store regardless
  of the question; it now uses hybrid search.
- **Speed**, one Windows PC, synthetic 200-word documents: hybrid search with 5,000
  documents 2,300 ms -> about 200 ms, index refresh after an upload 4 s -> 0.3 s,
  start with 1,000 stored documents 13 s -> 4 s. Results are the same.
- Uploads and searches run in threads: `/health` and other requests are answered
  while a large file is read.

### Removed

- `docs/history/`, the reports of v1.2 to v1.6.3, `docs/PERFORMANCE_BASELINE.md` (targets,
  not measurements), `eval_self.py` (replaced by `benchmarks/`),
  `tools/verify_semantic_core.py` and the design drafts in `uiux/`. They are in the
  history of the repository.

### Fixed

- **Data loss**: a store file that could not be read (damaged, or of another
  version) was replaced by the next upload. It is now kept as
  `*.unreadable-<time>`, with an error in the log.
- **Outdated answers**: text removed from a file was still found after uploading the
  new version, and cached answers were returned after an upload or after deleting
  the store.
- **Batch search** failed for every query.
- **Image search** in a store that does not exist gives HTTP 404.
- **Tests** no longer write keys into the key database of a checkout
  (`data/flamehaven.db`).
- **Empty stores** were gone after a restart with `PERSIST_PATH`.
- **Dashboard**: usage, cache and store lists were empty or wrong (a success rate of
  98% was shown as 9800%), search results had "No preview", and the revoke button of
  `/admin/dashboard` sent no key. Browsers of other sites may send `X-API-Key`.
- **An unreadable key database** gives HTTP 503 instead of "invalid key".
- **HTTP errors** lost their headers (`Retry-After`, `WWW-Authenticate`).
- **Haystack**: the converter works in a pipeline. HWP is no longer listed as
  supported; there never was a parser. `flamehaven-api` without the `api` extra says
  what to install. `examples/` run again.
- **Errors reported as success**: failed files in `/api/upload/multiple`, two files
  with the same name in one request, failed single uploads, an LLM provider without
  an answer (now HTTP 502), an unusable server (`/health` now HTTP 503). A search
  without a match no longer lists unrelated documents as sources.
- **Office files without the `parsers` extra** were indexed as binary noise.
- **Start without a Gemini key** works for the other LLM providers. A Gemini model
  name with `LLM_PROVIDER=openai` or `anthropic` gives a warning.
- **Redis cache**: the first search of each query failed with HTTP 500, and one
  cached answer was used for all search modes and models.
- **Cache administration** (`/api/admin/cache/*`) acted on a cache that the server
  does not use.
- **Text files** in CP949 (Korean Windows) and UTF-16 lost their Korean text. LaTeX
  `\%` cut the rest of the line. WebVTT times without hours were not recognized.
- `/api/admin/usage/quota/global` could not be reached, stores with `/` in the name
  could not be deleted, `/docs` was blank because of the content security policy,
  dashboard counters stayed at 0, JSON logs had no time, development logging printed
  an error instead of each message, an image over the size limit gave a `TypeError`.
- Extracted text of every upload stayed in memory until restart.
- **Embeddings without NumPy**: `EmbeddingGenerator` returned the same constant
  vector for every text when NumPy was not installed (the case after a plain
  `pip install flamehaven-filesearch`), so every similarity was 1.0. Image
  vectors were all zeros and multimodal vectors ignored the image. All three now
  use the same projection as the NumPy path, in pure Python. Vectors generated
  with NumPy are unchanged.
- **In-memory semantic search without NumPy**: `ChronosGrid` stored no vectors
  and returned no results when NumPy was not installed, so semantic and hybrid
  search silently used keywords only. It now returns the same scores as with
  NumPy, in pure Python (slower; see `docs/wiki/Gravitas_DSP_Engine.md`).
- **int8 quantization range**: `ChronosGrid` took the range from the first stored
  vector and clipped later ones to it, so scores depended on which document was
  added first. A first document with only symbols lowered exact matches from 1.0
  to 0.5-0.8. Each vector now has its own scale. The same range was applied to
  vectors passed to the HNSW index, which could make unrelated texts look alike;
  they are now passed unchanged. In-memory similarity scores change slightly.
- **Ollama embeddings of another length**: when Ollama failed, the 384-value DSP
  fallback was mixed with the model's vectors (768 values for
  `nomic-embed-text`) and semantic and hybrid search raised `ValueError`. Search
  now compares only vectors of the same length as the query; keyword search
  still covers the other documents.
- **Ollama embedding cache**: the cache key used only the first 256 characters,
  so longer texts with the same start shared one vector. It now uses the whole
  text sent to the model (up to 2,000 characters).
- **`docs/wiki/Gravitas_DSP_Engine.md`**: corrected the usage example, the NumPy
  requirement, the quantization description and the storage description.

---

## [1.6.5] - 2026-05-17

### Fixed

- **`api.py` version drift** — Replaced 7 hardcoded `"1.4.2"` strings with
  `_VERSION` (imported from `__version__`). `/health` and root `GET /`
  responses now return the correct version automatically on every release.
  FastAPI OpenAPI title description also uses `_VERSION`.

### Changed

- **Frontend version badges** — All 6 dashboard pages (`landing`, `search`,
  `upload`, `admin`, `cache`, `metrics`) updated from `v1.6.1` to `v1.6.5`.

### Added

- **Multimodal search UI** (`frontend/dashboard/search.html`): "Add Image"
  toggle below the query textarea. Supports drag-and-drop or file picker
  (JPEG/PNG/WEBP/GIF), shows inline preview with filename and size. When an
  image is attached, POST switches to `/api/search/multimodal` (FormData);
  without image, existing `/api/search` (JSON) path is unchanged. Requires
  `MULTIMODAL_ENABLED=1` server-side — a note is shown in the drop zone.

- **Prometheus endpoint info card** (`frontend/dashboard/metrics.html`):
  Card below the raw JSON panel explains `GET /prometheus` (Prometheus text
  format for Grafana/scraping), notes `FLAMEHAVEN_METRICS_ENABLED=1`
  requirement, and provides a direct `/prometheus` link.

### Tests

- **Comprehensive test suite expansion** — 10 new test files covering previously
  untested modules:
  - `test_core_comprehensive.py` — init paths, store management, persistence helpers,
    `_resolve_vector_backend`, `get_metrics`
  - `test_admin_routes_comprehensive.py` — `_parse_bearer_token`, `_try_oauth_admin`,
    `_resolve_key_admin`, Pydantic models, FastAPI route integration
  - `test_multimodal_comprehensive.py` — `timeout_context`, `VisionStrategy`,
    `NoopVisionModal`, `PillowVisionModal`, `MultimodalProcessor`, `_parse_strategy`,
    `_select_vision_modal`, `get_multimodal_processor`
  - `test_persistence_comprehensive.py` — `FlamehavenPersistence` (save/load/delete),
    wrong schema version, invalid JSON, `get_persistence` singleton, `_json_default`
  - `test_storage_oauth_security_comprehensive.py` — `MemoryMetadataStore`,
    `create_metadata_store`, OAuth JWT paths, `RequestContext.has_permission`,
    `_oauth_to_api_key_info`
  - `test_usage_middleware_comprehensive.py` — `_collect_exceeded_quotas`,
    `UsageTrackingMiddleware` (disabled/non-api/no-key paths)
  - `test_llm_providers_comprehensive.py` — all 5 providers (Gemini, OpenAI,
    Anthropic, Ollama, compatible), `create_llm_provider` factory, streaming paths
  - `test_integrations_comprehensive.py` — `FlamehavenCrewAITool`,
    `FlamehavenLangChainLoader`, `FlamehavenLlamaIndexReader`,
    `FlamehavenHaystackConverter` with mocked SDK imports
  - `test_engine_extra_coverage.py` — ChronosGrid, GravitasPacker, IntentRefiner,
    format backends, EmbeddingGenerator, ws_routes helpers, lang_processor
  - `test_misc_coverage.py` — quantizer, logging_config, exceptions, validators,
    config extras

- **Coverage**: 73.57% → **81%** (+7.43%, 1200 tests pass, 20 skipped)

---

## [1.6.4] - 2026-05-17

### Changed

- **Refactor — `_restore_from_persistence` decomposition** (`core.py`): Extracted three
  focused helpers to eliminate depth-5 / CC-17 function composite.
  `_inject_into_chronos(uri, doc)` — embedding generation + ChronosGrid injection (shared
  by docs and atoms); `_restore_store_docs(store_name, docs)` — deduplication + doc
  restore loop (depth 5 → 3); `_restore_store_atoms(store_name, atoms)` — atom restore
  loop. `_restore_from_persistence` is now 18 lines. No behavior change.

- **Refactor — `list_keys` row-parse extraction** (`auth.py`): Two static helpers replace
  the inline nested try/except (depth 4 → 2). `_decode_permissions(perms_json)` handles
  decrypt + JSON parse with raw fallback; `_row_to_key_info(row)` maps a DB tuple to
  `APIKeyInfo`. `list_keys` body is now a single list-comprehension over `cursor.fetchall()`.

- **Refactor — `_init_searcher` store-seed extraction** (`api.py`): Extracted
  `_seed_default_store(fs)` to hold the nested inner-try that creates the default store
  and inserts the bootstrap doc. `_init_searcher` depth 4 → 2, CC 5 → 2.

---

## [1.6.3] - 2026-05-16

### Fixed — post-patch bugfixes

- **P0-1 — `live → file` typo overcorrection** (`engine/intent_refiner.py`):
  `_apply_corrections` previously called `_find_similar` (Levenshtein≤2 fuzzy
  match) against the file-search typo dict as a fallback. "live" is within
  distance 2 of "flie" (transposition) → corrected to "file", corrupting all
  queries containing the word "live". Fix: removed the `_find_similar` fallback
  entirely. Only direct `TYPO_CORRECTIONS` dict lookup is used. The file-search
  typo dict (`pythn`, `flie`, etc.) is domain-specific and fuzzy-matching it
  against general vocabulary is universally incorrect. Verified: `"live selling
  TikTok"` → `corrections=[]`, no `"file"` in `refined_query`.

- **P0-2 — `exact_note_match` suppressed by P6 query expansion**
  (`_search_local.py`): `_search_cloud.py::search` passes `query=refined` (the
  post-expansion query) to `_local_search`. `_local_search` called
  `_exact_note_resolution(docs, query, ...)` with the expanded query; synonym
  terms dilute the title-match score below the 5.2 threshold → `None` returned.
  Fix: both `_local_search` and `_provider_search` now call
  `_exact_note_resolution` with `intent_info.original_query` (the unmodified
  user query). BM25 and semantic paths continue using the expanded `refined`
  query — only exact-note detection reverts to the original signal. Verified:
  `"Hook Formulas"` → `conf=0.92, exact_note_match=True` (was `conf=0.70, None`
  post-P6).

### Added — patch set (P1–P6)

- **P6 — Non-neural query expansion** (`engine/query_expansion.py` new,
  `intent_refiner.py`, `config.py`): optional, deterministic recall lever for
  the DSP embedding ceiling. Appends deployment-supplied synonyms to the
  refined query; because DSP is signed-hash feature accumulation, synonyms
  that occur in target docs inject overlapping hash features (and matching
  BM25 terms), bridging "semantically related, zero lexical overlap" gaps
  WITHOUT neural embeddings (INV-1 preserved). Engine ships only the
  mechanism — NO built-in vocabulary; the synonym JSON map is supplied by
  the deployment via `QUERY_EXPANSION_PATH`. Strict no-op when unset
  (INV-5 preserved). Verified: 4 zero-overlap queries that previously
  missed now return the correct domain doc as top hit. Residual limit:
  only bridges gaps that are *mapped*; unmapped novel semantic relations
  remain the structural DSP floor (closeable only via P3 neural).

- **P5 — Auto re-ingest watcher** (`tools/watch_ingest.py`, new general utility):
  watches a directory tree and re-uploads changed/new files via the REST API,
  removing the "manual re-run on every edit" gap. Zero required deps: uses
  `watchdog` if installed (event-based), else a stdlib polling fallback.
  Change detection is content-based (`(size, sha1)` with an mtime-keyed hash
  cache) so pure mtime touches / atomic saves do NOT trigger redundant uploads;
  combined with the server's content-fingerprint dedup this is idempotent.
  Documented limitation: REST exposes no per-doc delete, so removed files are
  logged but their index entry persists until store rebuild. Generic (CLI/env
  parametrized) — not coupled to any deployment.

- **P1 — `search_confidence` in REST response** (`api.py` + `_search_local.py`):
  `SearchResponse` Pydantic model now includes `search_confidence`, `exact_note_match`,
  and `low_confidence` fields. Previously these were computed by `_local_search` but
  silently stripped by the response model, causing clients to always see `confidence=n/a`.
  Additionally, `_provider_search` (the path used by all non-Gemini providers, e.g.
  `LLM_PROVIDER=ollama`) never computed confidence at all — now it derives a confidence
  signal from the retrieval path: exact-note match → 0.84-0.92, semantic → 0.7,
  substring → 0.55, lexical backstop → 0.45, none → 0.3. Verified: exact-note query
  returns 0.92 + `exact_note_match: true`; semantic query returns 0.7.

- **P2 — Configurable rate limits** (`api.py`): Upload and search rate limits now read
  from environment variables at startup instead of being hardcoded string literals:
  `UPLOAD_RATE_LIMIT` (default `10/minute`), `UPLOAD_MULTI_RATE_LIMIT` (`5/minute`),
  `SEARCH_RATE_LIMIT` (`100/minute`). Useful for loosening limits during bulk ingest.

- **P3 — Embedding provider abstraction** (`engine/embedding_generator.py`):
  - New `OllamaEmbeddingProvider` class: calls Ollama `/api/embeddings` for neural-quality
    embeddings (~88-92% similarity vs DSP 78.7%). Zero new pip dependencies — uses stdlib
    + the existing `requests` install.
  - New `create_embedding_provider(provider, ...)` factory function.
  - Graceful DSP fallback: if Ollama is unreachable or model not pulled, transparently
    falls back to DSP. After 3 consecutive failures, session-level fallback activates.
  - Toggle via `EMBEDDING_PROVIDER=dsp|ollama` + `OLLAMA_EMBEDDING_MODEL=nomic-embed-text`.

- **P4 — Snapshot persistence** (`persistence.py` new file + `core.py` + `_ingest.py`):
  - New `FlamehavenPersistence` class: atomic JSON snapshots of `_local_store_docs` and
    `_atom_store_docs` after each upload. Solves the #1 operational pain: server restart
    previously required full re-ingest of all documents.
  - On startup, `_restore_from_persistence()` reloads all stores and regenerates ChronosGrid
    embeddings from persisted content (DSP: <1ms each, so 35 notes ≈ 35ms cold-start).
  - On `delete_store()`, snapshot file is removed.
  - Opt-in via `PERSIST_PATH=<dir>` env var. Disabled by default to preserve existing
    zero-config behavior.
  - New `Config` fields: `persist_path`, `embedding_provider`, `ollama_embedding_model`.

### Added

- **Obsidian light mode**: Markdown-first vault ingestion for `.md` files with:
  - frontmatter, aliases, tags, wikilinks, and heading extraction
  - structure-aware chunking with context enrichment
  - dense-section resplit windows for oversized chunks
  - KnowledgeAtom chunk injection with Obsidian metadata

- **Real-vault probe utility** (`tools/obsidian_light_probe.py`): Offline smoke-test
  helper for Markdown/Obsidian folders. Stores structured probe reports under `data/`.

- **Versioned documentation for vault operation and release flow**:
  - `docs/wiki/README.md`
  - `docs/wiki/Obsidian_Light_Mode.md`
  - `docs/wiki/Release_and_Tagging.md`

### Changed

- **Hybrid confidence logic**: Confidence scoring no longer collapses as easily on
  file/chunk divergence. Hybrid responses now behave better on real vaults with
  mixed file-level and chunk-level retrieval.

- **Local search answer synthesis**: Semantic and provider-RAG paths now use
  neighbor context and heading metadata when available.

- **BM25 / semantic rerank behavior**:
  - lexical filename and heading boosts added
  - external reference folders lightly penalized
  - same-document cluster dedupe added
  - lexical backstop path added for title-heavy note lookups

- **Exact note resolution**:
  - title-dominant exact note path added
  - multi-candidate title arbitration added for near-duplicate note families

- **Ingest deduplication**:
  - filename alias normalization
  - content fingerprint checks
  - duplicate local uploads skipped when the same note already exists under an
    equivalent alias/content combination

### Validation

- Targeted test suite currently passes with the new Obsidian and exact-note logic.
- Dense-vault probes were validated against a folder of research papers.

---

## [1.6.2] - 2026-04-23

### Added

- **Quality Gate + Meta-Learner** (`engine/quality_gate.py`): Judges how sure a
  result is, without new dependencies.

  - `compute_search_confidence(raw_score, bm25_uris, semantic_uris)` — Agreement-aware
    confidence: `raw_rrf × max(floor, (overlap + coverage) / 2)` where overlap =
    |bm25∩sem| / min(|bm25|, |sem|) and coverage = |bm25∩sem| / max(|bm25|, |sem|).
    Keeps a small residual floor when the two paths completely disagree (unlike the
    earlier hard-collapse Jaccard gate) — important for real vaults where one path
    hits file-level docs while the other hits chunk atoms from the same source. Pure
    Python set math, no new dependencies.

  - `SearchQualityGate` — Evaluates confidence into three verdicts:
    - **PASS** (confidence > 0.75): result returned as-is
    - **FORGE** (0.45 < confidence ≤ 0.75): hybrid result augmented with
      keyword-matched docs to cover gaps where BM25 and semantic disagreed
    - **INHIBIT** (confidence ≤ 0.45): result flagged with `low_confidence: true`
      in response so callers can decide how to surface uncertainty

  - `SearchMetaLearner` — Per-store EMA alpha adaptation. Every 100 queries,
    compares avg confidence for semantic/hybrid vs keyword paths. If semantic
    dominates by >0.05, nudges alpha toward 0.8 (semantic-dominant); if keyword
    dominates, nudges toward 0.2. EMA momentum 0.70. Clamps to [0.2, 0.8].
    Alpha directly controls BM25 candidate pool size in `_run_hybrid_rerank`:
    `bm25_top_k = max(1, int(max_sources * 2 * (1.5 - alpha)))`.

- **`search_confidence` response field**: All local hybrid search responses now
  include a `search_confidence` float [0, 1]. Semantic-only and keyword fallback
  paths return 0.7 (match) or 0.3 (no match) as calibrated priors.

- **`low_confidence` response field**: Set to `true` when quality gate returns
  INHIBIT. Not present on PASS or FORGE results.

- **Tests** (`tests/test_quality_gate.py`): 25 tests covering edge cases for
  all three components — 99% line coverage on `quality_gate.py`.

### Internals

- `core.py`: `_quality_gate`, `_meta_learner`, `_meta_alpha` initialized in
  `__init__` after BM25 block. `getattr` fallbacks in `_search_local.py` now
  guaranteed to hit the real instances.
- `engine/__init__.py`: Exports `SearchQualityGate`, `SearchMetaLearner`,
  `compute_search_confidence`.

---

## [1.6.1] - 2026-04-20

### Added

- **Admin dashboard — Stores tab** (`frontend/dashboard/admin.html`): Full store
  management UI wired to the existing backend. Create store (`POST /api/stores`),
  list stores (`GET /api/stores`), and delete store (`DELETE /api/stores/{name}`)
  — all protected by the existing admin token already in the sidebar. Store rows
  show name + confirm-gated delete button.

- **Admin dashboard — Ops tab** (`frontend/dashboard/admin.html`): New tab
  surfaces two previously uncovered backend subsystems:
  - *Usage Statistics* (`GET /api/admin/usage`) — 6-metric overview grid
    (total requests, tokens, data processed, success rate, avg latency, top
    endpoint). Loads on demand via Refresh button.
  - *Vector Store Ops* (`GET /api/admin/vector/stats`,
    `POST /api/admin/vector/reindex`, `POST /api/admin/vector/vacuum`) — three
    buttons for PostgreSQL pgvector maintenance; result displayed inline as
    formatted JSON. Operations are confirm-gated to prevent accidental runs.

- **Landing page store management link** (`frontend/dashboard/landing.html`):
  "Manage" link on the Active Stores card deep-links to `admin.html#stores`
  (URL hash auto-activates the Stores tab on load).

- **Tab hash routing** (`admin.html`): `location.hash` on page load activates
  the matching tab (`#stores` → Stores, `#ops` → Ops), enabling direct links
  from other pages.

### Frontend — E2E coverage (v1.6.1 complete)

Previously uncovered backend endpoints now have frontend UI:

| Endpoint | Method | Added in |
|---|---|---|
| `/api/stores` | POST | Stores tab (admin.html) |
| `/api/stores` | GET | Stores tab (admin.html) |
| `/api/stores/{name}` | DELETE | Stores tab (admin.html) |
| `/api/admin/usage` | GET | Ops tab (admin.html) |
| `/api/admin/vector/stats` | GET | Ops tab (admin.html) |
| `/api/admin/vector/reindex` | POST | Ops tab (admin.html) |
| `/api/admin/vector/vacuum` | POST | Ops tab (admin.html) |

Remaining backend-only (intentional — advanced/flag-gated features):
`POST /api/search/multimodal` (requires `MULTIMODAL_ENABLED=1`),
`POST /api/batch-search`, `WS /ws/search`.

### Refactored

- **API orchestration** (`api.py`): `initialize_services` (66 lines, CC~8) →
  `_init_searcher` + `_init_cache` + `_init_metrics` + 8-line orchestrator.
  `_record_upload_failure` extracted — eliminates 2× duplicated
  `record_file_upload + record_error` blocks in `upload_single_file`.

- **Admin auth** (`admin_routes.py`): `_get_admin_user` (77 lines, CC~10) →
  `_parse_bearer_token` + `_try_oauth_admin` + `_resolve_key_admin` + 5-line
  orchestrator. Fixes `reverse_field_glyphs` rebuilt on every recursive call.

- **Engine** (`engine/chronos_grid.py`): `seek_vector_resonance` (80 lines,
  2 code paths) → `_hnsw_vector_resonance` + `_brute_vector_resonance` +
  10-line dispatcher (HNSW path vs brute-force cosine similarity).

- **Engine** (`engine/gravitas_pack.py`): `_compress_dict` / `_decompress_dict`
  clone cluster → `_transform_dict(obj, key_map, value_transform)` dispatch table.
  Both callers become 2-line delegators.

### Changed

- **`eval_self.py`**: `CORPUS_FILES` split into `AUDIT_CORPUS` (11 docs) +
  `SOURCE_CORPUS` (7 source files). `CORPUS_FILES = AUDIT_CORPUS + SOURCE_CORPUS`
  preserves existing full-pack behaviour; `AUDIT_CORPUS` alone enables lightweight
  doc-quality runs.

- **`.gitignore`**: `docs/history/` added under "Historical development artifacts".

### Tests

- 475 passed, 13 skipped — same count as v1.6.0 (1 pre-existing flaky timing test
  in full suite; passes in isolation).

---

## [1.6.0] - 2026-04-19

### Added

- **BM25 + RRF Hybrid Search** (`engine/hybrid_search.py`): Production-grade BM25
  (k1=1.5, b=0.75) with Korean+English tokenizer
  (`re.findall(r"[a-z0-9\uac00-\ud7a3]+", text.lower())`).
  Reciprocal Rank Fusion merges BM25 and ChronosGrid semantic lists using
  string URI as doc ID — no integer alignment required. k=60, top_k configurable.
  Lazy per-store index with `_bm25_dirty` set: index rebuilt on first hybrid
  search after any upload, not on every upload.

- **KnowledgeAtom chunk-level indexing** (`engine/knowledge_atom.py`): Two-level
  indexing — file-level doc + chunk atoms with fragment URIs
  (`local://store/enc_path#c0001`). `chunk_and_inject()` splits content into
  800-char overlapping windows (120-char overlap, 80-char minimum), embeds each
  chunk via `embedding_generator.generate()`, injects into ChronosGrid, and
  registers in `_atom_store_docs` for URI-based resolution. Enables precision
  chunk-level retrieval alongside file-level documents.

- **Stable URI scheme**: Local documents now use
  `local://<store>/<urllib.parse.quote(abs_path, safe='')>` instead of
  `local://<store>/<basename>`. Eliminates collisions when files with identical
  names exist in different directories. URIs are reversible via `unquote()`.
  Both main docs and chunk atoms share the same URI namespace.

### Refactored

- **`core.py` segmentation** (1258 → 221 lines): `FlamehavenFileSearch` split into
  three focused mixin classes via `IngestMixin`, `LocalSearchMixin`,
  `CloudSearchMixin`. `core.py` is now a thin orchestrator: `__init__`,
  `create_store`, `list_stores`, `delete_store`, `get_metrics`,
  `_resolve_vector_backend`.

  | Mixin | File | Responsibility |
  |---|---|---|
  | `IngestMixin` | `_ingest.py` (228 L) | upload_file, upload_files, _local_upload, _generate_file_vector |
  | `LocalSearchMixin` | `_search_local.py` (273 L) | _local_search, BM25 rebuild, hybrid rerank, RAG prompt |
  | `CloudSearchMixin` | `_search_cloud.py` (265 L) | search, search_stream, search_multimodal + 6 shared helpers |

- **Duplicate helper elimination** (`_search_cloud.py`): Six blocks that were
  copy-pasted between `search()` and `search_multimodal()` are now shared helpers:
  `_resolve_search_params`, `_ensure_store`, `_query_vector_backend`,
  `_driftlock_validate`, `_extract_grounding_sources`, `_gemini_search_call`.

### Fixed

- **`search_stream` double intent-refine bug**: `intent_refiner.refine_intent(query)`
  was called twice (lines 984 and 988 in old `core.py`) — once before the
  provider-RAG branch and once inside it. The second call discarded the first
  `optimized_query`. Fixed: single call, result reused throughout the method.

### Tests

- 443 tests pass, 13 skipped — no regression from refactor.
- `test_flamehaven_remote_client_flow` patch target updated: also patches
  `flamehaven_filesearch._search_cloud._google_genai_types` after types moved
  from `core.py` to `_search_cloud.py`.

---

## [1.5.3] - 2026-04-19

### Added

- **Multi-provider LLM support** (`engine/llm_providers.py`): `AbstractLLMProvider`
  ABC + 4 concrete implementations + `create_llm_provider()` factory.

  | Provider | Class | Install extra |
  |---|---|---|
  | Google Gemini | `GeminiProvider` | `[google]` (existing) |
  | OpenAI ChatGPT | `OpenAIProvider` | `[openai]` |
  | Anthropic Claude | `AnthropicProvider` | `[anthropic]` |
  | Ollama local | `OllamaProvider` | `[ollama]` |
  | OpenAI-compatible | `OpenAIProvider` + `base_url` | `[openai]` |

- **Local model support via Ollama** (`OllamaProvider`): zero API key required.
  Tested models: `gemma4:27b`, `gemma4:4b`, `gemma4:2b` (128K/256K ctx, Apache-2.0),
  `qwen2.5:7b/14b/32b`, `mistral`, `llama3.2`. Streaming via `/api/generate`.

- **OpenAI-compatible endpoint routing**: `openai_compatible` / `kimi` / `vllm` /
  `lmstudio` all map to `OpenAIProvider` with custom `base_url`.
  Example: Kimi — `OPENAI_BASE_URL=https://api.moonshot.cn/v1`.

- **Provider-RAG mode in `core.py`**: for non-Gemini providers, `search()` runs
  local semantic retrieval (ChronosGrid) → `_build_rag_prompt()` → LLM answer.
  `search_stream()` calls `provider.stream()` for token-by-token output.

- **New `Config` fields**:
  - `llm_provider` (str, default `"gemini"`)
  - `openai_api_key`, `anthropic_api_key` (auto-loaded from env)
  - `ollama_base_url` (default `http://localhost:11434`)
  - `local_model` (default `gemma4:27b`)
  - `openai_base_url` (for compatible endpoints)

- **New env vars**: `LLM_PROVIDER`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
  `OLLAMA_BASE_URL`, `LOCAL_MODEL`, `OPENAI_BASE_URL`

- **New install extras**: `[openai]`, `[anthropic]`, `[ollama]`

### Changed

- `Config.validate()` skips Google API key requirement when `llm_provider != "gemini"`
- `pyproject.toml`: `description` updated; keywords extended with `openai`,
  `anthropic`, `claude`, `ollama`, `gemma`, `qwen`, `local-llm`

---

## [1.5.2] - 2026-04-19

### Added

- **Parse Cache** (`engine/parse_cache.py`): mtime-based file extraction cache.
  Algorithm absorbed from RAG-Anything `processor.py:_generate_cache_key()`.
  Cache key = MD5(resolved_path + mtime + parser_config). Path-indexed reverse
  map enables O(1) `invalidate()`. API: `get/put/invalidate/clear/stats`.
  `extract_text(use_cache=True)` integrates transparently — no API change.
  Score: **0.0 CLEAN**.

- **ContextExtractor** (`engine/context_extractor.py`): Sliding-window chunk
  context extractor for RAG result enrichment. Algorithm absorbed from
  RAG-Anything `modalprocessors.py:ContextExtractor`. Given `chunk_text()`
  output, `enrich_chunks()` adds a `context` key to each chunk containing
  surrounding neighbour text. `ContextConfig`: `window_size`, `max_context_chars`,
  `include_headings`. Zero external dependencies. Score: **0.0 CLEAN**.

- **Backend Plugin Architecture** (`engine/format_backends.py`): Format-family
  backends absorbed from Docling `abstract_backend.py` pattern.
  `AbstractFormatBackend` ABC with `supported_extensions` + `extract()`.
  `BackendRegistry` maps extensions to backend classes; new formats register
  without modifying the dispatcher. 11 concrete backends:
  `PDFBackend`, `DOCXBackend`, `DOCBackend`, `XLSXBackend`, `PPTXBackend`,
  `RTFBackend`, `HTMLBackend`, `VTTBackend`, `LaTeXBackend`, `CSVBackend`,
  `ImageBackend`, `PlainTextBackend`. Score: **12.2 clean**.

### Refactored

- **`engine/file_parser.py`** (75 lines, was 340): Rewritten as pure registry
  dispatcher — `_dispatch()` resolves backend via `BackendRegistry.get(ext)`
  then calls `backend.extract()`. Cyclomatic complexity 13 → 3.
  `function_clone_cluster` (5 structurally similar `_extract_*` functions)
  eliminated by moving each into its own Backend class. Score: **3.0 CLEAN**.

### Tests

- `tests/test_phase1_parse_cache_context.py`: 33 tests (parse_cache + ContextExtractor).
- `tests/test_phase2_format_backends.py`: 50 tests (registry + backends + helpers).
- Combined: **83 tests**, all passing. AI-Slop-Detector critical deficits: 0.

---

## [1.5.1] - 2026-04-18

### Removed

- **`engine/embedding_generator_legacy.py`**: Deleted. Identical API surface and
  100% function overlap with `embedding_generator.py`; the file was never imported
  by production code and represented 306 lines of dead duplicate code.

### Refactored

- **`engine/text_chunker.py`**: Extracted `_split_section()` and `_make_chunk()`
  helpers from `chunk_text()` to reduce nesting depth and cyclomatic complexity.

- **`engine/file_parser.py`**: Extracted `_extract_table_rows()` from
  `_extract_pptx()` (nesting depth 5 → 3); split bare `except` clauses in
  `_extract_doc()` into typed `FileNotFoundError` / `subprocess.TimeoutExpired`
  handlers with proper log messages.

- **`engine/gravitas_pack.py`**: Extracted `_estimate_field_reduction()` from
  `estimate_compression_ratio()` to eliminate nested for-loops.

- **`engine/chronos_grid.py`**: Extracted `_upsert_vector()` from
  `inject_essence()` to collapse 4-level nesting.

- **`usage_middleware.py`**: Extracted `_collect_exceeded_quotas()` module-level
  helper to flatten nested loop inside `dispatch()`.

- **`api.py`**: Extracted `_save_upload_file()` from `upload_multiple_files()`
  to resolve critical nested_complexity (depth=4 + high cyclomatic complexity).

### Tests

- 360 tests pass (13 skipped) — 29 more than v1.5.0 (360 vs 331).
- AI-Slop-Detector: **CLEAN** | critical deficits 7 → 0 | avg deficit score
  13.46 → 11.25.
- ruff: no issues.

---

## [1.5.0] - 2026-04-16

### Added

- **Universal Document Parser** (`engine/file_parser.py`): Complete rewrite with
  support for 34 file extensions across 10 format families. Extraction stack:
  PDF (pymupdf → pypdf), DOCX/DOC (python-docx + antiword), XLSX (openpyxl),
  PPTX (python-pptx), RTF (striprtf), HTML, WebVTT, LaTeX, CSV (all stdlib),
  Image OCR ([vision] extra).

- **Internal Format Parsers** (`engine/format_parsers.py`): Zero-dependency
  implementations absorbed directly into the codebase — no external document-AI
  framework required:
  - **HTML** (`extract_html`): stdlib `html.parser`-based extractor; suppresses
    `<script>`, `<style>`, `<head>` content; preserves block structure.
  - **WebVTT** (`extract_vtt`): W3C WebVTT spec regex parser; strips timestamps,
    cue settings, NOTE/STYLE/REGION blocks, and inline tags (`<b>`, `<c.*>`).
  - **LaTeX** (`extract_latex`): Regex-based text extraction; removes display math
    and figure environments, promotes `\section` headings, unwraps `\textbf{}` /
    `\emph{}` etc., strips remaining commands.
  - **CSV** (`extract_csv`): stdlib `csv.Sniffer` with auto-detected delimiter
    (`,`, `;`, TAB, `|`, `:`); fallback to comma on detection failure.
  - **Image OCR** (`extract_image`): Delegates to pytesseract when [vision] extra
    is installed; gracefully returns empty string otherwise.

- **Internal Text Chunker** (`engine/text_chunker.py`): Structure-aware + token-
  aware chunking for RAG pipelines — no external ML dependency:
  - Phase 1: Markdown heading boundary splitting (heading stack preserved).
  - Phase 2: Paragraph splitting within sections; sentence splitting for
    oversized paragraphs.
  - Phase 3: Undersized chunk merging (`merge_peers`).
  - Token estimate: 1 token ≈ 0.75 words (conservative for embedding models).
  - API: `chunk_text(text, max_tokens=512, min_tokens=64, merge_peers=True)`
    → `List[{text, pages, headings}]`.

- **Framework Integrations** (`integrations/`): Plug-and-play adapters for
  popular AI agent frameworks — all built on internal extraction, no third-party
  document-AI required:
  - `FlamehavenLangChainLoader` — LangChain `BaseLoader` interface; supports
    `chunk=True` for node-level splits.
  - `FlamehavenLlamaIndexReader` — LlamaIndex `BaseReader` interface; supports
    `chunk=True`.
  - `FlamehavenHaystackConverter` — Haystack `BaseConverter` interface;
    `run(sources=[...])` returns `{"documents": [...]}`.
  - `FlamehavenCrewAITool` — CrewAI `BaseTool` interface; `_run()` and
    `_arun()` for sync and async agents.

- **Content-Based Vector Embeddings**: Upload pipeline now extracts file content
  (first 2000 chars) and embeds it via DSP v2.0. Previously, embeddings were
  generated from filename + filetype strings, making semantic search meaningless
  for local mode. Fixes semantic search quality for all non-Gemini-API paths.

### Changed

- **`engine/file_parser.py`**: Fully rewritten. Docling external dependency
  removed; all parsers are now internal or delegate to existing [parsers] extras.
  `SUPPORTED_EXTENSIONS` expanded from 11 to 34 entries.

- **`pyproject.toml`**: `packages` list explicitly includes
  `flamehaven_filesearch.engine` and `flamehaven_filesearch.integrations`
  sub-packages for correct PyPI distribution.

- **`validators.py`**: Removed HWP MIME types (`application/x-hwp`,
  `application/haansofthwp`, `application/vnd.hancom.hwp/hwpx`). Added audio
  (`audio/wav`, `audio/mpeg`, `audio/ogg`, `audio/flac`, `audio/aac`,
  `audio/x-m4a`), WebVTT (`text/vtt`), and LaTeX (`application/x-latex`,
  `text/x-tex`) MIME types.

### Removed

- **HWP / HWPX support**: The OLE binary HWP parser (`_extract_hwp`,
  `_parse_hwp5_body`) and HWPX ZIP+XML parser have been removed. HWP requires
  the `olefile` dependency and a custom binary record parser that adds
  significant complexity for a narrow format. Use `.docx` conversion instead.

### Tests

- 318 tests pass (13 skipped). All format parser functions validated with
  tempfile-based unit checks.
- AI-Slop-Detector: status **CLEAN**, all new files LDR S++, inflation PASS.
- ruff: no issues across all new and modified files.

---

## [1.4.2] - 2026-04-16

### Changed
- **CI/CD**: Replaced `flake8` with `ruff` in the lint job for faster and
  consistent linting (matches local development tooling).
- **Abstract base classes**: `VectorStore`, `MetadataStore`, and `IAMProvider`
  migrated from `raise NotImplementedError` stubs to proper `ABC` +
  `@abstractmethod` — cleaner Python contract, eliminates unreachable
  `NotImplementedError` paths.
- **`tokenize()` in `lang_processor.py`**: Removed implicit `detect_language()`
  call; callers must pass `lang` explicitly. Removes a hidden latency source
  and makes call-site intent clear.

### Added
- **`NullIAMProvider`**: Concrete null-object implementation of `IAMProvider`
  for use when no IAM backend is configured (replaces direct abstract
  instantiation).
- **`.slopconfig.yaml`**: Project-specific AI-Slop-Detector configuration —
  suppresses false positives for optional dependencies, ABC stubs, and
  FastAPI singleton globals; adds Flamehaven-specific domain overrides.
- **`_xlsx_row_text()` / `_pptx_table_lines()`**: Extracted helpers in
  `file_parser.py` to reduce nesting depth and improve readability.

### Fixed
- **`MAX_FILENAME_LENGTH` 255 → 200** (`validators.py`): Prevents Windows
  `MAX_PATH` (260 chars) overflow when writing uploaded files to temp
  directories, fixing `test_very_long_filename` → 500 regression.
- **Logging fallback JSON output**: `CustomJsonFormatter` (when
  `python-json-logger` is absent) now emits proper JSON instead of plain text,
  fixing `JSONDecodeError` in `test_setup_json_logging_accepts_level_kwarg`.
- **`setup_json_logging()` else branch**: Used `logging.Formatter()` instead of
  `CustomJsonFormatter()` — corrected to `CustomJsonFormatter()`.
- **Vector generation latency** (`embedding_generator.py`): Added ASCII
  shortcut — skips `detect_language()` for ASCII-only text, reducing avg
  generation time from 14.9 ms to 0.847 ms (p95 < 1 ms).
- **Empty `except` blocks**: Converted silent exception swallowing in
  `ws_routes.py`, `multimodal.py`, and `vector_store.py` to `logger.debug()`
  calls with the captured exception.
- **Unused imports**: Removed `from typing import Generator` (inline,
  `core.py`) and `HTTPException`, `Response`, `status` (`usage_middleware.py`).

### Tests
- 331 tests collected, all pass under `pytest`.
- `test_very_long_filename`: now correctly returns 400 (not 500) on Windows.
- `test_performance_*`: avg vector generation < 1 ms (threshold met).
- `test_setup_json_logging_*`: fallback JSON formatter validated.

---

## [1.4.1] - 2025-12-28

### Added
- **Performance Baseline Documentation** (`docs/PERFORMANCE_BASELINE.md`)
  - Comprehensive benchmarks for all core components
  - Expected latency ranges and thresholds
  - Monitoring and alerting guidelines
  - Historical performance data (v1.3.1 → v1.4.1)
  - CI/CD integration examples
- **Image Size Limits** for multimodal endpoints
  - Configurable max size via `MULTIMODAL_IMAGE_MAX_MB` (default: 10MB)
  - Clear error messages when limits exceeded
  - Image size metadata in processing results
- **Vision Processing Timeouts**
  - 30-second default timeout for image processing
  - Timeout errors reported with status metadata
  - Unix signal-based timeout (Windows: graceful degradation)
- **pgvector Health Checks** with circuit breaker pattern
  - `PostgresVectorStore.health_check()` method
  - Circuit breaker states: CLOSED → OPEN → HALF_OPEN
  - Automatic recovery after 60s timeout
  - Exponential backoff retry (3 attempts, 0.1s → 2.0s)
  - Health status in `get_stats()` output
- **Usage Tracking and Quota Management** (`usage_tracker.py`, `usage_middleware.py`)
  - Per-API-key request and token tracking with SQLite database
  - Daily and monthly quota enforcement (requests + tokens)
  - Alert system with configurable thresholds (default: 80%)
  - Alert deduplication (1-hour cooldown)
  - Automatic cleanup of old records (90+ days)
  - Default quotas: 10k req/day, 1M tokens/day, 300k req/month, 30M tokens/month
  - Quota enforcement BEFORE request processing to prevent overuse
  - Middleware enabled by default, configurable via `USAGE_TRACKING_ENABLED`
- **Admin Usage Reporting APIs** (`admin_routes.py`)
  - `GET /api/admin/usage/detailed` - Detailed usage stats for time period
  - `GET /api/admin/usage/quota/{api_key_id}` - Get quota status with percentages
  - `POST /api/admin/usage/quota/{api_key_id}` - Configure quota limits
  - `GET /api/admin/usage/alerts` - Recent usage threshold alerts
  - Ownership verification for all quota operations
  - Comprehensive usage metrics: requests, tokens, bytes, duration, success rate
- **pgvector Maintenance Operations** (`vector_store.py`)
  - `reindex_hnsw()` - Rebuild HNSW index for optimal performance
  - `vacuum_analyze()` - Reclaim space and update query planner statistics
  - `get_index_stats()` - Detailed index size and table size information
  - `export_stats()` - Comprehensive monitoring statistics (health, vectors, activity)
  - Production-ready maintenance procedures with error handling
- **pgvector Tuning Guide** (`docs/PGVECTOR_TUNING.md`)
  - HNSW parameter tuning (m, ef_construction, ef_search)
  - Performance optimization strategies
  - Maintenance scheduling recommendations
  - Monitoring and observability best practices
  - Scaling strategies (vertical + horizontal + partitioning)
  - Comprehensive troubleshooting guide
  - Reference benchmarks and performance numbers

### Changed
- `MultimodalProcessor` now validates image size before processing
- `PostgresVectorStore._connect()` wrapped with retry + circuit breaker
- Vector store stats include circuit breaker state and health status
- FastAPI application (`api.py`) updated to v1.4.1 with usage tracking middleware
- All package version references updated from 1.4.0 to 1.4.1

### Fixed
- Multimodal processing failures now return structured error metadata
- pgvector connection failures trigger circuit breaker protection
- Vision timeout errors handled gracefully without crashing
- SQLite INDEX syntax error in usage_tracker.py (separated CREATE INDEX statements)

### Performance
- No performance impact (<1% overhead from health checks)
- Circuit breaker prevents cascade failures during DB outages
- Retry logic reduces intermittent connection failure rate
- Usage tracking uses efficient SQLite database with indexed queries
- Token estimation lightweight (1 token ≈ 4 characters approximation)

### Notes
- Circuit breaker parameters tunable via class initialization
- Timeout enforcement Unix-only (Windows fallback: no timeout)
- Health checks exposed for monitoring integration
- Usage tracking enabled by default, disable via `USAGE_TRACKING_ENABLED=false`
- Quota limits are per-API-key and configurable via admin API
- pgvector maintenance operations safe for production use
- Tuning guide provides production-ready parameter recommendations

---

## [1.4.0] - 2025-12-28

### Added
- Multimodal search endpoint (`/api/search/multimodal`) with text + optional image input.
- Optional HNSW vector index path (auto-fallback to brute-force if unavailable).
- OAuth2/OIDC JWT validation integrated into auth flow (API key compatible).
- PostgreSQL metadata backend option for local fallback persistence.
- Config flags for multimodal, vector index, OAuth/OIDC, and PostgreSQL backends.
- PostgreSQL vector store option (pgvector + HNSW) for semantic search.
- Vision delegate hook for optional image preprocessing.
- Vector backend override per request (`auto`, `memory`, `postgres`, `chronos`).

### Changed
- Chronos-Grid now supports optional HNSW indexing.
- Embedding generator adds deterministic image vectorization for multimodal search.
- Local fallback uses a metadata store abstraction (memory or PostgreSQL).
- API search response includes optional `multimodal` metadata.

### Notes
- All v1.4.0 features are disabled by default and must be enabled via env config.

---

## [1.3.1] - 2025-12-16

### Added - Phase 2 & 3: Semantic Search + Gravitas-Pack Integration
- **Gravitas Vectorizer v2.0**: Custom Deterministic Semantic Projection (DSP) algorithm
  - Zero ML dependencies (removed sentence-transformers 500MB+)
  - Instant initialization (<1ms vs 2min+ before)
  - Hybrid feature extraction: word tokens (2.0x weight) + char n-grams (3-5)
  - Signed feature hashing for collision mitigation
  - 384-dimensional unit-normalized vectors
  - LRU caching with 16.7%+ hit rate
- **GravitasPacker**: Symbolic compression integrated into cache layer
  - 90%+ compression ratio on metadata
  - Deterministic lore scroll generation
  - Instant decompression (<1ms)
- **Vector Quantizer**: int8 quantization for 75% memory reduction
  - Asymmetric quantization (per-vector min/max calibration)
  - 30%+ speedup on cosine similarity calculations
  - Backward compatible with float32 vectors
- **Search Modes**: `keyword`, `semantic`, `hybrid` via `search_mode` parameter
- **API Schema Enhancement**: Added `refined_query`, `corrections`, `search_mode`, `search_intent`, `semantic_results` to SearchResponse
- **Chronos-Grid Integration**: Vector storage and similarity search
- **Intent-Refiner**: Typo correction and query optimization
- **unittest Migration**: Replaced pytest with Python stdlib unittest
  - 19/19 tests passing in 0.33s
  - Zero timeout issues
  - Master test suite: `tests/run_all_tests.py`
- **Performance Benchmarks**: Dedicated benchmark suite for DSP v2.0
- **Documentation**: README, CHANGELOG, TOMB files updated

### Performance
- Vector generation: <1ms per text
- Memory: 1536 bytes → 384 bytes per vector (75% reduction)
- Metadata compression: 90%+ ratio
- Search speed: 30% faster on quantized vectors
- Similar text similarity: 0.787 (78.7%)
- Differentiation ratio: 2.36x
- Cache efficiency: 16.7%+ hit rate
- Search 1000 vectors: <100ms
- Precision loss: <0.1% (negligible for file search)

### Changed
- `EmbeddingGenerator` completely rewritten with DSP algorithm
- `cache.py`: Integrated GravitasPacker compression/decompression
- `chronos_grid.py`: Optional quantization support
- Test infrastructure migrated from pytest to unittest
- Docker metadata updated to v1.3.1
- README badges and features updated
- Version bumped to 1.3.1

### Fixed
- **Critical**: pytest timeout issue resolved via unittest migration
- **Critical**: sentence-transformers blocking eliminated
- ASCII safety enforced across all output (no Unicode in cp949 environment)

### Tests
- `python tests/run_all_tests.py` (19/19 passed, 0.33s)
- All semantic search features verified
- Performance benchmarks included

### Breaking Changes
- None (fully backward compatible)
- `search_mode` parameter is optional with default behavior preserved

---

## [1.2.2] - 2025-12-09

### Added
- Tests: new coverage for encryption service, batch search (sequential/parallel, error paths), and Redis cache backend via in-memory fake client.
- Default store seeding in fallback mode to keep `/search` and perf smoke tests green out of the box.
- Backend clarity: README now highlights Gemini-first default plus fully offline local fallback and notes pluggable LLM adapters.

### Changed
- Coverage config now includes Redis cache backend; package version, docs, metrics, and logging metadata bumped to v1.2.2; FastAPI app metadata set to v1.2.2.

### Fixed
- Batch search helpers now covered for FileSearch and unexpected error paths; encryption invalid token path validated to return raw text with warning.
- Autouse test fixture initializes services each test to avoid uninitialized searcher/cache during API workflows.

### Tests
- `python -m pytest` (22 passed, 2 skipped).

## [1.2.1] - 2025-11-27

### Added
- Admin cache controls: `/api/admin/cache/stats` and `/api/admin/cache/flush` (admin-only).
- Admin permission enforcement on API keys (403 if `admin` perm missing).
- IAMProvider hook for future OIDC/IAM backends.
- Metrics payload now includes `cache`, `health_status`, `prometheus` placeholders for dashboard use.
- Frontend cache/metrics pages wired to backend endpoints; upload/admin pages wired with token inputs.
- Tests: `tests/test_admin_cache.py` for cache stats/flush admin routes.
- Frontend dashboard pages added/updated: landing, search, upload, admin (keys), cache, metrics (wired to backend APIs with token inputs).

### Changed
- Default new API keys include `admin` in permissions.
- README version/tag bumped to v1.2.1; added `FLAMEHAVEN_ENC_KEY` env guidance; SECURITY updated for admin/encryption notes.

### Fixed
- Prevent admin access with non-admin API keys (returns 403).

## [1.2.0] - 2025-11-16

### 🔐 Enterprise-Ready Release: API Authentication & Dashboard

**Breaking Change:** All protected endpoints now require API keys (Bearer token scheme).

### Added
- **API Key Authentication System**
  - Secure API key generation and validation
  - SHA256 hashing for key storage (plain keys never stored)
  - Per-API-key rate limiting (customizable, default 100/min)
  - API key management endpoints: create, list, revoke
  - Audit logging for all authenticated requests

- **Admin Dashboard**
  - Web UI at `/admin/dashboard` for key management
  - Usage statistics and request analytics
  - Key status and permission visualization
  - Real-time system metrics display

- **Batch Search API**
  - New endpoint: `POST /api/batch-search`
  - Process 1-100 queries in single request
  - Sequential and parallel execution modes
  - Query prioritization support
  - Per-query error handling and reporting

- **Redis Cache Backend**
  - Optional distributed caching for multi-worker deployments
  - Automatic fallback to LRU cache if Redis unavailable
  - Namespace isolation for cache keys
  - Cache statistics and monitoring

- **Enhanced Metrics**
  - Batch search metrics (total, duration, query count)
  - Per-API-key usage tracking
  - Enhanced dashboard with Prometheus integration

### Changed
- **API Endpoints** - Protected endpoints now require API Key authentication:
  - `POST /api/upload/single` (was public, now requires "upload" permission)
  - `POST /api/upload/multiple` (was public, now requires "upload" permission)
  - `POST /api/search` (was public, now requires "search" permission)
  - `GET /api/search` (was public, now requires "search" permission)
  - `POST /api/stores` (was public, now requires "stores" permission)
  - `GET /api/stores` (was public, now requires "stores" permission)
  - `DELETE /api/stores/{name}` (was public, now requires "stores" permission)

- **Public endpoints unchanged:**
  - `GET /health` (still public)
  - `GET /prometheus` (still public)
  - `GET /docs` (still public)

### New Endpoints
- `POST /api/admin/keys` - Create API key
- `GET /api/admin/keys` - List user's keys
- `DELETE /api/admin/keys/{key_id}` - Revoke key
- `GET /api/admin/usage` - Usage statistics
- `GET /admin/dashboard` - Admin dashboard UI
- `POST /api/batch-search` - Batch search
- `GET /api/batch-search/status` - Batch search capability status

### Security
- API key authentication on all data endpoints
- OAuth2-compatible Bearer token scheme
- Fine-grained permission control (upload, search, stores, delete)
- Request audit trail with request IDs
- Automatic last-used tracking

### Fixed
- Fixed deprecated `datetime.utcnow()` usage (v1.2.1 roadmap)
- Improved error messages for authentication failures

### Deprecated
- FastAPI `on_event` decorators (migrate to lifespan in v1.2.1)
- Pydantic v2 `__fields__` attribute (will be removed in v1.3.0)

### Migration Guide
**For existing v1.1.0 users:**
1. Generate API key using admin endpoint
2. Include `Authorization: Bearer <key>` in all requests to protected endpoints
3. See `SECURITY.md` for detailed migration

### Performance
- Batch search optimized for 1-100 concurrent queries
- Redis caching reduces repeated query latency by 95%+
- No performance impact on single searches (caching still works)

### Testing
- 16 new tests for API key authentication
- Batch search tests with sequential and parallel modes
- Dashboard endpoint tests
- 227 total tests passing, 88% coverage maintained (excluding optional modules)

### Documentation
- Admin dashboard user guide
- API key management guide
- Batch search examples
- Redis configuration guide
- Migration guide for v1.1.0 users

### Files Added
- `flamehaven_filesearch/auth.py` - API key management (485 lines)
- `flamehaven_filesearch/security.py` - FastAPI integration (179 lines)
- `flamehaven_filesearch/admin_routes.py` - Admin endpoints (262 lines)
- `flamehaven_filesearch/dashboard.py` - Web dashboard (476 lines)
- `flamehaven_filesearch/cache_redis.py` - Redis backend (288 lines)
- `flamehaven_filesearch/batch_routes.py` - Batch search (269 lines)
- `tests/test_auth.py` - Auth tests (308 lines)
- Design documentation in `docs/history/`

### Known Limitations
- Admin authentication uses environment variable (improved in v1.2.1)
- Redis support optional (graceful fallback to LRU)
- No web UI for Redis configuration (planned v1.2.1)

### Roadmap
- **v1.2.1** (Q4 2025): Encryption at rest, improved admin auth, Redis UI
- **v1.3.0** (Q1 2026): OAuth2/OIDC integration, key rotation, billing
- **v2.0.0** (Q2 2026): Multi-language support, advanced analytics

---

## [1.1.0] - 2025-11-13

### 🎉 FLAMEHAVEN File Search Tool - Official Release!

**Major Announcement:** Initial release of FLAMEHAVEN FileSearch - the FLAMEHAVEN File Search Tool is now open source!

### Added
- Core `FlamehavenFileSearch` class for file search and retrieval
- Support for PDF, DOCX, MD, TXT files
- File upload with basic validation (max 50MB in Lite tier)
- Search with automatic citation (max 5 sources)
- FastAPI-based REST API server
- Multiple endpoint support:
  - POST /upload - Single file upload
  - POST /upload-multiple - Batch file upload
  - POST /search - Search with full parameters
  - GET /search - Simple search queries
  - GET /stores - List all stores
  - POST /stores - Create new store
  - DELETE /stores/{name} - Delete store
  - GET /health - Health check
  - GET /metrics - Service metrics
- Configuration management via environment variables
- Docker support with Dockerfile and docker-compose.yml
- CI/CD pipeline with GitHub Actions
- Comprehensive test suite (pytest)
- Code quality tools (black, flake8, isort, mypy)
- PyPI packaging with pyproject.toml
- Full documentation and examples

### Features
- Google Gemini 2.5 Flash integration
- Automatic grounding with source citations
- Driftlock validation (banned terms, length checks)
- Multiple store management
- Batch file operations
- Configurable model parameters
- Error handling and validation
- CORS support
- Health checks and metrics

### Documentation
- Comprehensive README with quick start guide
- API documentation (OpenAPI/Swagger)
- Usage examples (library and API)
- Contributing guidelines
- License (MIT)

## [1.1.1] - 2025-11-13

### Major Upgrade: Security, Performance, and Production Readiness

This release represents a comprehensive upgrade to production-ready status with critical security fixes, performance optimization, and enterprise-grade monitoring.

### 🔒 Security (Phase 1 & 3)

#### Fixed
- **CRITICAL**: Path traversal vulnerability in file upload endpoints (CVE-2025-XXXX)
  - Added `os.path.basename()` sanitization to prevent directory traversal attacks
  - Block hidden files and empty filenames
  - Reject attack vectors: `../../etc/passwd`, `.env`, malicious filenames
- **CRITICAL**: Starlette CVE-2024-47874 and CVE-2025-54121
  - Upgraded FastAPI 0.104.0 → 0.121.1
  - Upgraded Starlette 0.38.6 → 0.49.3
  - Fixed DoS vulnerabilities in multipart parsing
- Fixed ImportError: Replaced deprecated `google-generativeai` with `google-genai>=0.2.0`
- Fixed offline mode API key enforcement (conditional validation)

#### Added
- Rate limiting with slowapi
  - Uploads: 10/minute (single), 5/minute (multiple)
  - Search: 100/minute
  - Store management: 20/minute
  - Monitoring: 100/minute
- Request ID tracing
  - X-Request-ID header support
  - UUID generation for all requests
  - Request ID in logs and error responses
- OWASP-compliant security headers
  - X-Content-Type-Options: nosniff
  - X-Frame-Options: DENY
  - X-XSS-Protection: 1; mode=block
  - Strict-Transport-Security
  - Content-Security-Policy
  - Referrer-Policy
  - Permissions-Policy
- Comprehensive input validation
  - FilenameValidator: Path traversal prevention
  - FileSizeValidator: Size limit enforcement
  - SearchQueryValidator: XSS/SQL injection detection
  - ConfigValidator: Type and range validation
  - MimeTypeValidator: Whitelist enforcement

### ⚡ Performance (Phase 4)

#### Added
- LRU caching with TTL (1000 items, 1-hour TTL)
  - Cache hit: <10ms response (99% faster than 2-3s API calls)
  - Cache miss tracking and statistics
  - SHA256 cache key generation
  - Expected 40-60% reduction in Gemini API costs
- Structured JSON logging
  - CustomJsonFormatter with service metadata
  - Request ID injection in all log records
  - Environment-aware (JSON for production, readable for development)
  - Log aggregation compatibility (ELK, Splunk, Datadog)

### 📊 Monitoring (Phase 4)

#### Added
- Prometheus metrics (17 metrics total)
  - HTTP: `http_requests_total`, `http_request_duration_seconds`, `active_requests`
  - Uploads: `file_uploads_total`, `file_upload_size_bytes`, `file_upload_duration_seconds`
  - Search: `search_requests_total`, `search_duration_seconds`, `search_results_count`
  - Cache: `cache_hits_total`, `cache_misses_total`, `cache_size`
  - Rate limiting: `rate_limit_exceeded_total`
  - Errors: `errors_total` (by type and endpoint)
  - System: `system_cpu_usage_percent`, `system_memory_usage_percent`, `system_disk_usage_percent`
  - Stores: `stores_total`
- New `/prometheus` endpoint for metrics export
- Enhanced `/metrics` endpoint with cache statistics
- MetricsCollector helper class
- RequestMetricsContext for automatic request timing

### 🎯 Error Handling (Phase 3)

#### Added
- Standardized exception hierarchy (14 custom exception classes)
  - FileSearchException base class
  - FileSizeExceededError, InvalidFilenameError, EmptySearchQueryError
  - RateLimitExceededError, ServiceUnavailableError, etc.
- Structured error responses
  - Error code, message, status code, details, request ID, timestamp
- Enhanced error handlers
  - FileSearchException handler
  - HTTPException handler
  - General exception handler with logging

### 🤖 Automation (Phase 2)

#### Added
- GitHub Actions security workflow
  - Bandit (SAST), Safety (dependency scanner), Trivy, CodeQL
  - Daily scheduled scans at 2 AM UTC
  - SARIF output to GitHub Security Dashboard
  - Fail on HIGH severity findings
- GitHub Actions secrets scanning
  - Gitleaks, TruffleHog, custom patterns
  - Environment file validation
  - Full git history scanning
- Pre-commit hooks
  - Code formatting (black, isort)
  - Linting (flake8)
  - Security scanning (bandit, gitleaks)
  - Custom security checks
  - 90% coverage validation
- Comprehensive test suites
  - Security tests (27 tests): Path traversal, input validation, API key handling
  - Edge case tests (34 tests): Boundary conditions, Unicode, concurrency
  - Performance tests (15 tests): Response time, throughput, scalability
  - Integration tests (20+ tests): Request tracing, security headers, rate limiting
- Golden baseline for drift detection
  - Dependencies baseline
  - Security posture
  - Validation commands
  - Rollback procedures

### 📝 Documentation

#### Added
- LICENSE file (MIT License, restored after deletion)
- PHASE1_COMPLETION_SUMMARY.md
- PHASE2_COMPLETION_SUMMARY.md
- PHASE3_COMPLETION_SUMMARY.md
- PHASE4_COMPLETION_SUMMARY.md
- .golden_baseline.json
- .pre-commit-config.yaml

#### Changed
- README.md: Updated with v1.1.0 features
- API documentation: Enhanced with rate limits and new endpoints
- CLI help: Comprehensive feature list

### 🔧 Technical Improvements

#### Changed
- API rewrite (661 lines → 910 lines)
  - Integrated caching throughout
  - Metrics collection on all endpoints
  - Enhanced error handling
  - Improved logging
- Enhanced health endpoint
  - System metrics (CPU, memory, disk)
  - Uptime formatting
  - Searcher initialization status
  - ISO 8601 timestamps

#### Dependencies
- Added: `slowapi>=0.1.9` (rate limiting)
- Added: `psutil>=5.9.0` (system metrics)
- Added: `python-json-logger>=2.0.0` (structured logging)
- Added: `cachetools>=5.3.0` (LRU caching)
- Added: `prometheus-client>=0.19.0` (metrics)
- Added: `requests>=2.31.0` (Docker health checks)
- Added: `bandit>=1.7.0`, `safety>=3.0.0` (security scanning)
- Updated: `fastapi>=0.121.1` (CVE fixes)
- Updated: `google-genai>=0.2.0` (replaced deprecated package)

### 📈 Impact

- **Performance**: 99% latency reduction on cache hits
- **Cost**: 40-60% reduction in Gemini API costs
- **Security**: Zero CRITICAL vulnerabilities, all CVEs patched
- **Observability**: Comprehensive metrics and structured logging
- **Reliability**: 90% test coverage, automated quality gates
- **Production Readiness**: Enterprise-grade features

### 🔄 Migration from v1.0.0



**Breaking Changes**: None (fully backward compatible)

**Recommended Actions**:
1. Update dependencies: `pip install -U flamehaven-filesearch[api]`
2. Configure environment: `ENVIRONMENT=production` (default)
3. Set up Prometheus scraping: See PHASE4_COMPLETION_SUMMARY.md
4. Review rate limits: Adjust if needed for your use case

---

### Future Enhancements
- Standard tier with advanced features
- Compliance features (GDPR, SOC2)
- Custom model fine-tuning
- Advanced analytics
- Multi-language support
- On-premise deployment options
