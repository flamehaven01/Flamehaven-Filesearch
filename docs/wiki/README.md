# Documentation Hub

Versioned documentation for `Flamehaven-Filesearch`.

## Core Guides

| Topic | Description |
|---|---|
| [API Reference](API_Reference.md) | REST endpoints, request and response schemas, auth expectations |
| [Architecture](Architecture.md) | System layers, ingestion flow, retrieval flow, storage layout |
| [Configuration](Configuration.md) | Environment variables, config fields, provider/backend options |
| [Document Parsing](Document_Parsing.md) | Supported formats and extraction behavior |
| [Hybrid Search](Hybrid_Search.md) | BM25, semantic retrieval, their fusion, KnowledgeAtom flow |
| [Search for AI Agents](Search_for_AI_Agents.md) | Passages for a program with its own language model, checked quotes, remembered questions |
| [Built-in vectors](Gravitas_DSP_Engine.md) | What they can do and what not |
| [Benchmarks](Benchmarks.md) | Accuracy, speed, attacks, and how to repeat them |
| [Security](../../SECURITY.md) | What is protected and what is not |
| [Framework Integrations](Framework_Integrations.md) | LangChain, LlamaIndex, Haystack, CrewAI adapters |
| [Production Deployment](Production_Deployment.md) | Docker and service deployment guidance |
| [Troubleshooting](Troubleshooting.md) | Common failures and remediation steps |

## Other

| Topic | Description |
|---|---|
| [Obsidian Light Mode](Obsidian_Light_Mode.md) | Markdown-first vault indexing, structure extraction, exact note resolution |
| [Release and Tagging](Release_and_Tagging.md) | Changelog discipline, release flow, and git tag policy |

## Notes

- Documentation in this folder should track unreleased code changes before a git tag is created.
- When a feature changes search behavior, update both the user-facing guide and `CHANGELOG.md`.
