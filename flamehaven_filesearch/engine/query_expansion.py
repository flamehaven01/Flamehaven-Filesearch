"""
Synonyms that the user of this server writes down (QUERY_EXPANSION_PATH).

The search compares words, so "vacation" does not find "annual leave". A JSON file can
say which words of a question are also searched as others:

    {"vacation": ["annual leave", "days off"], "sick note": ["medical certificate"]}

It works in this direction only. Words are compared in the form that the index uses, so
"vacations" and Korean words with a particle count too. Without a file nothing changes.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .hybrid_search import BM25

logger = logging.getLogger(__name__)


class QueryExpander:
    """Adds the synonyms of the words of a question, at most max_extra."""

    def __init__(self, mapping: Dict[str, List[str]], max_extra: int = 6):
        self._map: Dict[Tuple[str, ...], List[str]] = {}
        for key, synonyms in (mapping or {}).items():
            stems = tuple(BM25.stems(str(key)))
            if not stems or not isinstance(synonyms, list):
                continue
            texts = [str(s).strip().lower() for s in synonyms if str(s).strip()]
            if texts:
                self._map.setdefault(stems, []).extend(texts)
        self._longest = max(map(len, self._map), default=0)
        self.max_extra = max_extra

    @property
    def active(self) -> bool:
        return bool(self._map)

    def expand(self, keywords: List[str], full_query: str = "") -> List[str]:
        """The synonyms to search for as well, in the order of the question."""
        seen = {word.lower() for word in keywords}
        extra: List[str] = []
        # the keywords too: typing errors are corrected there
        for text in (full_query, " ".join(keywords)):
            stems = BM25.stems(text)
            for start in range(len(stems)):
                for length in range(1, self._longest + 1):
                    for synonym in self._map.get(
                        tuple(stems[start : start + length]), ()
                    ):
                        if synonym not in seen:
                            seen.add(synonym)
                            extra.append(synonym)
        return extra[: self.max_extra]


def load_query_expander(
    path: Optional[str], max_extra: int = 6
) -> Optional[QueryExpander]:
    """None without a readable file: the server starts, and the log says why."""
    if not path:
        return None
    p = Path(path).expanduser()
    if not p.is_file():
        logger.warning("[QueryExpansion] path not found, disabled: %s", p)
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            logger.warning("[QueryExpansion] JSON root must be an object; disabled")
            return None
        exp = QueryExpander(data, max_extra=max_extra)
        logger.info("[QueryExpansion] enabled: %d terms from %s", len(exp._map), p)
        return exp if exp.active else None
    except Exception as e:  # pragma: no cover
        logger.warning("[QueryExpansion] failed to load %s: %s", p, e)
        return None
