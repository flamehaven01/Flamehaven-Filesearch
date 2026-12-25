"""
Hybrid Search: BM25 + Semantic with Reciprocal Rank Fusion.
Document IDs are string URIs, so that both rankings can be fused.
"""

import math
import re
from collections import Counter, defaultdict
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple


_WORD = re.compile(r"[a-z0-9]+|[\uac00-\ud7a3]+")

# Korean particles, attached to the word before them: longer ones, one syllable
# ones, and those of the latter that rarely end a word of two syllables
_PARTICLES_2 = (
    "\uc5d0\uc11c",
    "\uc73c\ub85c",
    "\uc5d0\uac8c",
    "\ubd80\ud130",
    "\uae4c\uc9c0",
    "\ucc98\ub7fc",
    "\ubcf4\ub2e4",
    "\ud55c\ud14c",
)
_PARTICLES_1 = tuple(
    "\uc740\ub294\uc744\ub97c\uc774\uac00\uc758" "\uc5d0\ub85c\uc640\uacfc\ub3c4\ub9cc"
)
_PARTICLES_1_SHORT = _PARTICLES_1[:4]
# "is", "do you" and the like at the end of a sentence
_ENDINGS = (
    "\uc785\ub2c8\ub2e4",
    "\uc2b5\ub2c8\ub2e4",
    "\uc774\uc5d0\uc694",
    "\uc608\uc694",
    "\uc778\uac00\uc694",
    "\uc778\ub370",
    "\uc774\uba74",
    "\ub098\uc694",
)
# A noun made into a verb with "do" or "become": the noun is what counts. No more
# than two syllables follow, or the ends of long names would be cut off
_VERB = re.compile(
    "(.{2,}?)[\ud558\ud574\ud588\ud560\ud55c\ud569"
    "\ub418\ub3fc\ub41c\ub420\ub429\ub410].{0,2}"
)


def _without_particle(word: str) -> str:
    """The same word for "receipt" and "receipt is"; questions and documents alike.

    Empty if there is nothing but a particle, as after a Latin name.
    """
    if word in _PARTICLES_1 or word in _PARTICLES_2:
        return ""
    if len(word) > 3 and word.endswith(_PARTICLES_2):
        return _without_particle(word[:-2])
    if len(word) > 2 and word.endswith(_PARTICLES_1):
        return _without_particle(word[:-1])
    if len(word) == 2 and word.endswith(_PARTICLES_1_SHORT):
        return word[:-1]
    return word


def _without_ending(word: str) -> str:
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) > len(ending) + 1:
            return word[: -len(ending)]
    return word


def _korean_stem(word: str) -> str:
    word = _without_ending(word)
    verb = _VERB.fullmatch(word)
    return _without_particle(verb.group(1) if verb else word)


def _english_stem(word: str) -> str:
    """The same for "change", "changes", "changed" and "changing"."""
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith(("sses", "xes", "ches", "shes")):
        word = word[:-2]
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for ending in ("ing", "ed"):
        start = word[: -len(ending)]
        if word.endswith(ending) and len(start) > 2 and re.search("[aeiouy]", start):
            double = start[-1] == start[-2] and start[-1] not in "ls"
            word = start[:-1] if double else start
            break
    return word[:-1] if word.endswith("e") and len(word) > 4 else word


@lru_cache(maxsize=65536)
def _stem(word: str) -> str:
    """What questions and documents are compared by; empty for a mere particle."""
    if word >= "\uac00":
        return _korean_stem(word)
    if len(word) > 3 and word.isalpha():
        return _english_stem(word)
    return word


def _pairs(word: str) -> List[str]:
    """
    What is looked up for a stem: a Korean one in overlapping pairs of syllables.

    Korean nouns are written together or apart as the writer likes. Pairs find
    "refund period" in "refundperiod" and the other way round, without a dictionary.
    """
    if word < "\uac00" or len(word) < 3:
        return [word] if word else []
    return [word[i : i + 2] for i in range(len(word) - 1)]


@lru_cache(maxsize=65536)
def _terms(word: str) -> Tuple[str, ...]:
    """The index terms of a word. Nothing but particles and endings is left out."""
    if word >= "\uac00":
        return tuple(_pairs(_without_particle(_without_ending(word))))
    return (_stem(word),)


class BM25:
    """
    BM25 probabilistic ranking (k1=1.5, b=0.75).
    Supports Korean + English tokenization.
    """

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.corpus_size: int = 0
        self.avgdl: float = 0.0
        self.doc_freqs: List[Counter] = []
        self.doc_len: List[int] = []
        self.doc_count: Counter = Counter()  # documents that have a word
        self.idf: Dict[str, float] = {}

    @staticmethod
    def _tokenize(text: str) -> List[str]:
        words = _WORD.findall(text.lower())
        return [term for word in words for term in _terms(word)]

    @staticmethod
    def stems(text: str) -> List[str]:
        """The words of a question, each in the form that other forms start with."""
        words = _WORD.findall(text.lower())
        return [stem for stem in map(_stem, words) if stem]

    @classmethod
    def count_terms(cls, text: str) -> Counter:
        return Counter(cls._tokenize(text))

    def fit(self, corpus: List[str]) -> None:
        self.fit_counts([self.count_terms(doc) for doc in corpus])

    def fit_counts(self, doc_freqs: List[Counter]) -> None:
        """Like fit(), from the count_terms() of each document."""
        self.corpus_size = len(doc_freqs)
        self.doc_freqs = doc_freqs
        self.doc_len = [sum(freqs.values()) for freqs in doc_freqs]
        self.avgdl = sum(self.doc_len) / self.corpus_size if self.corpus_size else 0.0

        self.doc_count = Counter()
        for freqs in doc_freqs:
            self.doc_count.update(freqs.keys())

        n = self.corpus_size
        self.idf = {
            tok: math.log((n - freq + 0.5) / (freq + 0.5) + 1)
            for tok, freq in self.doc_count.items()
        }

    def score(self, query: str, doc_id: int) -> float:
        return self._score_terms(self._weights(query), doc_id)

    @staticmethod
    def _weights(query: str) -> Dict[str, float]:
        """The terms of a question. The n pairs of a long word count 1/sqrt(n) each,
        or a long verb would outweigh the short nouns that matter."""
        weights: Dict[str, float] = defaultdict(float)
        for word in _WORD.findall(query.lower()):
            terms = _terms(word)
            for term in terms:
                weights[term] += len(terms) ** -0.5
        return weights

    def _score_terms(self, terms: Dict[str, float], doc_id: int) -> float:
        if doc_id >= len(self.doc_freqs) or not self.avgdl:
            return 0.0
        tf_map = self.doc_freqs[doc_id]
        dl = self.doc_len[doc_id]
        s = 0.0
        for tok, weight in terms.items():
            if tok not in tf_map:
                continue
            tf = tf_map[tok]
            idf = self.idf.get(tok, 0.0)
            num = tf * (self.k1 + 1)
            den = tf + self.k1 * (1 - self.b + self.b * (dl / self.avgdl))
            s += weight * idf * (num / den)
        return s

    def search(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        terms = {t: w for t, w in self._weights(query).items() if t in self.idf}
        wanted = terms.keys()
        candidates = [
            i for i, f in enumerate(self.doc_freqs) if not wanted.isdisjoint(f.keys())
        ]
        scores = [{"id": i, "score": self._score_terms(terms, i)} for i in candidates]
        scores.sort(key=lambda x: x["score"], reverse=True)
        return scores[:top_k]


def reciprocal_rank_fusion(
    results_list: List[List[Dict[str, Any]]],
    k: int = 60,
    top_k: int = 5,
    weights: Optional[List[float]] = None,
) -> List[Dict[str, Any]]:
    """
    RRF(d) = sum(weight / (k + rank)) across all result lists; weights default to 1.
    Doc IDs can be any hashable type (int or str URI).
    """
    rrf: Dict[Any, float] = defaultdict(float)
    first_seen: Dict[Any, Dict] = {}
    for ranked, weight in zip(results_list, weights or [1.0] * len(results_list)):
        for rank, item in enumerate(ranked, start=1):
            doc_id = item["id"]
            rrf[doc_id] += weight / (k + rank)
            first_seen.setdefault(doc_id, item)
    fused = sorted(rrf.items(), key=lambda x: x[1], reverse=True)
    out = []
    for doc_id, rrf_score in fused[:top_k]:
        entry = first_seen[doc_id].copy()
        entry["rrf_score"] = rrf_score
        entry["score"] = min(1.0, rrf_score / 2.0)
        out.append(entry)
    return out


def hybrid_search(
    query: str,
    bm25_index: BM25,
    semantic_results: List[Dict[str, Any]],
    alpha: float = 0.7,
    top_k: int = 5,
) -> List[Dict[str, Any]]:
    """Combine BM25 + semantic results via RRF. alpha>=0.5 => semantic-first."""
    bm25_results = bm25_index.search(query, top_k=top_k * 2)
    ordered = (
        [semantic_results, bm25_results]
        if alpha >= 0.5
        else [bm25_results, semantic_results]
    )
    return reciprocal_rank_fusion(ordered, k=60, top_k=top_k)
