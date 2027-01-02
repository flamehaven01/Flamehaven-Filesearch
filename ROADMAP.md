# Roadmap

What is done stands in [CHANGELOG.md](CHANGELOG.md). Open, the most useful first, without dates:

1. **Questions in other words than the document.** The built-in vectors compare spelling, so most of these questions fail on long documents ([measured](docs/wiki/Benchmarks.md#fifteen-kinds-of-text)). Today [your own synonyms](docs/wiki/Hybrid_Search.md#your-own-synonyms) help, or [an AI that asks again in other words](docs/wiki/Search_for_AI_Agents.md). The vectors of a model find far more of them ([measured](docs/wiki/Benchmarks.md#vectors-that-know-meaning) with a small English one). Next: measure models that know Korean, through Ollama.
2. **Passages for small models.** `POST /api/passages` was tested with one large model only. Open is how well a model that runs on a laptop picks the passage, or says that there is none, above all with documents that it has never seen.
3. **Known topic, missing answer.** `low_confidence` marks only half of these questions. `missing_words` says what the document does not mention, but not whether that matters.
4. **Pictures, sound and video.** Turn them into text with the place or the time, and search that. Today only text in images is read, with Tesseract.
5. **Kubernetes** Helm chart, once it is tested on a real cluster.
6. **More languages.** Word forms exist for English and Korean.
7. **Several servers with one index** without PostgreSQL.
