# Roadmap

What is done stands in [CHANGELOG.md](CHANGELOG.md). Open, without dates:

- **Uploads into large stores.** The whole store is written after each upload, so uploads get slower as it grows. Write only what changed.
- **Questions in other words than the document.** The built-in vectors compare spelling, so about half of such questions are answered. Ollama embeddings are the alternative today.
- **Known topic, missing answer.** `low_confidence` marks only half of these questions.
- **Python 3.8 to 3.10.** Several dependencies no longer fix security holes there. Decide when to drop them.
- **Kubernetes** Helm chart.
- **More languages.** Word forms exist for English and Korean.
- **Several servers with one index** without PostgreSQL.
