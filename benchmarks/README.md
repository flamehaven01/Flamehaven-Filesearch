# Benchmarks

One program measures, one file remembers.

```bash
python benchmarks/run.py accuracy     # does the right document come first?
python benchmarks/run.py paths        # is the answer in what each way to search gives?
python benchmarks/run.py speed        # upload and search times, 1,000 documents
python benchmarks/run.py dogfood      # a real server, used over HTTP with docs/
python benchmarks/run.py attacks      # 28 attacks against a real server
python benchmarks/run.py tests        # the whole test suite, file by file in parallel
python benchmarks/run.py show         # everything recorded so far
```

It needs `pip install -e ".[api]"`, for `tests` also `.[dev]`. No language model and no network are used.

| Option | For | Meaning |
|---|---|---|
| `--ref v1.10.0` | accuracy, paths, speed, dogfood, attacks | Measure that version with the same questions or attacks |
| `--note "text"` | all | Keep a remark with the result |
| `--misses` | accuracy, paths, dogfood | Print the questions that were answered wrongly |
| `--only NAME ...` | attacks | Run only these |
| `--sets first second` | accuracy | Leave out the other sets, see below |
| `--documents 5000` | speed | Size of the store |
| `FOLDER` | dogfood | Use your own documents. The record does not name the folder |

## The record

Every run adds one line of JSON to `history.jsonl`, also a plain `pytest`. Lines are only added, never changed. Each has the time, the kind of run, the commit, a fingerprint of the code (`code`, so that uncommitted states can be told apart), Python, NumPy, system, number of processors, and the `result`.

Lines of the kind `probe` are measurements of May 2026, converted from older files. The code version is unknown there.

Set `FLAMEHAVEN_BENCH_HISTORY` to write to another file, for example for throwaway runs.

Times vary: the same run can take twice as long at another moment. To compare two versions, run them in turns, three times each. Compare times only between lines of the same machine, and accuracy only between lines with the same `questions` fingerprint and the same `sets`.

## The attacks

`attacks.py` starts the API server with a small program in place of the language model that does what an attacker wants. Each attack uses only HTTP, so it also runs against older versions. `stopped` means that the attack did not reach its aim, `not made` that it could not be carried out. An attack that is stopped here can work in another form: when you change `guard.py`, try to get around it and add what you find.

Run it only against servers that you started for this purpose.

## The questions

`questions.json` holds short documents and questions with the file that answers them, in English and Korean: whole questions, keywords, other words for the same thing, typing errors, code, and questions that no document answers.

A set stops being a fair test as soon as somebody changes the search because of it. So each set has a state:

| Set | State |
|---|---|
| `first` | Used while the search was improved in December 2026: results are too good |
| `second` | Written before it was measured, then used to choose the word forms and the weight of the vectors |
| `third` | Written before these changes and not looked at while making them; afterwards used to choose how `low_confidence` is computed |
| `fourth` | Written before that and not used for it. Its Korean questions helped to choose the weight of long Korean words afterwards; the English ones are unused |
| `spacing` | The Korean questions of the other sets with nouns written together or apart, made by a program. Used to check that spacing does not matter |

Before the next change that is tuned on `fourth`, write another set.

`no_answer` questions are about something else than all documents. `near_miss` questions (only in `fourth`) are about the topic of a document that does not have the answer. `low_confidence` in the result is the share of answers with that mark, for `hybrid`; a useful mark is on few right and on most wrong answers.

`paths` has its own long documents and questions in `long/`: the constitution of the Republic of Korea, which as a law has no copyright, and four pages of this documentation as they were in v1.12.0. They stay as they are, so that the results can be compared. Its questions were used to build the one ranking of passages.

`dogfood` needs no prepared questions: it takes six words out of random sentences of the documents and looks whether the file comes back.
