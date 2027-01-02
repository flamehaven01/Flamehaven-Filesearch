# Benchmarks

All numbers on this page come from [`benchmarks/history.jsonl`](../../benchmarks/history.jsonl), one line per run. [`benchmarks/README.md`](../../benchmarks/README.md) says how to repeat them:

```bash
python benchmarks/run.py accuracy
python benchmarks/run.py paths
python benchmarks/run.py speed
python benchmarks/run.py attacks
python benchmarks/run.py dogfood
python benchmarks/run.py show
```

Measured on one Windows 11 PC (8 processors, Python 3.12, NumPy, in-memory backend, built-in vectors, no language model): v1.9.0 on 2026-12-27, older versions on the same questions, comparisons inside a section at the time of the change. Other machines give other times. v1.10.0 and v1.11.0 gave the same accuracy on 2026-12-28, and v1.12.0 on 2026-12-31; their speed was not measured again.

## Accuracy

How often the right document comes first, among 178 short English and Korean documents:

| Questions | Search mode | v1.6.5 | v1.7.0 and v1.8.0 | v1.9.0 |
|---|---|---|---|---|
| 43 not used while improving the search | `keyword` | 28% | 81% | 86% |
| 43 not used while improving the search | `semantic` | 30% | 56% | 86% |
| 43 not used while improving the search | `hybrid` | 77% | 81% | 86% |
| 56 partly used | `keyword` | 30% | 80% | 80% |
| 56 partly used | `semantic` | 30% | 38% | 73% |
| 56 partly used | `hybrid` | 66% | 82% | 80% |
| 77 partly used | `keyword` | 25% | 71% | 75% |
| 77 partly used | `semantic` | 26% | 42% | 65% |
| 77 partly used | `hybrid` | 58% | 71% | 75% |
| 140 used while improving the search | `keyword` | 49% | 93% | 94% |
| 140 used while improving the search | `semantic` | 49% | 73% | 91% |
| 140 used while improving the search | `hybrid` | 84% | 91% | 94% |

Expect results like those of the first group. In 91% of its questions the right document is among the first three, with `hybrid` and `keyword` alike.

In the group of 56, v1.9.0 `hybrid` has the right document among the first three less often than v1.8.0: 89% instead of 95%. These are questions in other words than the document, or with typing errors, that v1.8.0 had in second or third place.

**Korean spacing** (new in v1.9.0). Nouns can be written together or apart in Korean. 41 questions of the sets above, spaced differently, found the right document first in 29% of cases with v1.8.0 and in 95% with v1.9.0, with `keyword` and `hybrid` alike. The Korean questions as they were: 85% before and 100% now in the first group (13 questions). A check on 450 real questions about 964 paragraphs of the Korean Wikipedia, which are not part of this repository and were not used for the change, gave for `keyword`:

| Question | v1.8.0 | v1.9.0 |
|---|---|---|
| As asked (450) | 92% | 93% |
| Nouns written together (263) | 75% | 93% |
| Nouns written apart (107) | 88% | 97% |

**New built-in vectors** (v1.9.0). `semantic` search alone, right document first:

| Questions | v1.8.0 | v1.9.0 |
|---|---|---|
| 43 of the first group above | 56% | 86% |
| 56, 77 and 140 of the other groups | 38%, 42%, 73% | 73%, 65%, 91% |
| 41 with other Korean spacing | 10% | 88% |
| 450 real questions about the Wikipedia paragraphs, as asked | 46% | 81% |
| 263 of them with nouns written together | 31% | 79% |
| 134 English questions about 200 research papers (12,592 passages) | 51% | 75% |

The questions about Wikipedia and 38 of those about papers were not used for the change; for those 38 it is 50% before and 79% now. `hybrid` finds about as much as `keyword`: 94% and 93% of the 450 questions, 83% and 84% of the 134.

What does not work well:

- **Other words for the same thing.** About half of such questions are answered. The built-in vectors compare spelling, not meaning. What helps: [your own synonyms](Hybrid_Search.md#your-own-synonyms), or an AI that [asks again in other words](Search_for_AI_Agents.md). Or [the vectors of a model](#vectors-that-know-meaning).
- **Questions that no document answers** still get documents, see below.

### Is the answer in the store at all?

`low_confidence` marks results in which few of the question's words were found. How often it is set, for the 69 questions that were not used while improving the search:

| `hybrid` search | v1.6.5 | v1.7.0 and v1.8.0 | v1.9.0 | Best is |
|---|---|---|---|---|
| The right document comes first | 55% | 9% | 11% | 0% |
| Nothing about it in any document (12) | 83% | 100% | 100% | 100% |
| The topic is there, the answer is not (14) | 86% | 50% | 50% | 100% |

In v1.6.5 the mark was on most results, right or wrong. Now it can be used to say "probably not in these documents", but not to be sure of an answer: "Who is the landlord of the flat in Mill Street?" finds the lease with every word of the question, and no name in it. `keyword` and `semantic` search have the mark too: in v1.9.0 it is on 11% and 11% of the right answers and on 100% and 100% of the questions about something else.

`missing_words` (new in v1.9.0) names the words of the question that stand nowhere in the first document. In `hybrid` search it names at least one for 100% of the questions about something else, for 93% (13 of 14) of those whose answer is not there, and for 51% of the right answers, because documents often use other words than the question. So it tells a reader what to check; it does not say that an answer is wrong.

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

"Without" is the code just before this was added. The papers are private, so this
is not in `benchmarks/`.

## Fifteen kinds of text

Is the passage with the answer in what you get back, without a language model? Measured on 2026-12-27 with 116 English and Korean documents and 395 questions that were fixed before the first search (lines of the kind `genres` in the record). The documents and questions are not part of this repository, so these numbers cannot be repeated from outside.

"Shown" means that the answer holds a given phrase of the document, "first" that the right document is first:

| Questions | n | v1.9.0 `hybrid` shown / first | `keyword` | `semantic` | v1.8.0 `hybrid` | v1.8.0 `semantic` |
|---|---|---|---|---|---|---|
| In the words of the document | 167 | 89% / 93% | 81% / 93% | 73% / 80% | 87% / 90% | 32% / 38% |
| In other words | 109 | 28% / 35% | 30% / 36% | 16% / 25% | 28% / 37% | 3% / 9% |
| About a meaning that the text does not state | 71 | 20% / 35% | 18% / 34% | 14% / 20% | 15% / 32% | 0% / 10% |
| Written by other people, on wiki and news articles | 48 | 92% / 94% | 92% / 92% | 81% / 79% | 92% / 92% | 33% / 29% |
| All | 395 | 60% / 67% | 57% / 66% | 48% / 54% | 59% / 65% | 18% / 24% |

**The search matches words.** Ask in the words of the document and it usually finds the passage; ask what a poem or a story means and it mostly does not. The built-in vectors are hashes of words and parts of words and do not know meaning.

Against v1.8.0, `semantic` is much better (124 more questions shown, 8 fewer). With `hybrid` and `keyword` there is no difference beyond chance (8 more, 4 fewer).

**The right document, the wrong passage** happens too: in 48 questions `hybrid` had the right document first and did not show the phrase. In 47 of them it chose another passage of that document; the right one was second or third by words in 25.

v1.9.0 `hybrid` by kind of text:

| Kind | n | shown / first | Kind | n | shown / first |
|---|---|---|---|---|---|
| Wiki articles | 36 | 89% / 89% | Novels | 24 | 58% / 71% |
| News | 36 | 86% / 81% | Manuals | 24 | 54% / 79% |
| Editorials | 30 | 67% / 70% | Scripture | 24 | 50% / 54% |
| Reports | 24 | 58% / 71% | Code documentation | 24 | 50% / 50% |
| Law | 24 | 58% / 58% | Poems | 29 | 48% / 45% |
| Mathematics | 24 | 58% / 83% | Papers | 24 | 46% / 71% |
| Theory books | 24 | 58% / 67% | Essays | 24 | 46% / 50% |
| | | | Chat logs | 24 | 42% / 50% |

Read the table with care:

- About 24 questions per kind: each share can be 20 points higher or lower by chance. It shows weak spots, not a ranking.
- Except for the 48, the questions were written by the AI assistant that also works on the search, after reading the passages.
- The 48 are short questions about facts in short articles, so their high numbers do not carry over to long documents.

### A second passage of the first document

New in v1.10.0. Since the passage was the problem so often, the answer now quotes one more passage of the first document, the next best by words, in second place. The passage of the fifth document gives way; it stays in `sources`. Short documents and questions about a section of a paper are answered as before.

How often the answer holds the phrase, `keyword` / `semantic` / `hybrid`:

| Questions | v1.9.0 | With the second passage |
|---|---|---|
| 400 new ones, fixed before the change: written by people about 40 long English and Korean articles | 79% / 76% / 85% | 86% / 82% / 88% |
| The 395 above, used to choose among nine ways of doing it | 57% / 48% / 60% | 61% / 52% / 61% |
| 96 about 216 research papers | 79% / 75% / 80% | 80% / 82% / 83% |
| 38 more about the same papers | 84% / 82% / 87% | 84% / 84% / 84% |

Of the 400, `keyword` shows 28 more and none less, `semantic` 26 more and 4 less, `hybrid` 13 more and 1 less. In the last row `hybrid` shows one question less: its phrase had stood in the passage of a paper outside the first three. Which document comes first does not change.

The price: answers are up to 230 characters longer on average, and on a store of 11,600 passages the search takes 2 ms more (median; 9 ms for the slowest twentieth).

### Passages for an AI

New in v1.10.0. `POST /api/passages` gives up to 20 passages to a program that reads them with its own language model ([Search for AI Agents](Search_for_AI_Agents.md)). The same 795 questions as above, 395 and 400:

| The passage with the answer is in the first | 5 | 10 | 20 |
|---|---|---|---|
| 395 questions | 256 | 268 | 287 |
| 400 questions | 371 | 377 | 387 |
| 198 of the 395 | 120 | 125 | 134 |
| The same 198, with one rewrite each by a language model of middle size | 118 | 126 | 141 |

Adding the vectors (283 and 387 in the first 20) or taking at most 3, 5 or 8 passages of a document (276, 279, 286 and 367, 375, 380) did not find more, so the passages are ranked by words alone.

**Remembering.** 397 of the questions, every second one, were confirmed with their passage and remembered, which no real use does so completely. Then all were asked again with `hybrid` search, without a model:

| The answer holds the phrase | n | Before | After |
|---|---|---|---|
| Remembered questions, asked again in the same words | 397 | 327 | 387 |
| The other questions | 398 | 267 | 265 |

The first row shows that it works, not how much it helps: how often people ask again, and in how different words, was not measured. The second row is the price: remembered words shift the weight of words a little for everybody. In the first 20 passages the other questions lost none (317 before and after).

**Length.** Nearly half of the answers with 20 passages were longer than 30 kB, which the shell of an AI agent refused to show. So one answer now has at most 26 kB, and a second request gets the rest. Passages are cut at fixed places, mostly within a word; now their first and last sentence are completed when they are shown:

| The same 395 and 400 questions | Before | Now |
|---|---|---|
| Answers over 30 kB | 181 and 200 | 0 and 0 |
| Longest answer | 43 kB | 26.5 kB |
| Passage begins or ends between words | 44% and 40% | 100% and 100% |
| Passage begins or ends between sentences | 11% and 5% | 95% and 99% |
| Characters of a passage, on average | 786 and 794 | 900 and 924 |
| Phrase in the first answer | 287 and 387 | 279 and 385 |
| Phrase in all 20 passages | 287 and 387 | 287 and 387 |

**With a real model.** On 2026-12-28, before the change of length, one instance of a large model (`claude-opus-5-6`) wrote 48 questions about random places in 128 public documents (4,737 passages) without seeing the search. Four other instances answered 12 each by the instructions in [Search for AI Agents](Search_for_AI_Agents.md):

| Questions | n | Right | Answer in the passages of the first search |
|---|---|---|---|
| In the words of the document | 12 | 12 | 12 |
| In everyday words | 20 | 20 | 15 |
| Without an answer in the documents | 16 | 16 said so | |

Limits: with 48 questions the true share of errors can still be up to about 6%. The five answers that needed other wordings were all in famous English texts, which the model knows by heart, so this does not show how well it works with documents that it has never seen. Smaller models were not tested, and the questions were written by the same model that answered.

## The same questions on every way to search

`paths`, new after v1.12.0. Does what is handed over hold the sentence with the answer? Five long documents, one of them the Korean constitution, and 202 questions: 19 in the words of the document, 33 in everyday words, and 150 that are six words out of a random sentence. Built-in vectors, no language model: for the rows "model" a program in its place keeps what it was given to read.

| Way | Everyday words, v1.12.0 | Now | Same words, v1.12.0 | Now |
|---|---|---|---|---|
| No model, `keyword` / `semantic` / `hybrid` | 42% / 27% / 45% | the same | 95% / 100% / 100% | the same |
| A model, `keyword` / `semantic` / `hybrid` | 36% / 21% / 39% | 82% / 82% / 82% | 89% / 100% / 95% | 100% / 100% / 100% |
| A model, streamed | 39% | 82% | 95% | 100% |
| Passages for an agent, first 5 / first 20 | 52% / 79% | the same | 100% / 100% | the same |

Until v1.12.0 a model got five passages, chosen in another way than those for an agent, and so saw the answer less often than a program that asked for passages. Now both get the same ranking. The price: the model reads 15,600 instead of 2,800 characters on average, which takes longer and costs more with a paid one. `LLM_CONTEXT_TOKENS` limits it.

Read it with care: the 33 questions were written by the AI assistant that also made the change, before the first measurement, and five documents are few. With 30 documents the same questions gave 33% before and 61% after with `hybrid`. Whether a model then answers better was not measured.

### Vectors that know meaning

The same questions with Ollama 0.40.26 and `embeddinggemma`, a model for more than 100 languages:

| Way | Everyday words, v1.12.0 | Now |
|---|---|---|
| No model, `hybrid` | 45% | 64% |
| A model, `hybrid` or streamed | 42% | 100% |
| Passages for an agent, first 5 / first 20 | 52% / 79% | 88% / 97% |

And the 178 short documents, `hybrid` search, right document first:

| Questions | Built-in vectors | `embeddinggemma`, v1.12.0 | `embeddinggemma`, now | `nomic-embed-text`, now |
|---|---|---|---|---|
| 27 in other words, English | 48% | 48% | 93% | 70% |
| 77 in Korean | 92% | 92% | 94% | 92% |
| 41 in Korean with wrong spaces | 95% | 95% | 90% | 95% |
| The group of 43 | 86% | 86% | 98% | 93% |
| The group of 56 | 80% | 82% | 91% | 88% |
| The group of 77 | 75% | 77% | 94% | 88% |
| The group of 140 | 94% | 95% | 98% | 97% |

v1.12.0 gave the vectors of a model the small weight that fits the built-in ones, threw their hits away when they had few words of the question, and did not use them for passages at all. The new weights were chosen with these questions and another model (`all-MiniLM-L6-v2`), not with this one; from 0.3 to 0.6 the result hardly changed.

Two things to know. Questions that are a list of exact words can now lose the first place to a document about the same thing: that is the 90% with wrong spaces, two questions of 41. And a model that knows English only makes Korean worse: with the new weight, `nomic-embed-text` had the right document first in 71% instead of 92% of the 24 Korean questions in the group of 77. So `nomic-embed-text`, `mxbai-embed-large` and `all-minilm` no longer get that weight for questions in other scripts than Latin, and `embeddinggemma` is the default.

Repeat it with `EMBEDDING_PROVIDER=ollama python benchmarks/run.py paths` or `accuracy` on a computer with Ollama. Not measured: whether the answers of a language model get better.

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

The same run can take twice as long at another moment on this PC, so do not read much into the row "Upload, first 100 documents". In runs with 200 documents, taken in turns, the first uploads were faster now (18 ms, before 28 ms), and so were the last ones (35 ms, before 109 ms). These runs were made before the last two changes of v1.7.0. Measured on their own, the new `low_confidence` adds 1 to 6 ms per search with 1,000 documents, and leaving out hidden text adds about 0.07 s per million characters and 3 ms per PDF page to an upload.

**v1.9.0 against v1.8.0**, 1,000 documents as above, three runs each taken in turns, middle value:

| | v1.8.0 | v1.9.0 |
|---|---|---|
| `keyword` search | 28 ms | 16 ms |
| `semantic` search | 47 ms | 13 ms |
| `hybrid` search | 66 ms | 22 ms |
| First search after the uploads | 0.9 s | 1.2 s |
| Upload, first 100 documents | 40 ms | 25 ms |
| Upload, last 100 documents | 38 ms | 48 ms |
| Start with the stored documents | 1.0 s | 1.1 s |

The upload times differ more from run to run than between the versions.

**With real papers**, 12,806 passages, six runs each in turns: `keyword` 57 to 15 ms, `semantic` 84 to 19 ms, `hybrid` 100 to 30 ms. v1.9.0 lists for every word the passages that have it, so that a search does not read the others; these lists take about 15 MB of memory for this store. Building them after an upload takes 0.56 s instead of 0.43 s, so the first search after an upload is slower. Without NumPy the vectors are compared in pure Python: a `semantic` search with 12,800 passages takes about 0.2 s, against 0.6 s with 1.8.0.

**In v1.7.0 uploads get slower as a store grows**: with `PERSIST_PATH`, the whole store is written after each upload. Since v1.8.0 only the new document is written. One small file added to an index of 214 real documents (35 MB), middle value of 12 uploads: 44 ms and 0.03 MB written, with v1.7.0's way of saving 2,349 ms and 34.8 MB. With v1.9.0: 43 ms and 0.03 MB.

## Attacks

28 attacks against a real server, with a program in place of the language model that does what the attacker wants:

| Group | Attacks | Stopped by v1.6.5 | Stopped by v1.7.0 to v1.12.0 |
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

| Documents | Version | Right document first: `keyword` / `semantic` / `hybrid` | Search over HTTP, `hybrid` | Upload |
|---|---|---|---|---|
| 21 files in `docs/` | v1.8.0 | 85% / 46% / 76% | 37 ms | 170 ms |
| 21 files in `docs/` | v1.9.0 | 86% / 80% / 87% | 23 ms | 171 ms |
| 247 private files, 40 of them PDF | v1.8.0 | 87% / 43% / 82% | 135 ms | 189 ms |
| 247 private files, 40 of them PDF | v1.9.0 | 89% / 68% / 86% | 54 ms | 106 ms |

## Tests

1,853 passed, 0 failed, 35 skipped (they need PostgreSQL or optional packages).

## Older numbers

Earlier versions of this page had numbers without a way to repeat them. They were removed; the history of this file in Git has them.
