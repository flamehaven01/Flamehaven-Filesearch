"""
LocalSearchMixin: local search, BM25/hybrid rerank, RAG prompt, provider search.
Extracted from core.py.
"""

import logging
import re
import textwrap
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, unquote

from ._retrieval import MEANING_WEIGHT, spread
from .engine.hybrid_search import BM25, _stem, score_fusion, unspaced
from .engine.lang_processor import COMMON_WORDS
from .engine.letters import SIGNS, plain
from .engine.quality_gate import (
    SearchQualityGate,
    SearchMetaLearner,
    missing_words,
    word_coverage,
)
from .engine.sections import asked_section, section_text, without_section_words
from .guard import AnswerFilter, build_prompt, hide_keys

logger = logging.getLogger(__name__)
_PROMPT_CHARS_PER_DOC = 1200
# The answer if documents were found by their names only, as with pictures
_NO_TEXT_FOUND = "No text could be read from the documents that were found."
# Hybrid search: the vectors are hashes of words and parts of words. With the same
# weight as BM25 they put the right document first less often than BM25 alone, see
# docs/wiki/Benchmarks.md
_VECTOR_WEIGHT = 0.3
VECTOR_HITS = 5
# More of them where they are only one half of the ranking
VECTOR_HITS_HYBRID = 20
_LEXICAL_TOKEN_RE = re.compile(r"[^\W_]+")


def _densest(found: List["re.Match[str]"], width: int) -> Tuple[int, int]:
    """Start and end of the first stretch with the most different words."""
    inside: Counter = Counter()
    best, span, first = 0, (0, 0), 0
    for match in found:
        inside[match.group()] += 1
        while (  # too long, or the same word stands nearer
            found[first].start() < match.end() - width
            or inside[found[first].group()] > 1
        ):
            inside[found[first].group()] -= 1
            first += 1
        different = sum(1 for count in inside.values() if count > 0)
        if different > best:
            best, span = different, (found[first].start(), match.end())
    return span


class LocalSearchMixin:
    """Mixin providing local search, BM25 rebuild, hybrid rerank, provider RAG."""

    def _get_doc_by_uri(
        self, store_name: str, uri: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        """Resolve a stable URI across main docs and chunk atoms."""
        if not uri:
            return None
        docs = (
            self._metadata_store.get_docs(store_name)
            if self._metadata_store
            else self._local_store_docs.get(store_name, [])
        )
        atom = (self._atom_store_docs.get(store_name) or {}).get(uri)
        if atom:
            return atom
        position = self._doc_positions.get(store_name, {}).get(uri, len(docs))
        if position < len(docs) and docs[position].get("uri") == uri:
            return docs[position]
        positions = {doc.get("uri"): i for i, doc in enumerate(docs)}
        self._doc_positions[store_name] = positions
        return docs[positions[uri]] if uri in positions else None

    def _refresh_bm25(self, store_name: str) -> None:
        if store_name not in self._bm25_indices or store_name in self._bm25_dirty:
            self._rebuild_bm25(store_name)

    def _rebuild_bm25(self, store_name: str) -> None:
        """Rebuild BM25 corpus from main docs + chunk atoms (lazy)."""
        docs = list(
            self._metadata_store.get_docs(store_name)
            if self._metadata_store
            else self._local_store_docs.get(store_name, [])
        )
        atoms = list((self._atom_store_docs.get(store_name) or {}).values())
        all_docs = docs + atoms
        known = self._bm25_counts.get(store_name, {})
        counts = {}
        for doc in all_docs:
            uri = doc.get("uri", "")
            seen_doc, terms = known.get(uri, (None, None))
            if seen_doc is not doc:
                terms = BM25.count_terms(self._build_bm25_corpus_text(doc))
            counts[uri] = (doc, terms)
        self._bm25_counts[store_name] = counts
        parts: Dict[str, List[Counter]] = defaultdict(list)
        asked: Dict[str, str] = defaultdict(str)  # remembered words of each document
        for uri, (doc, terms) in counts.items():
            if self._is_passage(uri):
                parts[self._canonical_uri(uri)].append(terms)
            for word in self._doc_metadata(doc).get("asked", []):
                asked[self._canonical_uri(uri)] += f" {word}"
        self._bm25_parts[store_name] = parts
        self._bm25_asked[store_name] = asked
        bm25 = BM25()
        bm25.fit_counts([counts[d.get("uri", "")][1] for d in all_docs])
        self._bm25_indices[store_name] = (bm25, [d.get("uri", "") for d in all_docs])
        self._bm25_dirty.discard(store_name)

    # ------------------------------------------------------------------
    # _run_hybrid_rerank helpers (P2)
    # ------------------------------------------------------------------

    def _word_importance(self, store_name: str) -> Callable[[str], float]:
        """How rare a word is in a store."""
        with self._index_lock:
            self._refresh_bm25(store_name)
            return self._bm25_indices[store_name][0].importance

    def _collect_bm25_ranked(
        self, store_name: str, query: str, bm25_top_k: int
    ) -> List[Dict[str, Any]]:
        """Return BM25-scored {id, score} list for the store."""
        bm25, uri_map = self._bm25_indices.get(store_name, (None, []))
        if not (bm25 and bm25.corpus_size):
            return []
        ranked = []
        for item in bm25.search(query, top_k=bm25_top_k):
            idx = item["id"]
            if idx < len(uri_map) and uri_map[idx]:
                uri = uri_map[idx]
                doc = self._get_doc_by_uri(store_name, uri)
                adjusted = float(item["score"])
                if doc:
                    adjusted += self._lexical_alignment_boost(doc, query)
                    adjusted += self._folder_topic_prior(doc, query)
                ranked.append({"id": uri, "score": adjusted})
        ranked.sort(key=lambda x: x["score"], reverse=True)
        return self._cluster_ranked_entries(store_name, ranked, max_per_cluster=2)

    def _resolve_fused_docs(
        self, store_name: str, fused: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Resolve fused URI list to full doc dicts via stable URI lookup."""
        results = []
        for item in fused:
            doc = self._get_doc_by_uri(store_name, item["id"])
            if doc:
                results.append(doc)
        return results

    def _doc_content(self, doc: Dict[str, Any]) -> str:
        return (doc.get("content") or "").strip()

    def _doc_title(self, doc: Dict[str, Any]) -> str:
        return str(doc.get("title") or "").strip()

    def _doc_metadata(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        metadata = doc.get("metadata") or {}
        return metadata if isinstance(metadata, dict) else {}

    def _doc_context(self, doc: Dict[str, Any]) -> str:
        return str(self._doc_metadata(doc).get("context") or "").strip()

    def _doc_headings(self, doc: Dict[str, Any]) -> List[str]:
        metadata = self._doc_metadata(doc)
        headings = metadata.get("headings") or []
        if not headings:
            obsidian = metadata.get("obsidian") or {}
            if isinstance(obsidian, dict):
                headings = obsidian.get("headings") or []
        return headings if isinstance(headings, list) else []

    def _doc_uri_path(self, doc: Dict[str, Any]) -> str:
        metadata = self._doc_metadata(doc)
        file_path = metadata.get("file_path")
        if isinstance(file_path, str) and file_path.strip():
            return file_path
        uri = str(doc.get("uri") or "")
        if not uri.startswith("local://"):
            return ""
        _, _, remainder = uri.partition("://")
        if "/" not in remainder:
            return ""
        _, _, encoded = remainder.partition("/")
        base = encoded.split("#", 1)[0]
        return unquote(base)

    def _document_cluster_key(self, doc: Optional[Dict[str, Any]]) -> str:
        if not doc:
            return ""
        metadata = self._doc_metadata(doc)
        parent_glyph = str(metadata.get("parent_glyph") or "").strip()
        if parent_glyph:
            return parent_glyph.lower()
        file_path = self._doc_uri_path(doc)
        if file_path:
            return file_path.lower()
        return self._canonical_uri(str(doc.get("uri") or "")).lower()

    def _canonical_uri(self, uri: str) -> str:
        """The uri of the document that a passage is from."""
        store, slash, path = uri.rpartition("/")  # a store can have a "#" in its name
        return f"{store}{slash}{path.split('#', 1)[0]}"

    def _is_passage(self, uri: str) -> bool:
        return self._canonical_uri(uri) != uri

    def _normalize_lookup_text(self, text: str) -> str:
        terms = self._query_terms(text)
        return " ".join(terms)

    def _query_terms(self, query: str) -> List[str]:
        seen = set()
        out: List[str] = []
        for term in _LEXICAL_TOKEN_RE.findall(plain(query or "")):
            if term and term not in seen:
                seen.add(term)
                out.append(term)
        return out

    def _lexical_token_hits(self, text: str, query_terms: List[str]) -> int:
        haystack = plain(text or "")
        return sum(1 for term in query_terms if term in haystack)

    def _match_phrase_prefix_score(self, text: str, query_terms: List[str]) -> float:
        if not text or not query_terms:
            return 0.0
        tokens = self._query_terms(text)
        if not tokens:
            return 0.0

        best = 0
        for idx in range(len(tokens)):
            matched = 0
            for q_idx, query_term in enumerate(query_terms):
                tok_idx = idx + q_idx
                if tok_idx >= len(tokens):
                    break
                if tokens[tok_idx].startswith(query_term):
                    matched += 1
                else:
                    break
            if matched > best:
                best = matched
            if best == len(query_terms):
                break
        return best / max(1, len(query_terms))

    def _folder_topic_prior(self, doc: Dict[str, Any], query: str) -> float:
        path_text = self._doc_uri_path(doc)
        if not path_text:
            return 0.0
        query_text = (query or "").strip().lower()
        query_terms = self._query_terms(query_text)
        if not query_terms:
            return 0.0

        folder_text = " ".join(part for part in Path(path_text).parts[:-1] if part)
        folder_hits = self._lexical_token_hits(folder_text, query_terms)
        boost = 0.12 * folder_hits
        if (
            query_text
            and self._normalize_lookup_text(folder_text).find(
                self._normalize_lookup_text(query_text)
            )
            != -1
        ):
            boost += 0.35
        return boost

    def _exact_file_match_score(self, doc: Dict[str, Any], query: str) -> float:
        query_text = (query or "").strip().lower()
        normalized_query = self._normalize_lookup_text(query_text)
        if not normalized_query or len(normalized_query) < 4:
            return 0.0

        metadata = self._doc_metadata(doc)
        obsidian = metadata.get("obsidian") or {}
        aliases = obsidian.get("aliases") if isinstance(obsidian, dict) else []
        title_parts = [self._doc_title(doc), Path(self._doc_uri_path(doc)).stem]
        if isinstance(aliases, list):
            title_parts.extend(str(alias) for alias in aliases)
        title_text = self._normalize_lookup_text(" ".join(title_parts))
        heading_text = self._normalize_lookup_text(" ".join(self._doc_headings(doc)))
        body_text = self._normalize_lookup_text(self._doc_content(doc)[:2000])
        query_terms = self._query_terms(query_text)

        score = 0.0
        if normalized_query in title_text:
            score = max(score, 5.0)
        if normalized_query in heading_text:
            score = max(score, 4.0)
        if normalized_query in body_text:
            score = max(score, 3.0)
        if (
            query_terms
            and title_text
            and all(term in title_text for term in query_terms)
        ):
            score = max(score, 4.5)
        if (
            query_terms
            and heading_text
            and all(term in heading_text for term in query_terms)
        ):
            score = max(score, 3.5)
        return score

    def _names_text(self, doc: Dict[str, Any]) -> str:
        """Lower-case title, path and aliases: a cheap test before exact scoring."""
        obsidian = self._doc_metadata(doc).get("obsidian") or {}
        aliases = obsidian.get("aliases") if isinstance(obsidian, dict) else []
        names = [self._doc_title(doc), self._doc_uri_path(doc)]
        if isinstance(aliases, list):
            names.extend(str(alias) for alias in aliases)
        return plain(" ".join(names))

    def _title_match_score(self, doc: Dict[str, Any], query: str) -> float:
        query_text = (query or "").strip().lower()
        normalized_query = self._normalize_lookup_text(query_text)
        if not normalized_query or len(normalized_query) < 4:
            return 0.0

        metadata = self._doc_metadata(doc)
        obsidian = metadata.get("obsidian") or {}
        aliases = obsidian.get("aliases") if isinstance(obsidian, dict) else []
        candidates = [self._doc_title(doc), Path(self._doc_uri_path(doc)).stem]
        if isinstance(aliases, list):
            candidates.extend(str(alias) for alias in aliases)

        query_terms = self._query_terms(query_text)
        best = 0.0
        for candidate in candidates:
            normalized_candidate = self._normalize_lookup_text(str(candidate))
            if not normalized_candidate:
                continue
            score = 0.0
            if normalized_candidate == normalized_query:
                score = max(score, 7.0)
            if normalized_query in normalized_candidate:
                score = max(score, 6.0)
            if query_terms and all(
                term in normalized_candidate for term in query_terms
            ):
                score = max(score, 5.2)
            score += 1.2 * self._match_phrase_prefix_score(
                normalized_candidate, query_terms
            )
            best = max(best, score)
        return best

    def _best_title_candidate(self, doc: Dict[str, Any]) -> str:
        metadata = self._doc_metadata(doc)
        obsidian = metadata.get("obsidian") or {}
        aliases = obsidian.get("aliases") if isinstance(obsidian, dict) else []
        candidates = [self._doc_title(doc), Path(self._doc_uri_path(doc)).stem]
        if isinstance(aliases, list):
            candidates.extend(str(alias) for alias in aliases)
        best = ""
        for candidate in candidates:
            normalized = self._normalize_lookup_text(str(candidate))
            if normalized and (not best or len(normalized) < len(best)):
                best = normalized
        return best

    def _title_arbitration_tuple(
        self, doc: Dict[str, Any], query: str
    ) -> Tuple[float, int, int, int, int, int]:
        query_text = (query or "").strip().lower()
        normalized_query = self._normalize_lookup_text(query_text)
        query_terms = self._query_terms(query_text)
        title_text = self._best_title_candidate(doc)
        heading_text = self._normalize_lookup_text(" ".join(self._doc_headings(doc)))

        exact_equal = int(bool(title_text and title_text == normalized_query))
        prefix_equal = int(
            bool(
                title_text
                and normalized_query
                and title_text.startswith(normalized_query)
            )
        )
        heading_prefix = int(
            bool(
                heading_text
                and normalized_query
                and (
                    heading_text == normalized_query
                    or heading_text.startswith(normalized_query)
                )
            )
        )
        extra_terms = 999
        length_gap = 999
        if title_text and normalized_query:
            title_terms = self._query_terms(title_text)
            title_term_set = set(title_terms)
            extra_terms = sum(1 for term in title_terms if term not in set(query_terms))
            if not title_term_set.issuperset(query_terms):
                extra_terms += 10
            length_gap = max(0, len(title_text) - len(normalized_query))

        file_name = self._doc_title(doc).lower()
        suffix_noise = 0
        if file_name.endswith(".md") or file_name.endswith(".txt"):
            stem = Path(file_name).stem
            suffix_noise = max(0, len(self._query_terms(stem)) - len(query_terms))

        return (
            round(self._title_match_score(doc, query), 4),
            exact_equal,
            prefix_equal,
            heading_prefix,
            -extra_terms,
            -(length_gap + suffix_noise),
        )

    def _exact_note_resolution(
        self,
        docs: List[Dict[str, Any]],
        query: str,
        *,
        max_per_cluster: int = 2,
    ) -> Optional[Tuple[List[Dict[str, Any]], float]]:
        if not docs:
            return None

        cluster_scores: Dict[str, float] = {}
        cluster_arbitration: Dict[str, Tuple[float, int, int, int, int, int]] = {}
        cluster_docs: Dict[str, List[Dict[str, Any]]] = {}
        first_term = (self._query_terms(query) or [""])[0]
        for doc in docs:
            if first_term not in self._names_text(doc):
                continue  # its title match score is 0
            cluster = self._document_cluster_key(doc)
            if not cluster:
                continue
            score = self._title_match_score(doc, query)
            if score <= 0:
                continue
            cluster_scores[cluster] = max(cluster_scores.get(cluster, 0.0), score)
            arbitration = self._title_arbitration_tuple(doc, query)
            if (
                cluster not in cluster_arbitration
                or arbitration > cluster_arbitration[cluster]
            ):
                cluster_arbitration[cluster] = arbitration
            cluster_docs.setdefault(cluster, []).append(doc)

        if not cluster_scores:
            return None

        ranked = sorted(
            cluster_scores.items(),
            key=lambda item: (
                item[1],
                cluster_arbitration.get(item[0], (0.0, 0, 0, 0, -999, -999)),
            ),
            reverse=True,
        )
        best_cluster, best_score = ranked[0]
        second_score = ranked[1][1] if len(ranked) > 1 else 0.0
        best_arb = cluster_arbitration.get(best_cluster, (0.0, 0, 0, 0, -999, -999))
        second_arb = (
            cluster_arbitration.get(ranked[1][0], (0.0, 0, 0, 0, -999, -999))
            if len(ranked) > 1
            else None
        )

        if best_score < 5.2:
            return None
        if second_score and best_score < 6.0 and (best_score - second_score) < 0.55:
            if second_arb is not None and best_arb <= second_arb:
                return None
            if second_arb is not None:
                extra_margin = best_arb[1:] > second_arb[1:] and (
                    best_arb[4] - second_arb[4] >= 1 or best_arb[5] - second_arb[5] >= 8
                )
                if not extra_margin:
                    return None

        selected = self._dedupe_doc_clusters(
            cluster_docs.get(best_cluster, []),
            max_per_cluster=max_per_cluster,
        )[:max_per_cluster]
        if not selected:
            return None

        confidence = 0.92 if best_score >= 7.0 else 0.88 if best_score >= 6.0 else 0.84
        return selected, confidence

    def _cluster_ranked_entries(
        self,
        store_name: str,
        ranked: List[Dict[str, Any]],
        *,
        max_per_cluster: int = 2,
    ) -> List[Dict[str, Any]]:
        counts: Dict[str, int] = {}
        out: List[Dict[str, Any]] = []
        for item in ranked:
            doc = self._get_doc_by_uri(store_name, item.get("id"))
            cluster = self._document_cluster_key(doc) or self._canonical_uri(
                str(item.get("id") or "")
            )
            if counts.get(cluster, 0) >= max_per_cluster:
                continue
            counts[cluster] = counts.get(cluster, 0) + 1
            out.append(item)
        return out

    def _dedupe_doc_clusters(
        self,
        docs: List[Dict[str, Any]],
        *,
        max_per_cluster: int = 2,
    ) -> List[Dict[str, Any]]:
        kept: Dict[str, List[str]] = {}
        out: List[Dict[str, Any]] = []
        for doc in docs:
            texts = kept.setdefault(self._document_cluster_key(doc), [])
            # The only passage of a short document is the document again
            text = self._doc_content(doc)
            if len(texts) >= max_per_cluster or text in texts:
                continue
            texts.append(text)
            out.append(doc)
        return out

    def _apply_exact_file_post_filter(
        self, docs: List[Dict[str, Any]], query: str
    ) -> List[Dict[str, Any]]:
        if not docs:
            return docs
        scored = [(doc, self._exact_file_match_score(doc, query)) for doc in docs]
        best = max(score for _, score in scored)
        if best < 3.0:
            return docs
        winning_clusters = {
            self._document_cluster_key(doc)
            for doc, score in scored
            if score >= best and score >= 3.0
        }
        filtered = [
            doc for doc in docs if self._document_cluster_key(doc) in winning_clusters
        ]
        return filtered or docs

    def _lexical_backstop_docs(
        self,
        store_name: str,
        query: str,
        docs: List[Dict[str, Any]],
        *,
        limit: int,
    ) -> List[Dict[str, Any]]:
        ranked_docs: List[Dict[str, Any]] = []
        self._refresh_bm25(store_name)
        for item in self._collect_bm25_ranked(store_name, query, max(limit * 2, 5)):
            doc = self._get_doc_by_uri(store_name, item.get("id"))
            if doc:
                ranked_docs.append(doc)

        scored: List[Tuple[float, Dict[str, Any]]] = []
        query_terms = self._query_terms(query)
        for doc in docs:
            names = plain(" ".join([self._names_text(doc), *self._doc_headings(doc)]))
            start = plain(self._doc_content(doc)[:2000])
            if not any(term in names for term in query_terms) and not all(
                term in start for term in query_terms
            ):
                continue  # all scores below are 0
            prefix_score = max(
                self._match_phrase_prefix_score(self._doc_title(doc), query_terms),
                self._match_phrase_prefix_score(
                    " ".join(self._doc_headings(doc)), query_terms
                ),
            )
            exact_score = self._exact_file_match_score(doc, query)
            score = exact_score + prefix_score + self._folder_topic_prior(doc, query)
            if score > 0:
                scored.append((score, doc))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        direct_docs = [doc for _, doc in scored]
        combined = self._dedupe_doc_clusters(
            self._apply_exact_file_post_filter(ranked_docs + direct_docs, query),
            max_per_cluster=1,
        )
        return combined[:limit]

    def _lexical_alignment_boost(self, doc: Dict[str, Any], query: str) -> float:
        query_text = (query or "").strip().lower()
        if not query_text:
            return 0.0
        query_terms = self._query_terms(query_text)
        if not query_terms:
            return 0.0

        title = self._doc_title(doc)
        headings = self._doc_headings(doc)
        heading_text = " | ".join(headings)
        metadata = self._doc_metadata(doc)
        obsidian = metadata.get("obsidian") or {}
        tags = obsidian.get("tags") if isinstance(obsidian, dict) else []
        links = obsidian.get("wikilinks") if isinstance(obsidian, dict) else []

        boost = 0.0
        title_lower = title.lower()
        heading_lower = heading_text.lower()
        if query_text in title_lower:
            boost += 4.0
        if query_text in heading_lower:
            boost += 2.5

        boost += 0.75 * self._lexical_token_hits(title, query_terms)
        boost += 0.35 * self._lexical_token_hits(heading_text, query_terms)
        if isinstance(tags, list):
            boost += 0.2 * self._lexical_token_hits(
                " ".join(map(str, tags)), query_terms
            )
        if isinstance(links, list):
            boost += 0.15 * self._lexical_token_hits(
                " ".join(map(str, links)), query_terms
            )
        return boost

    def _build_bm25_corpus_text(self, doc: Dict[str, Any]) -> str:
        title = self._doc_title(doc)
        headings = self._doc_headings(doc)
        metadata = self._doc_metadata(doc)
        obsidian = metadata.get("obsidian") or {}
        tags = obsidian.get("tags") if isinstance(obsidian, dict) else []
        links = obsidian.get("wikilinks") if isinstance(obsidian, dict) else []
        aliases = obsidian.get("aliases") if isinstance(obsidian, dict) else []

        parts: List[str] = []
        if title:
            parts.extend([title, title, title])
        if headings:
            heading_text = " | ".join(str(h) for h in headings if str(h).strip())
            if heading_text:
                parts.extend([heading_text, heading_text])
        if isinstance(aliases, list) and aliases:
            parts.append(" ".join(str(a) for a in aliases if str(a).strip()))
        if isinstance(tags, list) and tags:
            parts.append(" ".join(str(t) for t in tags if str(t).strip()))
        if isinstance(links, list) and links:
            parts.append(" ".join(str(link) for link in links if str(link).strip()))
        # Words of questions that this passage was confirmed to answer
        parts.append(" ".join(metadata.get("asked", [])))
        contextual = self._contextual_doc_text(doc, include_context=False)
        if contextual:
            parts.append(contextual)
        return "\n".join(part for part in parts if part).strip()

    def _resolve_semantic_docs(
        self,
        store_name: str,
        semantic_results: List,
        *,
        limit: Optional[int] = None,
        query: str = "",
    ) -> List[Dict[str, Any]]:
        """Resolve semantic hits from ChronosGrid to stored docs/atoms."""
        resolved: List[Dict[str, Any]] = []
        max_items = limit if limit is not None else len(semantic_results)
        ranked_entries = self._collect_sem_ranked(store_name, semantic_results, query)
        for entry in ranked_entries[:max_items]:
            uri = entry.get("id")
            doc = self._get_doc_by_uri(store_name, uri) if uri else None
            if doc and doc not in resolved:
                resolved.append(doc)
        return self._dedupe_doc_clusters(resolved, max_per_cluster=2)

    def _collect_sem_ranked(
        self, store_name: str, semantic_results: List, query: str = ""
    ) -> List[Dict[str, Any]]:
        """Return semantic-scored {id, score} list from ChronosGrid results."""
        ranked = []
        for entry in semantic_results or []:
            if not (isinstance(entry, tuple) and entry):
                continue
            essence = entry[0]
            if not isinstance(essence, dict):
                continue
            uri = essence.get("uri", "")
            if not uri:
                fp = essence.get("file_path")
                if fp:
                    uri = f"local://{store_name}/{quote(str(Path(fp).resolve()), safe='')}"
            if not uri:
                continue
            adjusted = float(entry[1]) if len(entry) >= 2 else 0.0
            doc = self._get_doc_by_uri(store_name, uri)
            if doc:
                adjusted += 0.06 * self._lexical_alignment_boost(doc, query)
                adjusted += self._folder_topic_prior(doc, query)
            ranked.append({"id": uri, "score": adjusted})
        ranked.sort(key=lambda x: x["score"], reverse=True)
        return self._cluster_ranked_entries(store_name, ranked, max_per_cluster=2)

    def _without_keys(self, store_name: str, doc: Dict[str, Any]) -> Dict[str, Any]:
        """The document or passage as it may leave the server: without access keys."""
        uri = self._canonical_uri(str(doc.get("uri") or ""))
        whole = (self._get_doc_by_uri(store_name, uri) or doc).get("content") or ""
        content = doc.get("content") or ""
        shown = {
            **doc,
            "content": hide_keys(content, "" if content is whole else whole),
        }
        metadata = self._doc_metadata(doc)
        texts = {k: metadata[k] for k in ("context", "vision_text") if metadata.get(k)}
        if texts:
            texts = {k: hide_keys(str(text), whole) for k, text in texts.items()}
            shown["metadata"] = {**metadata, **texts}
        return shown

    def _hits_without_keys(self, store_name: str, hits: List) -> List:
        """The vector hits of an answer; those of notes and pictures have text."""
        return [
            (
                self._without_keys(
                    store_name, {"uri": essence.get("uri"), "metadata": essence}
                )["metadata"],
                score,
            )
            for essence, score in hits
        ]

    def _contextual_doc_text(
        self,
        doc: Dict[str, Any],
        *,
        include_context: bool = False,
        max_chars: Optional[int] = None,
    ) -> str:
        """Render a doc/atom with optional contextual metadata for answer synthesis."""
        parts: List[str] = []
        headings = self._doc_headings(doc)
        if headings:
            parts.append(f"[Headings] {' > '.join(headings)}")
        context = self._doc_context(doc)
        content = self._doc_content(doc)
        if include_context and context:
            parts.append(f"[Context]\n{context}")
        if content:
            label = "[Passage]\n" if parts else ""
            parts.append(f"{label}{content}" if label else content)
        text = "\n\n".join(p for p in parts if p).strip()
        if max_chars is not None and len(text) > max_chars:
            return text[:max_chars].rstrip()
        return text

    def _build_semantic_excerpt(
        self, doc: Dict[str, Any], query: str, width: int = 300
    ) -> str:
        """Return an answer snippet that includes retrieved chunk context when available."""
        return self._in_context(doc, query, self._excerpt(doc, query, width))

    def _excerpt(self, doc: Dict[str, Any], query: str, width: int = 300) -> str:
        """The part of a document or passage that answers best to the query."""
        content = self._doc_content(doc)
        return self._build_snippet(content, query, width) or textwrap.shorten(
            " ".join(content.replace("\n", " ").split()),
            width=width,
            placeholder="...",
        )

    def _in_context(self, doc: Dict[str, Any], query: str, main: str) -> str:
        """The excerpt after its headings and what stands around it."""
        headings = self._doc_headings(doc)
        heading_label = f"[{' > '.join(headings)}]" if headings else ""
        context = self._doc_context(doc)
        context_snippet = ""
        if context:
            context_snippet = self._build_snippet(context, query) or textwrap.shorten(
                " ".join(context.replace("\n", " ").split()),
                width=140,
                placeholder="...",
            )

        parts = [part for part in [heading_label, context_snippet, main] if part]
        return " ".join(parts).strip()

    def _run_hybrid_rerank(
        self,
        store_name: str,
        query: str,
        semantic_results: List,
        by_meaning: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        BM25 + ChronosGrid semantic -> one ranking -> resolved docs.

        Args:
            by_meaning: The vectors are from a model that knows what words mean.
        """
        self._refresh_bm25(store_name)

        # alpha->0 (keyword-dominant): expand BM25 pool; alpha->1: contract it.
        alpha = (getattr(self, "_meta_alpha", {})).get(store_name, 0.5)
        bm25_multiplier = max(0.5, 1.5 - alpha)  # alpha=0.2->1.3x, 0.5->1.0x, 0.8->0.7x
        bm25_top_k = max(1, int(self.config.max_sources * 2 * bm25_multiplier))

        bm25_ranked = self._collect_bm25_ranked(store_name, query, bm25_top_k)
        sem_ranked = self._collect_sem_ranked(store_name, semantic_results, query)

        weights = [1.0, _VECTOR_WEIGHT]
        if by_meaning:
            sem_ranked = spread(sem_ranked)
            words = self._weight_of_words(store_name, query, bm25_ranked)
            weights = [words, MEANING_WEIGHT]
        fused = score_fusion(
            [bm25_ranked, sem_ranked], weights, self.config.max_sources
        )
        fused = self._cluster_ranked_entries(store_name, fused, max_per_cluster=2)

        resolved = self._resolve_fused_docs(store_name, fused)
        resolved = self._apply_exact_file_post_filter(resolved, query)
        return self._dedupe_doc_clusters(resolved, max_per_cluster=2)

    def _confidence(
        self, store_name: str, docs: List[Dict[str, Any]], query: str, original: str
    ) -> float:
        """How much of the question the best part of the first document covers.

        `query` is corrected and may have synonyms added, `original` is as typed.
        """
        if not docs:
            return 0.0
        self._refresh_bm25(store_name)
        uri = self._canonical_uri(docs[0]["uri"])
        counts = self._bm25_counts[store_name]
        parts = self._bm25_parts[store_name].get(uri, [])
        if not parts and uri in counts:
            parts = [counts[uri][1]]
        index, _ = self._bm25_indices[store_name]
        return max(word_coverage(q, parts, index) for q in (query, original))

    def _add_missing_words(
        self, store_name: str, result: Dict[str, Any], query: str, refined: str
    ) -> Dict[str, Any]:
        """Tell which words of the question the first document does not have."""
        if not result.get("sources"):
            return result
        self._refresh_bm25(store_name)
        uri = self._canonical_uri(result["sources"][0]["uri"])
        _, terms = self._bm25_counts[store_name].get(uri, (None, ()))
        found = set(terms).union(*self._bm25_parts[store_name].get(uri, ()))
        doc = self._get_doc_by_uri(store_name, uri) or {}
        text = f"{self._doc_title(doc)} {self._doc_content(doc)}"
        text += self._bm25_asked[store_name].get(uri, "")
        searched = BM25.count_terms(refined)
        result["missing_words"] = missing_words(query, searched, found, text)
        return result

    def _keyword_ranked_docs(self, store_name: str, query: str) -> List[Dict[str, Any]]:
        """Best passage of each document that has words of the query, best first."""
        self._refresh_bm25(store_name)
        # a long document can fill many of the first places with its passages
        ranked = self._collect_bm25_ranked(
            store_name, query, self.config.max_sources * 10
        )
        return self._dedupe_doc_clusters(
            self._resolve_fused_docs(store_name, ranked), max_per_cluster=1
        )[: self.config.max_sources]

    # ------------------------------------------------------------------
    # _local_search helpers (P4)
    # ------------------------------------------------------------------

    def _forge_augment_sources(
        self,
        sources: List[Dict[str, Any]],
        docs: List[Dict[str, Any]],
        query: str,
    ) -> List[Dict[str, Any]]:
        """Append keyword-matched docs to FORGE sources up to max_sources."""
        seen_uris = {s["uri"] for s in sources}
        for doc in docs:
            if len(sources) >= self.config.max_sources:
                break
            if doc["uri"] not in seen_uris and self._build_snippet(
                doc.get("content", ""), query
            ):
                sources.append({"title": doc["title"], "uri": doc["uri"]})
                seen_uris.add(doc["uri"])
        return sources

    def _local_search(
        self,
        store_name: str,
        query: str,
        max_tokens: int,
        temperature: float,
        model: str,
        intent_info: Optional[Any] = None,
        search_mode: str = "keyword",
        semantic_results: Optional[List] = None,
        vector_backend: Optional[str] = None,
        by_meaning: bool = False,
    ) -> Dict[str, Any]:
        """Keyword / hybrid / semantic local fallback search."""
        semantic_results = self._hits_without_keys(store_name, semantic_results or [])
        docs = (
            self._metadata_store.get_docs(store_name)
            if self._metadata_store
            else self._local_store_docs.get(store_name, [])
        )

        passages: List[Dict[str, Any]] = []  # of the answer, filled by _quote
        base = {
            "model": f"local-fallback:{model}",
            "query": query,
            "store": store_name,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "search_mode": search_mode,
            "vector_backend": vector_backend,
            "passages": passages,
            "refined_query": intent_info.refined_query if intent_info else None,
            "corrections": intent_info.correction_suggestions if intent_info else None,
            "search_intent": {
                "keywords": intent_info.keywords if intent_info else [],
                "file_extensions": intent_info.file_extensions if intent_info else [],
                "filters": intent_info.metadata_filters if intent_info else {},
            },
        }

        if not docs:
            result = {
                "status": "success",
                "answer": "No documents indexed yet.",
                "sources": [],
                **base,
            }
            if search_mode in ["semantic", "hybrid", "multimodal"]:
                result["semantic_results"] = semantic_results or []
            return result

        quality_gate: SearchQualityGate = getattr(
            self, "_quality_gate", SearchQualityGate()
        )
        meta_learner: SearchMetaLearner = getattr(
            self, "_meta_learner", SearchMetaLearner()
        )
        # Use original (pre-expansion) query for exact-note detection so that
        # P6 synonym expansion doesn't dilute the title-match score below threshold.
        exact_note_query = intent_info.original_query if intent_info else query
        exact_note = self._exact_note_resolution(
            docs,
            exact_note_query,
            max_per_cluster=self.config.max_sources,
        )

        if search_mode == "semantic" and exact_note:
            exact_docs, exact_confidence = exact_note
            sources = [
                {"title": d["title"], "uri": d["uri"]}
                for d in exact_docs[: self.config.max_sources]
            ]
            answer = (
                self._quote(store_name, exact_docs, query, passages) or _NO_TEXT_FOUND
            )
            meta_learner.record(store_name, search_mode, exact_confidence)
            self._run_meta_adapt(store_name, meta_learner)
            result = {
                "status": "success",
                "answer": answer,
                "sources": sources,
                "search_confidence": exact_confidence,
                "confidence_method": "word_coverage",
                "exact_note_match": True,
                **base,
            }
            result["semantic_results"] = semantic_results or []
            return result

        # Hybrid: BM25 + semantic with quality gate
        if search_mode == "hybrid" and semantic_results:
            if exact_note:
                fused_docs, confidence = exact_note
            else:
                fused_docs = self._run_hybrid_rerank(
                    store_name, query, semantic_results, by_meaning=by_meaning
                )
                confidence = self._confidence(
                    store_name, fused_docs, query, exact_note_query
                )
            verdict = quality_gate.evaluate(confidence)
            # Few words in common is what a hit by meaning looks like: keep it
            backstop_docs = (
                self._lexical_backstop_docs(
                    store_name, query, docs, limit=self.config.max_sources
                )
                if verdict == "INHIBIT" and not by_meaning
                else []
            )

            if fused_docs:
                answer_docs = fused_docs
                sources_docs = fused_docs[: self.config.max_sources]
                if backstop_docs:
                    answer_docs = backstop_docs
                    sources_docs = backstop_docs[: self.config.max_sources]
                    confidence = self._confidence(
                        store_name, backstop_docs, query, exact_note_query
                    )
                    verdict = quality_gate.evaluate(confidence)
                sources = [{"title": d["title"], "uri": d["uri"]} for d in sources_docs]
                if verdict == "FORGE":
                    sources = self._forge_augment_sources(sources, docs, query)

                answer = (
                    self._quote(store_name, answer_docs, query, passages)
                    or _NO_TEXT_FOUND
                )
                meta_learner.record(store_name, search_mode, confidence)
                self._run_meta_adapt(store_name, meta_learner)

                result = {
                    "status": "success",
                    "answer": answer,
                    "sources": sources,
                    "search_confidence": confidence,
                    "confidence_method": "word_coverage",
                    "semantic_results": semantic_results[:VECTOR_HITS],
                    **base,
                }
                if exact_note:
                    result["exact_note_match"] = True
                if verdict == "INHIBIT":
                    result["low_confidence"] = True
                return result

        by_vector = search_mode in ("semantic", "multimodal") and semantic_results
        # (source, the document or its passage to quote)
        matches: List[Tuple[Dict, Dict]] = []
        if not by_vector:
            # Whole words, ranked; then parts of words to fill up
            for passage in self._keyword_ranked_docs(store_name, query):
                uri = self._canonical_uri(passage["uri"])
                doc = self._get_doc_by_uri(store_name, uri) or passage
                matches.append((doc, passage))
            found = {doc["uri"] for doc, _ in matches}
            for doc in docs:
                if len(matches) >= self.config.max_sources:
                    break
                if doc["uri"] not in found and self._build_snippet(
                    doc["content"], query
                ):
                    matches.append((doc, doc))

        if by_vector:
            answer, sources = self._fallback_sources(
                store_name, query, search_mode, semantic_results, passages
            )
        elif not matches:
            backstop_docs = self._lexical_backstop_docs(
                store_name,
                query,
                docs,
                limit=self.config.max_sources,
            )
            if backstop_docs:
                if exact_note:
                    backstop_docs = exact_note[0]
                answer = (
                    self._quote(store_name, backstop_docs, query, passages)
                    or _NO_TEXT_FOUND
                )
                sources = [
                    {"title": doc["title"], "uri": doc["uri"]}
                    for doc in backstop_docs[: self.config.max_sources]
                ]
            else:
                answer, sources = self._fallback_sources(
                    store_name, query, search_mode, semantic_results, passages
                )
        else:
            sources = [
                {"title": doc["title"], "uri": doc["uri"]}
                for doc, _ in matches[: self.config.max_sources]
            ]
            found_passages = [passage for _, passage in matches]
            answer = (
                self._quote(store_name, found_passages, query, passages)
                or _NO_TEXT_FOUND
            )

        first = self._canonical_uri(sources[0]["uri"]) if sources else ""
        exact_first = bool(
            exact_note and first == self._canonical_uri(exact_note[0][0]["uri"])
        )
        confidence_method = "word_coverage"
        if search_mode == "multimodal" and semantic_results:
            # The question is mostly a picture: similarity of the best hit
            confidence = max(0.0, min(1.0, float(semantic_results[0][1])))
            confidence_method = "vector_similarity"
        elif exact_note and exact_first:
            confidence = exact_note[1]
        else:
            confidence = self._confidence(store_name, sources, query, exact_note_query)
        unsure = quality_gate.evaluate(confidence) == "INHIBIT"
        meta_learner.record(store_name, search_mode, confidence)
        self._run_meta_adapt(store_name, meta_learner)

        result = {
            "status": "success",
            "answer": answer,
            "sources": sources,
            "search_confidence": confidence,
            "confidence_method": confidence_method,
            **base,
        }
        if exact_first:
            result["exact_note_match"] = True
        if unsure and confidence_method == "word_coverage":
            result["low_confidence"] = True
        if search_mode in ["semantic", "hybrid", "multimodal"]:
            result["semantic_results"] = semantic_results or []
        return result

    def _run_meta_adapt(
        self, store_name: str, meta_learner: "SearchMetaLearner"
    ) -> None:
        """Apply MetaLearner alpha recommendation when adaptation cycle triggers."""
        if not meta_learner.should_adapt():
            return
        if not hasattr(self, "_meta_alpha"):
            self._meta_alpha: Dict[str, float] = {}
        current = self._meta_alpha.get(store_name, 0.5)
        new_alpha = meta_learner.recommend_alpha(store_name, current)
        if new_alpha != current:
            self._meta_alpha[store_name] = new_alpha
            logger.info(
                "[QualityGate] store=%s alpha %.3f -> %.3f trend=%s",
                store_name,
                current,
                new_alpha,
                meta_learner.store_trend(store_name),
            )

    # ------------------------------------------------------------------
    # _fallback_sources helpers (P3)
    # ------------------------------------------------------------------

    def _resolve_semantic_sources(
        self,
        store_name: str,
        query: str,
        search_mode: str,
        semantic_results: List,
        passages: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
        """Resolve semantic hits to (answer, sources) or None if no docs found."""
        resolved = self._resolve_semantic_docs(
            store_name,
            semantic_results,
            limit=self.config.max_sources * 2,
            query=query,
        )
        resolved = self._apply_exact_file_post_filter(resolved, query)
        resolved = self._dedupe_doc_clusters(resolved, max_per_cluster=2)
        if not resolved:
            return None
        answer = self._quote(store_name, resolved, query, passages) or _NO_TEXT_FOUND
        sources = [
            {"title": d["title"], "uri": d["uri"]}
            for d in resolved[: self.config.max_sources]
        ]
        return answer, sources

    def _fallback_sources(
        self,
        store_name: str,
        query: str,
        search_mode: str,
        semantic_results: Optional[List],
        passages: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """Produce sources/answer from the vector hits, if there are any."""
        if search_mode in ("semantic", "multimodal") and semantic_results:
            resolved = self._resolve_semantic_sources(
                store_name, query, search_mode, semantic_results, passages
            )
            if resolved:
                return resolved
        return "No matching content found in stored files.", []

    def _build_snippet(self, content: str, query: str, width: int = 300) -> str:
        """
        Return the part of content that answers best to the query, or "".

        That is where the full query stands, else where most of its words (longer
        than 3 letters, or 1 in Korean) stand close together.
        """
        haystack = plain(content)
        needle = plain(query)
        first = haystack.find(needle) if needle else -1
        last = first + len(needle)
        if first == -1:
            words = [
                word
                for word in self._query_terms(query)
                if len(word) > (1 if unspaced(word) else 3)
            ]
            # Chinese and Japanese have no spaces: a part of the question is enough
            for signs in map(plain, SIGNS.findall(query)):
                words += [signs[i : i + 2] for i in range(len(signs) - 1)]
            # The stem also finds other forms of the word
            stems = [(_stem(word), word) for word in words]
            parts = {stem if word.startswith(stem) else word for stem, word in stems}
            pattern = "|".join(sorted(parts - {""}, key=len, reverse=True))
            found = list(re.finditer(pattern, haystack)) if pattern else []
            if not found:
                return ""
            first, last = _densest(found, width)
        if len(content) <= width:
            return " ".join(content.split())
        room = max(width - (last - first), 0) // 2
        start = max(min(first - room, len(content) - width), 0)
        end = min(start + width, len(content))
        # Leave out the halves of words at both ends
        if start and not content[start - 1].isspace():
            space = re.search(r"\s", content[start:first])
            start = start + space.end() if space else first
        if end < len(content) and not content[end].isspace():
            space = re.search(r"\s\S*$", content[last:end])
            end = last + space.start() if space else end
        snippet = " ".join(content[start:end].split())
        return snippet + ("..." if end < len(content) else "")

    def _asked_section(self, store_name: str, doc: Dict[str, Any], query: str) -> str:
        """The section of the paper the query asks for, if it asks for nothing else."""
        section = asked_section(query)
        if not section:
            return ""
        uri = self._canonical_uri(str(doc.get("uri") or ""))
        whole = self._get_doc_by_uri(store_name, uri) or doc
        text = self._doc_content(whole)
        # The title stands in the file name or on the first lines
        names = plain(f"{self._doc_title(whole)} {text[:600]}")
        rest = self._query_terms(without_section_words(query))
        if any(_stem(w) not in names for w in rest if w not in COMMON_WORDS):
            return ""
        return section_text(text, section)

    def _quote(
        self,
        store_name: str,
        docs: List[Dict[str, Any]],
        query: str,
        passages: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """The answer without a language model: the first passage and parts of more.

        Args:
            passages: Gets each part with the document that it is from.
        """
        quoted = [self._without_keys(store_name, doc) for doc in docs[:5]]
        excerpts = [
            self._excerpt(doc, query, width=300 if rank else 800)
            for rank, doc in enumerate(quoted)
        ]
        section = self._asked_section(store_name, docs[0], query) if docs else ""
        if section:
            section = hide_keys(section)
            excerpts[0] = textwrap.shorten(section, width=800, placeholder="...")
        elif docs:
            # The first document often has the answer in another passage
            other = self._further_passage(store_name, docs, query)
            if other:
                other = self._without_keys(store_name, other)
                quoted.insert(1, other)
                excerpts.insert(1, self._excerpt(other, query))
        answer = []
        for i, (doc, text) in enumerate(list(zip(quoted, excerpts))[:5]):
            whole_section = section and not i
            answer.append(text if whole_section else self._in_context(doc, query, text))
            if passages is not None and text:
                passages.append(self._passage_source(store_name, doc, text))
        return "\n\n".join(part for part in answer if part)

    def _passage_source(
        self, store_name: str, passage: Dict[str, Any], text: str
    ) -> Dict[str, Any]:
        """A part of the answer with the document that it is from."""
        uri = self._canonical_uri(str(passage.get("uri") or ""))
        whole = self._get_doc_by_uri(store_name, uri) or passage
        source = {"title": self._doc_title(whole), "uri": uri, "text": text}
        headings = self._doc_headings(passage)
        return {**source, "headings": headings} if headings else source

    def _further_passage(
        self, store_name: str, docs: List[Dict[str, Any]], query: str
    ) -> Optional[Dict[str, Any]]:
        """The next best passage, by words, of the first document: one not quoted."""
        self._refresh_bm25(store_name)
        index, uris = self._bm25_indices[store_name]
        first = self._canonical_uri(str(docs[0].get("uri") or ""))
        if not self._bm25_parts[store_name].get(first):
            return None  # a short document has no passages
        prefix = first + "#"
        quoted = {self._doc_content(doc) for doc in docs[:5]}
        own = [i for i, uri in enumerate(uris) if uri.startswith(prefix)]
        for i in index.ranked(query, own):
            passage = self._get_doc_by_uri(store_name, uris[i])
            if passage and self._doc_content(passage) not in quoted:
                return passage
        return None

    def _build_rag_prompt(self, query: str, docs: List[Dict[str, Any]]) -> str:
        """Build a context-grounded RAG prompt."""
        parts = []
        for doc in docs:
            content = self._prompt_text(doc)
            if content:
                parts.append((str(doc.get("title") or "document"), content))
        return build_prompt(query, parts) if parts else query

    def _prompt_text(self, doc: Dict[str, Any]) -> str:
        """A passage as the language model gets it."""
        return self._contextual_doc_text(
            doc, include_context=True, max_chars=_PROMPT_CHARS_PER_DOC
        )

    def _best_passage(
        self, store_name: str, doc: Dict[str, Any], query: str
    ) -> Dict[str, Any]:
        """The section asked for, else the chunk with most of the query's words."""
        section = self._asked_section(store_name, doc, query)
        if section:
            return {**doc, "content": section}
        prefix = f"{doc.get('uri')}#"
        if len(self._doc_content(doc)) <= _PROMPT_CHARS_PER_DOC:
            return doc
        terms = self._query_terms(query)
        atoms = self._atom_store_docs.get(store_name) or {}
        return max(
            (atom for uri, atom in atoms.items() if uri.startswith(prefix)),
            key=lambda atom: self._lexical_token_hits(self._doc_content(atom), terms),
            default=doc,
        )

    def _retrieve_for_prompt(
        self,
        store_name: str,
        refined: str,
        intent: Any,
        search_mode: str,
        semantic_results: List,
        meaning_hits: Optional[List] = None,
    ) -> Tuple[List[Dict[str, Any]], float, bool]:
        """
        Passages to answer from: (passages, confidence, whether a title matched).

        First the best of the best documents, as an answer without a model has them,
        then the next best of all: the model finds the answer among them.

        Args:
            meaning_hits: Of _meaning_hits(); empty if the vectors compare spelling.
        """
        hits = meaning_hits or []
        docs = (
            self._metadata_store.get_docs(store_name)
            if self._metadata_store
            else self._local_store_docs.get(store_name, [])
        )
        # Use original (pre-expansion) query for exact-note detection.
        exact_note_query = intent.original_query if intent else refined
        exact_note = self._exact_note_resolution(
            docs,
            exact_note_query,
            max_per_cluster=self.config.max_sources,
        )
        if search_mode == "hybrid":
            relevant_docs = self._run_hybrid_rerank(
                store_name, refined, semantic_results, by_meaning=bool(hits)
            )
        elif search_mode == "semantic":
            relevant_docs = self._resolve_semantic_docs(
                store_name,
                semantic_results,
                limit=self.config.max_sources,
                query=refined,
            )
        else:
            relevant_docs = self._keyword_ranked_docs(store_name, refined)
        if exact_note:
            relevant_docs = exact_note[0]
        relevant_docs = self._apply_exact_file_post_filter(relevant_docs, refined)
        relevant_docs = self._dedupe_doc_clusters(relevant_docs, max_per_cluster=2)
        if not relevant_docs:
            needle = refined.lower()
            relevant_docs = [
                d
                for d in docs
                if needle in self._contextual_doc_text(d, include_context=True).lower()
            ][: self.config.max_sources]
        if not relevant_docs:
            relevant_docs = self._lexical_backstop_docs(
                store_name,
                refined,
                docs,
                limit=self.config.max_sources,
            )

        search_confidence = (
            exact_note[1]
            if exact_note
            else self._confidence(store_name, relevant_docs, refined, exact_note_query)
        )

        passages: List[Dict[str, Any]] = []
        for doc in relevant_docs[: self.config.max_sources]:
            passage = self._best_passage(store_name, doc, refined)
            if passage not in passages:
                passages.append(passage)
        passages = self._with_more_passages(store_name, passages, refined, hits)
        passages = [self._without_keys(store_name, p) for p in passages]
        return passages, search_confidence, bool(exact_note)

    def _prompt_for(
        self,
        query: str,
        store_name: str,
        max_tokens: int,
        search_mode: str,
        intent: Any,
        semantic_results: List,
        meaning_hits: Optional[List] = None,
    ) -> Tuple[str, List[Dict[str, Any]], float, bool]:
        """(prompt, the passages in it, confidence, whether a title matched)."""
        refined = intent.refined_query if intent else query
        with self._index_lock:  # not held while the model answers
            passages, confidence, exact_note = self._retrieve_for_prompt(
                store_name, refined, intent, search_mode, semantic_results, meaning_hits
            )
        passages = self._that_fit(query, passages, max_tokens)
        prompt = self._build_rag_prompt(query, passages)
        return prompt, passages, confidence, exact_note

    def _provider_search(
        self,
        query: str,
        store_name: str,
        max_tokens: int,
        temperature: float,
        search_mode: str,
        intent: Any,
        semantic_results: List,
        meaning_hits: Optional[List] = None,
    ) -> Dict[str, Any]:
        """Local retrieval + external LLM (non-Gemini providers)."""
        refined = intent.refined_query if intent else query
        prompt, relevant_docs, search_confidence, used_exact_note = self._prompt_for(
            query,
            store_name,
            max_tokens,
            search_mode,
            intent,
            semantic_results,
            meaning_hits,
        )
        assert self._llm_provider is not None
        answer = self._llm_provider.generate(prompt, max_tokens, temperature)
        if not answer:
            return {
                "status": "error",
                "message": f"{self._llm_provider.provider_name} gave no answer "
                "(the server log has the reason)",
                "provider_failed": True,
            }
        answer = AnswerFilter([prompt]).whole(answer)
        sources = [
            {"title": d.get("title", ""), "uri": d.get("uri", "")}
            for d in relevant_docs[: self.config.max_sources]
        ]
        result = {
            "status": "success",
            "answer": answer,
            "sources": sources,
            # All that the model was given: the answer can be from any of them
            "evidence": [
                {"title": d.get("title", ""), "uri": d.get("uri", "")}
                for d in relevant_docs
            ],
            "model": self._llm_provider.provider_name,
            "query": query,
            "refined_query": refined if (intent and intent.is_corrected) else None,
            "corrections": (
                intent.correction_suggestions
                if (intent and intent.is_corrected)
                else None
            ),
            "store": store_name,
            "search_mode": search_mode,
            "search_confidence": search_confidence,
            "confidence_method": "word_coverage",
        }
        if used_exact_note:
            result["exact_note_match"] = True
        if self._quality_gate.evaluate(search_confidence) == "INHIBIT":
            result["low_confidence"] = True
        return result
