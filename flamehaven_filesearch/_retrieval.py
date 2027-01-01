"""
RetrievalMixin: one ranking of the passages of a store, for everybody who reads them.

A program that asks for passages and a language model that writes an answer need the same
thing: the passages with the answer, as many as can be read. Before, only the former got
them; the model was given five.
"""

from typing import Any, Dict, Iterable, List, Optional, Tuple

from .engine.embedding_generator import EmbeddingGenerator
from .engine.hybrid_search import score_fusion
from .engine.quality_gate import word_coverage

# In 795 questions the answer stood in the first 5 passages 627 times, in the first
# 20 674 times, see docs/wiki/Benchmarks.md
PASSAGES = 20
# The vectors of a model that knows meaning find what the words do not. The words weigh
# as much as the best passage has of the question, from 0 to 1, and the vectors this
# much: so a single common word does not outweigh them. See docs/wiki/Benchmarks.md
MEANING_WEIGHT = 0.4
MEANING_HITS = 50
# What the model is told beside the passages, in tokens
_INSTRUCTIONS = 400


def estimated_tokens(text: str) -> int:
    """More rather than less: 1 for each Korean or Chinese sign, 1 for 3 letters."""
    ascii_signs = sum(map(str.isascii, text))
    return len(text) - ascii_signs + ascii_signs // 3 + 1


def spread(ranked: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Scores from 0 for the last one to 1 for the first.

    The vectors of a model are all alike to some degree: 0.5 can be a bad hit and 0.6
    the best one. The difference counts, not the height.
    """
    if not ranked:
        return []
    scores = [item["score"] for item in ranked]
    low, width = min(scores), max(scores) - min(scores)
    return [
        {**item, "score": (item["score"] - low) / width if width else 1.0}
        for item in ranked
    ]


class RetrievalMixin:
    """Mixin: which passages answer a question."""

    def _knows_meaning(self, vector: Any) -> bool:
        """
        Whether a vector is from a language model, not made of the spelling.

        A model that does not answer is replaced by the built-in vectors, which have a
        length that no model has.
        """
        return (
            bool(getattr(self.embedding_generator, "KNOWS_MEANING", False))
            and len(vector) != EmbeddingGenerator.VECTOR_DIM
        )

    def _meaning_hits(
        self, store_name: str, question: str, backend: Optional[str] = None
    ) -> List[Tuple[Dict[str, Any], float]]:
        """The nearest vectors if they know meaning, else none: words do better."""
        vectors = self.embedding_generator
        if not getattr(vectors, "KNOWS_MEANING", False):
            return []
        if hasattr(vectors, "understands") and not vectors.understands(question):
            return []
        vector = self._question_vector(store_name, question)
        if not self._knows_meaning(vector):
            return []
        backend = self._resolve_vector_backend(backend)
        return self._query_vector_backend(store_name, vector, backend, MEANING_HITS)

    def _weight_of_words(
        self, store_name: str, question: str, ranked: List[Dict[str, Any]]
    ) -> float:
        """How much of the question the best one has, by its words."""
        if not ranked:
            return 0.0
        _, terms = self._bm25_counts[store_name][ranked[0]["id"]]
        return word_coverage(question, [terms], self._bm25_indices[store_name][0])

    def _ranked_passages(
        self,
        store_name: str,
        questions: Iterable[str],
        hits: Iterable[List[Tuple[Dict[str, Any], float]]] = (),
        limit: int = PASSAGES,
    ) -> List[Dict[str, Any]]:
        """
        The best passages by the words of the questions, and by meaning.

        Args:
            questions: Each one counts the same.
            hits: Of _meaning_hits(), for each question or none.
        """
        self._refresh_bm25(store_name)
        index, uris = self._bm25_indices[store_name]
        parts = self._bm25_parts[store_name]

        def readable(uri: str) -> bool:
            """A passage, or a document too short to have any."""
            return self._is_passage(uri) or uri not in parts

        hits = [nearest for nearest in hits if nearest]
        rankings, weights = [], []
        for question in questions:
            found = index.search(question, top_k=len(uris))
            by_words = [{"id": uris[h["id"]], "score": h["score"]} for h in found]
            by_words = [hit for hit in by_words if readable(hit["id"])]
            rankings.append(by_words)
            weights.append(
                self._weight_of_words(store_name, question, by_words) if hits else 1.0
            )
        for nearest in hits:
            by_meaning = [
                {"id": essence["uri"], "score": score}
                for essence, score in nearest
                if essence.get("uri") and readable(essence["uri"])
            ]
            rankings.append(spread(by_meaning))
            weights.append(MEANING_WEIGHT)
        best = score_fusion(rankings, weights, limit)
        found = [self._get_doc_by_uri(store_name, hit["id"]) for hit in best]
        return [passage for passage in found if passage]

    def _with_more_passages(
        self,
        store_name: str,
        first: List[Dict[str, Any]],
        question: str,
        hits: List[Tuple[Dict[str, Any], float]],
    ) -> List[Dict[str, Any]]:
        """Passages for a language model: `first`, then the best of the others."""
        known = {self._doc_content(passage) for passage in first}
        passages = list(first)
        for passage in self._ranked_passages(store_name, [question], [hits]):
            if len(passages) >= PASSAGES:
                break
            if self._doc_content(passage) not in known:
                known.add(self._doc_content(passage))
                passages.append(passage)
        return passages

    def _that_fit(
        self, question: str, passages: List[Dict[str, Any]], max_tokens: int
    ) -> List[Dict[str, Any]]:
        """
        As many as the model can read with the question and its answer.

        The first max_sources are always among them.
        """
        context = self.config.context_tokens()
        room = context - max_tokens - _INSTRUCTIONS - estimated_tokens(question)
        kept: List[Dict[str, Any]] = []
        for passage in passages:
            room -= estimated_tokens(self._prompt_text(passage)) + 50  # marks, title
            if room < 0 and len(kept) >= self.config.max_sources:
                break
            kept.append(passage)
        return kept
