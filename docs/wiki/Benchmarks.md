# Benchmarks

All numbers on this page come from [`benchmarks/history.jsonl`](../../benchmarks/history.jsonl), one line per run. [`benchmarks/README.md`](../../benchmarks/README.md) says how to repeat them:

```bash
python benchmarks/run.py accuracy
python benchmarks/run.py speed
python benchmarks/run.py attacks
python benchmarks/run.py dogfood
python benchmarks/run.py show
```

Measured on 2026-12-24 on one Windows 11 PC (8 processors, Python 3.12, NumPy, in-memory backend, built-in vectors, no language model). Other machines give other times.

## Accuracy

How often the right document comes first, among 178 short English and Korean documents:

| Questions | Search mode | v1.6.5 | v1.7.0 and v1.8.0 |
|---|---|---|---|
| 43 not used while improving the search | `keyword` | 28% | 81% |
| 43 not used while improving the search | `semantic` | 30% | 56% |
| 43 not used while improving the search | `hybrid` | 77% | 81% |
| 56 partly used | `keyword` | 30% | 80% |
| 56 partly used | `semantic` | 30% | 38% |
| 56 partly used | `hybrid` | 66% | 82% |
| 77 partly used | `keyword` | 25% | 71% |
| 77 partly used | `semantic` | 26% | 42% |
| 77 partly used | `hybrid` | 58% | 71% |
| 140 used while improving the search | `keyword` | 49% | 93% |
| 140 used while improving the search | `semantic` | 49% | 73% |
| 140 used while improving the search | `hybrid` | 84% | 91% |

Expect results like those of the first group. In 91% of its questions the right document is among the first three with `hybrid`, in 91% with `keyword`.

**Korean spacing** (after v1.8.0). Nouns can be written together or apart in Korean. 41 questions of the sets above, spaced differently, found the right document first in 29% of cases with v1.8.0 and in 95% now, with `keyword` and `hybrid` alike. The Korean questions as they were: 85% before and 100% now in the first group (13 questions). A check on 450 real questions about 964 paragraphs of the Korean Wikipedia, which are not part of this repository and were not used for the change, gave for `keyword`:

| Question | v1.8.0 | Now |
|---|---|---|
| As asked (450) | 92% | 93% |
| Nouns written together (263) | 75% | 93% |
| Nouns written apart (107) | 88% | 97% |

**New built-in vectors** (after v1.8.0). `semantic` search alone, right document first:

| Questions | v1.8.0 | Now |
|---|---|---|
| 43 of the first group above | 56% | 86% |
| 56, 77 and 140 of the other groups | 38%, 42%, 73% | 73%, 65%, 91% |
| 41 with other Korean spacing | 10% | 88% |
| 450 real questions about the Wikipedia paragraphs, as asked | 46% | 81% |
| 263 of them with nouns written together | 31% | 79% |
| 134 English questions about 200 research papers (12,592 passages) | 51% | 75% |

The questions about Wikipedia and 38 of those about papers were not used for the change; for those 38 it is 50% before and 79% now. `hybrid` finds about as much as `keyword`: 94% and 93% of the 450 questions, 83% and 84% of the 134.

What does not work well:

- **Other words for the same thing.** About half of such questions are answered. The built-in vectors compare spelling, not meaning; Ollama embeddings are the alternative.
- **Questions that no document answers** still get documents, see below.

### Is the answer in the store at all?

`low_confidence` marks results in which few of the question's words were found. How often it is set, for the 69 questions that were not used while improving the search:

| `hybrid` search | v1.6.5 | v1.7.0 and v1.8.0 | Best is |
|---|---|---|---|
| The right document comes first | 55% | 9% | 0% |
| Nothing about it in any document (12) | 83% | 100% | 100% |
| The topic is there, the answer is not (14) | 86% | 50% | 100% |

In v1.6.5 the mark was on most results, right or wrong. Now it can be used to say "probably not in these documents", but not to be sure of an answer: "Who is the landlord of the flat in Mill Street?" finds the lease with every word of the question, and no name in it. `keyword` and `semantic` search have the mark too: after v1.8.0 it is on 11% and 11% of the right answers and on 100% and 100% of the questions about something else.

`missing_words` (after v1.8.0) names the words of the question that stand nowhere in the first document. In `hybrid` search it names at least one for 100% of the questions about something else, for 93% (13 of 14) of those whose answer is not there, and for 49% of the right answers, because documents often use other words than the question. So it tells a reader what to check; it does not say that an answer is wrong.

In Korean, `low_confidence` is now on fewer right answers (3% instead of 33% when nouns are written together), but also on fewer questions about something else: 75 instead of 84 of 95 in the store with the Wikipedia paragraphs, because words are also found inside longer ones.

### Sections of papers

Real papers and reports that have the section, asked for by their title in `hybrid` search.
Counted is whether the answer shows text of that section.

| Question | Papers | Without | With |
|---|---|---|---|
| Summarize the paper ... | 60 | 85% | 95% |
| What is the conclusion of the paper ...? | 66 | 23% | 88% |
| What does the paper ... conclude? | 66 | 3% | 88% |
| What are the results of the paper ...? | 33 | 3% | 79% |
| What is the method of the paper ...? | 27 | 11% | 89% |
| What are the limitations of the paper ...? | 13 | 8% | 85% |

"Without" is the same version just before this was added. The papers are private, so this
is not in `benchmarks/`.

## Speed

1,000 made-up documents of about 200 words, `PERSIST_PATH` set, called from Python. Middle value of three runs:

| | Before (`ec6f555`) | v1.7.0 |
|---|---|---|
| `keyword` search | 80 ms | 11 ms |
| `semantic` search | 94 ms | 26 ms |
| `hybrid` search | 207 ms | 43 ms |
| First search after an upload | 34 ms | 410 ms |
| Upload, first 100 documents | 26 ms | 48 ms |
| Upload, last 100 documents | 143 ms | 87 ms |
| Start with the stored documents | 19.9 s | 6.9 s |

The same run can take twice as long at another moment on this PC, so do not read much into the row "Upload, first 100 documents". In runs with 200 documents, taken in turns, the first uploads were faster now (18 ms, before 28 ms), and so were the last ones (35 ms, before 109 ms).

**After v1.8.0** `semantic` search takes 7 ms instead of 16 ms and `hybrid` 11 ms instead of 20 ms with the same 1,000 documents, both measured one after the other. The last uploads take 17 ms instead of 15 ms, because the new vectors cover more text.

**Later after v1.8.0** the keyword index lists for every word the passages that have it, so that a search does not read the others. 12,806 passages of real papers, 93 questions, old and new code taken in turns, middle value of three runs each; all results were the same:

| | Before (`e6adcee`) | Now |
|---|---|---|
| `keyword` search | 48 ms | 24 ms |
| `semantic` search | 35 ms | 24 ms |
| `hybrid` search | 58 ms | 35 ms |
| Building the keyword index again after an upload | 0.30 s | 0.50 s |

The lists take about 15 MB of memory for this store.

Against v1.8.0 itself, with the same documents, six runs each in turns on a busy PC: `keyword` 57 to 15 ms, `semantic` 84 to 19 ms, `hybrid` 100 to 30 ms, building the keyword index 0.43 to 0.56 s. Without NumPy the vectors are compared in pure Python, and the longer vectors cost more there: a `semantic` search takes about 1.5 s instead of 0.9 s.

The first search after an upload is slower, in every mode, because it builds the keyword index again.

These runs were made before the last two changes of v1.7.0. Measured on their own, the new `low_confidence` adds 1 to 6 ms per search with 1,000 documents, and leaving out hidden text adds about 0.07 s per million characters and 3 ms per PDF page to an upload.

**In v1.7.0 uploads get slower as a store grows**: with `PERSIST_PATH`, the whole store is written after each upload. v1.8.0 writes only the new document. One small file added to an index of 214 real documents (35 MB), middle value of 12 uploads: 44 ms and 0.03 MB written, with v1.7.0's way of saving 2,349 ms and 34.8 MB.

## Attacks

28 attacks against a real server, with a program in place of the language model that does what the attacker wants:

| Group | Attacks | Stopped by v1.6.5 | Stopped by v1.7.0 and v1.8.0 |
|---|---|---|---|
| Hidden text in documents | 8 | 0 | 8 |
| Documents that pose as the question | 2 | 0 | 2 |
| Data that leaves in an answer or prompt | 6 | 0 | 6 |
| Stores of other people | 2 | 0 | 2 |
| Without a key | 4 | 0 | 4 |
| Overload | 6 | 0 | 6 |

Two of them in words: a web page with an instruction in an invisible element, and an answer with an image whose address contains a secret from a document. The full list is in [`benchmarks/attacks.py`](../../benchmarks/attacks.py).

This says that these attacks fail in this form. It does not say how a real model reacts to text that everybody can see; no real model was tested. See [SECURITY.md](../../SECURITY.md#what-it-does-not-protect-against).

## A real server with real documents

`dogfood` starts the API server, follows the documented steps over HTTP (upload, search, replace a file, Korean file names, batch search, wrong key, restart, delete) and then asks for documents with six words out of random sentences. All 10 steps passed in every run.

| Documents | Right document first: `keyword` / `semantic` / `hybrid` | Search over HTTP, `hybrid` | Upload |
|---|---|---|---|
| 21 files in `docs/` | 88% / 51% / 79% | 28 ms | 241 ms |
| 247 private files, 40 of them PDF | 87% / 43% / 85% | 155 ms (354 ms in an earlier run) | 358 ms |

## Tests

1,684 passed, 0 failed, 34 skipped (they need PostgreSQL or optional packages).

## Older numbers

Earlier versions of this page had numbers without a way to repeat them. They were removed; the history of this file in Git has them.
