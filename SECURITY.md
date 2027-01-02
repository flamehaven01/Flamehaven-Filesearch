# Security Policy

## Supported versions

Fixes go into the newest version only. Versions before 1.7.0 have known holes, see [CHANGELOG.md](CHANGELOG.md): upgrade.

**Python 3.8, 3.9 and 3.10 get no fixes.** They need version 1.10.0 or older, and pip installs 1.10.0 there without a word, also with `pip install -U`. See what you have with `pip show flamehaven-filesearch`; for a fixed version use Python 3.11 or newer.

## Reporting a vulnerability

Write to security@flamehaven.space, not into a public issue. Say what happens, how to repeat it, and which version you use.

---

## What this server protects against

Three kinds of people can harm a document search: those who write documents, those who have a key, and those who can only reach the port.

### Documents written by others

A language model can follow instructions that stand in a document. Four gates stand between a document and the reader of an answer (`flamehaven_filesearch/guard.py`):

| Gate | What it does |
|---|---|
| Files | Refuses binary files that are no supported document, and Office files that unpack to more than `MAX_UNPACKED_SIZE_MB` |
| Text | Leaves out what a reader of the file cannot see: invisible and direction-changing characters, hidden HTML elements, comments in Markdown, hidden or white text in Word, white, transparent or tiny text in PDF. The log says how many characters were left out |
| Prompt | Marks where a document begins and ends with a random code that is new for every question, so that a document cannot pose as the question. Access keys of known formats (AWS, GitHub, Google, Slack, `sk-...`, private keys) are replaced before the text goes to the model, and also in answers without a model and in passages for an AI. A part of a key is recognized by the whole document; up to 7 characters of it can remain where a passage begins or ends |
| Answer | Removes images, and links, web and e-mail addresses that stand neither in the documents nor in the question, also while the answer is streamed. An unknown host without `https://` stays as text, cut off from what follows it. Otherwise an answer could send what it knows to another server as part of an address |

### People with a key

- Permissions `search`, `upload`, `stores`, `documents:read`, `documents:delete`, `admin`; a key without the permission gets HTTP 403. `search` finds passages, and only `documents:read` lists documents and opens them whole. In v1.12.0 `search` did that too, and `stores` deleted single documents.
- Passages are parts of documents: a short document is one passage, and whoever asks enough questions sees much of a long one. Limit a key with `store:NAME` if its holder should not know what a store says.
- `upload` replaces a document of the same path, and `stores` deletes a store with all its documents.
- The log says who opened or deleted which document, and who was refused ([audit log](docs/wiki/Production_Deployment.md#audit-log)).
- `store:NAME` limits a key to that store, in all routes and over the WebSocket. Several are possible. A key without any `store:` may use all stores, and so may `admin`. OAuth tokens: scope `filesearch:store:NAME`.
- An OAuth token that names an audience is accepted only if `OAUTH_AUDIENCE` is that name. Roles make an admin only if `OAUTH_REQUIRED_ROLES` lists them.
- A limit per minute for each key, and daily and monthly quotas.
- Keys can expire and be revoked. Only their hash is stored.

### Everybody who reaches the port

- After 20 wrong keys in a minute an address gets HTTP 429 (`FAILED_KEYS_PER_MINUTE`). Keys that were right from there before go on working.
- The size of a request is checked before it is read, and beyond 1 MB it needs a valid key.
- `/metrics` and `/prometheus` are off, and need an admin key when they are on. `FLAMEHAVEN_METRICS_LOCAL_ACCESS=1` makes an exception for programs on the same computer; a proxy there that adds no forwarding header would pass for one.
- File names cannot leave the folder of the server; `X-Request-ID` is taken over only if it is a plain identifier.
- Security headers: `X-Content-Type-Options`, `X-Frame-Options`, `Content-Security-Policy`, `Strict-Transport-Security`, `Referrer-Policy`, `Permissions-Policy`.

## How it is tested

`python benchmarks/run.py attacks` starts a server and runs 28 attacks against it, with a model that does what the attacker wants. The results are in [Benchmarks](docs/wiki/Benchmarks.md#attacks). `tests/test_guard.py` has the single cases.

## What it does not protect against

- **Instructions that everybody can see.** The marks in the prompt make it harder to persuade a model, not impossible. Studies in which the attacker adapts to the defense break most defenses of this kind ([The Attacker Moves Second](https://arxiv.org/abs/2510.09023)). So this server gives the model no tools, and checks the answer. A document can still lead to a wrong answer. No real model was used in the tests.
- **Hidden text in other ways**: colors and classes from a style sheet, hidden sheets in Excel, text beside a slide, and PDF files when only `pypdf` is installed.
- **Access keys in other formats**, passwords and personal data in documents: they are shown and sent to the model provider like all other text. With `LLM_PROVIDER=ollama` nothing leaves your computer.
- **Gemini's own file search** (from Python, without `keep_documents_here`; never in the API server): Google reads the files. Only the limit for unpacked files and the check of the answer apply there.
- **Reading the disk of the server.** Documents are stored unencrypted. `FLAMEHAVEN_ENC_KEY` encrypts only names and permissions of the keys.
- **A few characters in the name of a host** without `https://`, such as `word.example.com`: some readers make a link of it, and a click tells its owner the name.
- **Floods from many addresses**: use a proxy or service for that. Limits are counted in the memory of one server. Behind a proxy on another computer all visitors count as one, unless `FORWARDED_ALLOW_IPS` names the proxy.

## Running it safely

- HTTPS through nginx or Traefik; do not open port 8000 to the internet.
- A long random `FLAMEHAVEN_ADMIN_KEY` (`openssl rand -base64 32`), used only to create keys.
- One key per person or program, with `store:NAME` and no permission more than needed.
- `PERSIST_PATH` and `data/` readable for the server only, and in your backup.
- `pip install -U "flamehaven-filesearch[api]"` now and then, and `pip-audit`.
