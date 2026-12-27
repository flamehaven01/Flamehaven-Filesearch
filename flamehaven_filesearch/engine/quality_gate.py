"""
Search Quality Gate: confidence scoring + quality-gated retry + meta-learning.

word_coverage() is the confidence that SearchQualityGate judges; missing_words()
names what a document does not say. SearchMetaLearner follows which kind of search
works best in a store.

Zero new dependencies: only Python stdlib.
"""

from __future__ import annotations

import math
import re
import statistics
from typing import Container, Counter, Dict, Iterable, List, Tuple

from .hybrid_search import BM25, _pairs, unspaced
from .letters import SIGNS, plain

# -- Tuning constants --
_THETA_PASS: float = 0.75  # confidence above this -> PASS
_THETA_FORGE: float = 0.45  # confidence above this (but <= PASS) -> FORGE
_ADAPT_EVERY: int = 100  # queries between MetaLearner adaptation cycles
_MOMENTUM: float = 0.70  # EMA weight on current alpha


# Every question has some of these, whatever it is about
_QUESTION_WORDS = frozenset(
    BM25.stems(
        "a an and are as at be been but by can cannot could did do does for from had "
        "has have he her his how i if in into is it its just may me might must my no "
        "not of on or our she should so than that the their them then there these "
        "they this to us was we were what when where which who whom whose why will "
        "with would you your much many often long about any please tell "
        # Korean: what, how, where, when, who, why, how much, which, is there,
        # can I, do I have to, tell me, explain, find, and the like
        "\ubb34\uc5c7 \ubb34\uc5c7\uc778\uac00\uc694 \ubb50 \ubb54\uac00\uc694 "
        "\uc5b4\ub5bb\uac8c \uc5b4\ub514 \uc5b4\ub514\uc11c \uc5b8\uc81c "
        "\ub204\uac00 \ub204\uad6c \uc65c \uc5bc\ub9c8 \uc5bc\ub9c8\ub098 \uba87 "
        "\uc5b4\ub5a4 \uc5b4\ub290 \uc788\ub098\uc694 \uc788\uc5b4 \uc788\ub294 "
        "\uc788\ub294\uc9c0 \uc5c6\ub098\uc694 \ud558\ub098\uc694 \ud574\uc694 "
        "\ud574\uc57c \ud558\ub294 \ud560 \ub420 \ub418\ub098\uc694 \ub3fc\uc694 \uc218 \uac83 "
        "\uadf8 \uc800 \ubc0f \ub4f1 \ub54c \uc880 \uc81c \ub0b4 \uc800\ub294 "
        "\ub098\ub294 \uc54c\ub824\uc918 \uc54c\ub824\uc8fc\uc138\uc694 "
        "\uc124\uba85\ud574\uc918 \uc124\uba85\ud574\uc8fc\uc138\uc694 \ucc3e\uc544\uc918"
    )
)


def word_coverage(question: str, passages: Iterable[Counter], index: BM25) -> float:
    """
    Share of the question's words that the best of `passages` has, from 0 to 1.

    `passages` are the BM25.count_terms() of the parts of one document. A word that
    is rare in `index` counts more than a common one, and one that is in no
    document counts most. Words that every question has do not count.
    """
    words = list(dict.fromkeys(BM25.stems(question)))
    words = [w for w in words if w not in _QUESTION_WORDS] or words
    terms = [_pairs(word) for word in words]
    rarity = [
        1
        + math.log((index.corpus_size + 1) / (min(index.doc_count[t] for t in ts) + 1))
        for ts in terms
    ]
    # A Korean word is there if most of its pairs are: it may be written apart
    found = [
        sum(
            r
            for r, ts in zip(rarity, terms)
            if sum(map(p.__contains__, ts)) * 2 > len(ts)
        )
        for p in passages
    ]
    return round(max(found) / sum(rarity), 4) if words and found else 0.0


def missing_words(
    question: str, searched: Container[str], found: Container[str], text: str
) -> List[str]:
    """
    Words of the question, as typed, that a document does not have in any form.

    `searched` are the terms that were searched for: words that were left out or
    corrected do not count. `found` are the terms of the document, `text` is its text.
    """
    missing: Dict[str, str] = {}
    joined = ""
    for word in re.findall(r"\w+", question):
        stems = [s for s in BM25.stems(word) if s not in _QUESTION_WORDS]
        if not stems or any(t not in searched for s in stems for t in _pairs(s)):
            continue
        if SIGNS.search(word):  # where its words end is not known
            if any(t in found for s in stems for t in _pairs(s)):
                continue
        elif unspaced(stems[0]):  # Korean words are written together or apart
            joined = joined or plain("".join(text.split()))
            if stems[0] in joined:
                continue
        elif any(s in found for s in stems):
            continue
        missing.setdefault(stems[0], word)
    return list(missing.values())


class SearchQualityGate:
    """
    PASS / FORGE / INHIBIT quality gate for local search results.

    DS = 1 - confidence  (lower DS = higher quality)

    Thresholds:
        confidence > theta_pass            -> "PASS"    return as-is
        theta_forge < conf <= theta_pass   -> "FORGE"   caller should retry / augment
        confidence <= theta_forge          -> "INHIBIT"  flag low-confidence in response
    """

    def __init__(
        self,
        theta_pass: float = _THETA_PASS,
        theta_forge: float = _THETA_FORGE,
    ) -> None:
        self.theta_pass = theta_pass
        self.theta_forge = theta_forge

    def evaluate(self, confidence: float) -> str:
        """Return 'PASS', 'FORGE', or 'INHIBIT'."""
        if confidence > self.theta_pass:
            return "PASS"
        if confidence > self.theta_forge:
            return "FORGE"
        return "INHIBIT"

    def ds_score(self, confidence: float) -> float:
        """Duality Score proxy — distance from perfect (1.0). Range [0, 1]."""
        return round(1.0 - max(0.0, min(1.0, float(confidence))), 4)


class SearchMetaLearner:
    """
    Per-store search mode performance tracker with EMA alpha adaptation.

    Uses only stdlib statistics module.

    Records (mode, confidence) per store. Every `adapt_every` queries,
    compares average confidence for 'semantic'/'hybrid' vs 'keyword' and
    recommends a new BM25/semantic weighting alpha via EMA momentum.

    alpha -> 0.2 : keyword/BM25 dominant
    alpha -> 0.8 : semantic dominant
    """

    def __init__(
        self,
        adapt_every: int = _ADAPT_EVERY,
        momentum: float = _MOMENTUM,
    ) -> None:
        self.adapt_every = adapt_every
        self.momentum = momentum
        self._history: Dict[str, List[Tuple[str, float]]] = {}
        self._total: int = 0

    def record(self, store_name: str, mode: str, confidence: float) -> None:
        """Log one search result for learning."""
        self._history.setdefault(store_name, []).append((mode, confidence))
        self._total += 1

    def should_adapt(self) -> bool:
        """True every adapt_every queries."""
        return self._total > 0 and self._total % self.adapt_every == 0

    def recommend_alpha(self, store_name: str, current_alpha: float = 0.5) -> float:
        """
        EMA-smoothed BM25/semantic alpha recommendation.

        Compares avg confidence for semantic/hybrid vs keyword over the last 100
        entries. Nudges alpha by ±0.1 toward the better-performing mode.
        Clamps to [0.2, 0.8] to prevent extremes.

        Returns:
            Momentum-smoothed new alpha (unchanged if < 10 data points)
        """
        entries = (self._history.get(store_name) or [])[-100:]
        if len(entries) < 10:
            return current_alpha

        by_mode: Dict[str, List[float]] = {}
        for mode, conf in entries:
            by_mode.setdefault(mode, []).append(conf)

        avg: Dict[str, float] = {m: statistics.mean(v) for m, v in by_mode.items() if v}

        sem_avg = avg.get("semantic", avg.get("hybrid", current_alpha))
        kw_avg = avg.get("keyword", current_alpha)

        if sem_avg > kw_avg + 0.05:
            target = min(0.8, current_alpha + 0.1)
        elif kw_avg > sem_avg + 0.05:
            target = max(0.2, current_alpha - 0.1)
        else:
            target = current_alpha

        return round(self.momentum * current_alpha + (1.0 - self.momentum) * target, 3)

    def store_trend(self, store_name: str) -> str:
        """Return 'improving' | 'stable' | 'declining' | 'insufficient_data'."""
        confs = [c for _, c in (self._history.get(store_name) or [])]
        if len(confs) < 20:
            return "insufficient_data"
        recent = statistics.mean(confs[-10:])
        older = statistics.mean(confs[-20:-10])
        if recent > older + 0.05:
            return "improving"
        if recent < older - 0.05:
            return "declining"
        return "stable"

    def summary(self, store_name: str) -> Dict:
        """Lightweight dict summary for metrics/logging."""
        entries = self._history.get(store_name) or []
        confs = [c for _, c in entries]
        return {
            "store": store_name,
            "total_queries": len(entries),
            "avg_confidence": round(statistics.mean(confs), 3) if confs else 0.0,
            "trend": self.store_trend(store_name),
        }
