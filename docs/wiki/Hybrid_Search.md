# Hybrid Search: BM25 + Vectors

Implemented in `engine/hybrid_search.py` and `engine/knowledge_atom.py`.

---

## Overview

Hybrid search fuses two complementary retrieval signals into one:

| Signal | Source | Strengths |
|---|---|---|
| **BM25** | `engine/hybrid_search.py` | Exact term match, all scripts, fast |
| **Semantic** | ChronosGrid (DSP v3.0) | Similar spelling: typos, word forms, compounds. No synonyms, no translation |

The fused ranked list is resolved to document dicts via stable URI lookup.

---

## Activating Hybrid Search

Pass `search_mode="hybrid"` to `search()`:

```python
result = searcher.search(
    "RAG pipeline performance",
    store_name="docs",
    search_mode="hybrid",
)
```

Or via REST API:

```json
POST /api/search
{
  "query": "RAG pipeline performance",
  "store": "docs",
  "search_mode": "hybrid"
}
```

---

## BM25 Engine

```python
from flamehaven_filesearch.engine.hybrid_search import BM25

bm25 = BM25(k1=1.5, b=0.75)
bm25.fit(["document one text", "document two text"])
results = bm25.search("document text", top_k=5)
# [{"id": 0, "score": 1.23}, ...]
```

**Tokenizer:** `split_words()`: runs of letters and digits of one script, in small
letters and without accents (see [Other scripts](#other-scripts)). Then the forms of a word are reduced to one, in documents and in questions alike:
- English endings: "change", "changes", "changed" and "changing" match each other
- Korean particles and sentence endings are left out

Korean words are then looked up as overlapping pairs of syllables: "환불기간" as "환불",
"불기" and "기간". So "환불 기간" finds "환불기간" and the other way round, and "해운대" finds
"부산해운대호텔". The pairs of one word of the question share its weight: each of n pairs
counts 1/√n.

These are fixed rules without a dictionary. Irregular forms ("went") and other words
for the same thing ("CFO" for "chief financial officer") are not matched.

### Other scripts

`engine/letters.py` has the rules, the same for documents and questions:

- **Chinese characters** are read by their Korean sound: `獨立宣言書` is `독립선언서`, `歷史`
  is `역사`, `比率` is `비율`. Then they are looked up in pairs like Korean words.
- **Japanese kana** and characters without a Korean sound, such as the simplified `签` and
  `订`, are looked up in pairs as they are.
- **Accents** of Latin and Greek letters are left out: "café" is "cafe". Those of
  Cyrillic letters stay, except that `ё` is `е`.
- Raised digits, mostly footnotes, separate words.

Limits:

- Each character has one sound. `樂` can be 악, 낙 or 요 in Korean, only one of them is found.
- Words that sound the same in Korean are the same word, as they are in Hangul.
- Chinese, Japanese and Korean forms of a character (`国`, `國`) match only where the
  table lists both.
- Only keyword search and the keyword half of `hybrid` read characters by their sound.
  The vectors of `semantic` compare spelling: use `hybrid` for such documents.
- Endings are known for English and Korean only. Thai has no spaces between words, so
  only whole phrases are found there.
- `search_confidence` is too low for long Chinese, Japanese and Thai questions: without
  spaces a whole phrase counts as one word.

**Index lifecycle:**
- Built lazily on first hybrid search after any upload
- Marked dirty (`_bm25_dirty`) when new files are added
- Corpus includes both main docs and KnowledgeAtom chunk atoms
- Lists for every word the documents that have it; a search scores only those

---

## Fusion of the Two Rankings

```
score(d) = sum over lists L of [ weight_L * score_L(d) / best score in L ]
```

- With the vectors of a model (`EMBEDDING_PROVIDER=ollama`) the weights are others, see
  [Architecture.md](Architecture.md#2a-hybrid-search).
- Weights: BM25 1.0, vectors 0.3. The vectors are hashes of words and parts of words,
  not of meaning. With equal weights the right document came first less often than
  with BM25 alone.
- Scores, not ranks: a document that BM25 finds far better than all others stays first.
  Until v1.8.0 the ranks were added up (Reciprocal Rank Fusion). In 4,852 searches with
  English and Korean questions, half of them with a typing error, the right document came
  first 55 times where it did not before, and 30 times the other way round.
- 20 passages are taken from the vectors and `max_sources * 2` (10) from BM25
- Doc ID: stable URI string (works across both result lists)
- Outputs top-k fused results, resolved to full doc dicts

---

## KnowledgeAtom Indexing

Each uploaded file produces:
1. **File-level doc** — full content, URI `local://<store>/<encoded_abs_path>`
2. **Chunk atoms** — 800-char windows (120-char overlap), URI `local://<store>/<encoded_abs_path>#c0001`, `#c0002`, ...

Chunks shorter than 80 chars are dropped (noise filter).

Each chunk atom is:
- Embedded via `embedding_generator.generate(chunk_text)`
- Injected into ChronosGrid for semantic retrieval
- Registered in `_atom_store_docs` for URI lookup after the fusion

This means hybrid search operates at chunk granularity — a query for a specific
paragraph will surface that paragraph's atom, not just the parent file.

---

## Stable URI Scheme

```
local://<store_name>/<urllib.parse.quote(abs_path, safe='')>
```

Example:
```
local://docs/C%3A%5CUsers%5Cme%5Cdocs%5Creport.pdf
```

- Globally unique: two files named `README.md` in different directories get different URIs
- Reversible: `urllib.parse.unquote(uri.split("/", 3)[-1])` recovers the absolute path
- Fragment URIs for atoms: append `#c0001` to the base file URI

---

## Search Flow (hybrid mode)

```
search(query, search_mode="hybrid")
  │
  ├─ intent_refiner.refine_intent(query)  → refined query
  │
  ├─ embedding_generator.generate(refined) → query vector
  │
  ├─ _query_vector_backend()
  │   └─ ChronosGrid.seek_vector_resonance(query_vec, top_k=5) → sem_results
  │      (vectors of this store only)
  │
  └─ _local_search(search_mode="hybrid", semantic_results=sem_results)
      │
      └─ _run_hybrid_rerank(store_name, query, sem_results)
          │
          ├─ _rebuild_bm25(store_name)  [if dirty]
          │   └─ BM25.fit_counts(docs + atoms)  [words of unchanged docs are reused]
          │
          ├─ BM25.search(query, top_k=max_sources*2*bm25_multiplier)  → bm25_ranked
          ├─ sem_results → sem_ranked  (URI-keyed)
          │
          ├─ score_fusion([bm25_ranked, sem_ranked], [1.0, 0.3])
          │
          └─ [_get_doc_by_uri(uri) for each fused item]  → resolved_docs
              │
              ├─ word_coverage(question, passages of the first document, bm25)
              │   └─ share of the question's words found → confidence [0, 1]
              │
              └─ SearchQualityGate.evaluate(confidence)
                  ├─ PASS   (> 0.75)  → return as-is
                  ├─ FORGE  (> 0.45)  → augment with keyword-matched docs
                  └─ INHIBIT (≤ 0.45) → take the keyword ranking and judge again;
                                        still ≤ 0.45 → low_confidence: true
```

---

## Sections of a Paper

Implemented in `engine/sections.py`, for all search modes.

"What is the conclusion of the paper on X?" shares no word with the conclusion itself.
When a question names a section and a paper, study, report, article or thesis, and nothing
else but words of the title, the answer is that section of the first document, up to 800
characters. A language model gets up to 1,200.

| Section | Words in the question |
|---|---|
| Abstract | abstract, summary, summarize |
| Methods | method, methodology |
| Results | results, findings |
| Limitations | limitations |
| Future work | future work, research or directions |
| Conclusion | conclusion, conclude, takeaway |

The Korean words work the same way. Sections are found by their headings: numbered, in
Markdown, in bold, or plain on a line of their own. Without such a heading, or when the
question asks for more ("Which method does the paper use for fog?"), the passage with the
words of the question is shown as before. How often it works:
[Benchmarks.md](Benchmarks.md#sections-of-papers).

---

## Your own synonyms

The search compares words, so a question about "vacation" does not find a document that only says "annual leave". If you know such pairs, write them into a JSON file and name it in `QUERY_EXPANSION_PATH`:

```json
{
  "vacation": ["annual leave", "days off"],
  "sick note": ["medical certificate"],
  "휴가": ["연차"]
}
```

A question with a word on the left is then also searched with the words on the right, in all search modes and in `POST /api/passages`. Other forms of the left word count too: "vacations", and "휴가는" with a Korean particle.

- It works from left to right only. For both directions write both lines.
- One question gets at most 6 synonyms (`QUERY_EXPANSION_MAX_EXTRA`).
- A synonym counts as much as a word of the question. A document with another word of the question can still come first.
- The file is read when the server starts. If it cannot be read, the server starts without it and the log says why.
- There is no list built in: which words mean the same depends on your documents.

---

## Quality Gate & Meta-Learner

Implemented in `engine/quality_gate.py`. Zero new dependencies
— pure Python stdlib (`math`, `statistics`).

### Confidence Scoring

How much of the question is found in the document that is returned first? The same
measure is used in keyword, semantic and hybrid search and for the documents that a
language model answers from:

```
confidence = weight of the question's words in the best passage
             / weight of all words of the question
weight     = 1 + ln((N + 1) / (n + 1))     # N passages, n of them have the word
```

- Words are compared as in the keyword search ("changes" finds "change"). A Korean word
  is there if more than half of its pairs are; of verbs made with "하다" or "되다" only the
  noun counts.
- Words that any question has ("what", "how long", "is there", also in Korean) do not
  count, unless the question has no others.
- Only one passage of a long document counts at a time: words that are spread over
  many pages are no answer.
- If the question is the title of a document, the confidence is 0.84 to 0.92.

Up to v1.6.5 the confidence of hybrid search was the agreement of the two rankings,
and that of keyword search always 0.7. It marked 55% of the right answers as
uncertain; now it is 9% ([Benchmarks.md](Benchmarks.md#accuracy)).

### Quality Gate Verdicts

| Verdict | Condition | Action |
|---|---|---|
| **PASS** | confidence > 0.75 | Return fused results as-is |
| **FORGE** | 0.45 < confidence ≤ 0.75 | Augment with keyword-matched docs (fill gaps) |
| **INHIBIT** | confidence ≤ 0.45 | Use the keyword ranking instead and judge it again; if it is not better, `low_confidence: true` |

FORGE verdict: after the fusion, iterates over `docs` and appends any
non-duplicate URI that produces a valid `_build_snippet()` hit, up to `max_sources`.

After the search, whatever the verdict, `missing_words()` compares the question with the
whole first document, not only with its best passage, and the result names the words that
it does not have.

### Meta-Learner Alpha Adaptation

`SearchMetaLearner` tracks per-store `(mode, confidence)` history. Every 100
queries, it compares average confidence for semantic/hybrid vs keyword paths and
recommends a new alpha via EMA:

```
alpha_new = 0.70 * alpha_current + 0.30 * alpha_target
```

Alpha controls BM25 candidate pool size in `_run_hybrid_rerank`:

```python
bm25_multiplier = max(0.5, 1.5 - alpha)
bm25_top_k = max(1, int(max_sources * 2 * bm25_multiplier))
```

| alpha | bm25_multiplier | BM25 pool (max_sources=5) |
|---|---|---|
| 0.2 (keyword-dominant) | 1.3× | 13 candidates |
| 0.5 (balanced) | 1.0× | 10 candidates |
| 0.8 (semantic-dominant) | 0.7× | 7 candidates |

Alpha is clamped to [0.2, 0.8]. Stored per-store in `self._meta_alpha`.

---

## Configuration

| Field | Default | Effect |
|---|---|---|
| `max_sources` | 5 | Number of results |
| `vector_backend` | `memory` | `memory` compares the vectors in this process, `postgres` in the database |
| `query_expansion_path` | none | File with [your own synonyms](#your-own-synonyms) |

---

## Limitations

- BM25 index is in-memory per store; not persisted across process restarts.
  On restart, the index is rebuilt lazily on first hybrid search.
- Remote (Gemini API) mode does not use BM25. Hybrid mode only applies to
  local and provider-RAG modes.
- Chunk atom granularity is fixed at 800/120-char window/overlap.
