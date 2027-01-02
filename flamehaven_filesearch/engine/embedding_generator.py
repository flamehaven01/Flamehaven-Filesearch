# Flamehaven Embedding Generator - Gravitas Vectorizer v3.0
# ZERO torch/transformers dependency - signed hashes of words and of parts of words,
# where the words that tell texts apart weigh more
#
# EmbeddingProvider abstraction
#   EMBEDDING_PROVIDER=dsp (default, zero-dep, <1ms)
#   EMBEDDING_PROVIDER=ollama (neural quality, requires running Ollama server)
#   OLLAMA_EMBEDDING_MODEL=embeddinggemma | nomic-embed-text | etc.

import hashlib
import logging
import math
import os
import re
import threading
from array import array
from collections import Counter
from functools import lru_cache
from typing import Any, Callable, Dict, List, Optional, Tuple

from .hybrid_search import index_terms
from .lang_processor import COMMON_WORDS

logger = logging.getLogger(__name__)

try:
    import numpy as np

    NUMPY_AVAILABLE = True
except ImportError:
    NUMPY_AVAILABLE = False
    logger.warning("NumPy not found. Using pure Python fallback.")


_HAN_KANA = "\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff"
# Korean; Chinese or Japanese; letters and digits of all other scripts
_WORDS = re.compile(f"[\uac00-\ud7a3]+|[{_HAN_KANA}]+|[^\\W_\uac00-\ud7a3{_HAN_KANA}]+")


def _split(text: str) -> List[str]:
    """The words of a text; Chinese and Japanese have no spaces, so pairs of signs."""
    words = []
    for word in _WORDS.findall(text):
        if "\u3040" <= word[0] < "\uac00" and len(word) > 2:
            words += [word[i : i + 2] for i in range(len(word) - 1)]
        else:
            words.append(word)
    return words


def _slot(feature: str, dim: int) -> int:
    """Position of a feature; the negative ones follow the positive ones."""
    head = int.from_bytes(hashlib.sha256(feature.encode()).digest()[:8], "big")
    return (head >> 32) % dim + dim * (head & 1)


@lru_cache(maxsize=65536)
def _features(word: str, dim: int) -> Tuple[bool, array, array]:
    """
    Whether a word is a common one, and the slots of its terms and of its parts.

    The terms are those of the keyword index: other forms of a word have the same.
    The parts are for typos and compounds. Korean has short words, so short parts.
    """
    terms = index_terms(word)
    sizes = (2, 3) if "\uac00" <= word[0] <= "\ud7a3" else (3, 4, 5)
    edged = f"<{word}>"
    parts = [edged[i : i + n] for n in sizes for i in range(len(edged) - n + 1)]
    return (
        word in COMMON_WORDS or not terms or terms[0] in COMMON_WORDS,
        array("H", [_slot(f"w:{term}", dim) for term in terms]),
        array("H", [_slot(f"c:{part}", dim) for part in parts]),
    )


class EmbeddingGenerator:
    """
    Flamehaven Gravitas Vectorizer v3.0

    Architecture: Deterministic Semantic Projection (DSP)
    - Hybrid features: the terms of each word and its parts (char n-grams)
    - Signed feature hashing (collision mitigation)
    - Weighting: repeated words count by the square root, common words little, and
      the words of a question by how rare they are in the store (importance)
    - LRU caching (performance optimization)

    Zero Dependencies: No torch, no transformers, no model download
    Instant Init: <1ms cold start
    Deterministic: Same text = same vector always
    """

    # Configuration
    # No model has vectors of this length: when one fails, the substitutes made here
    # are told apart from its vectors by the length
    VECTOR_DIM = 1000
    MAX_TEXT_LENGTH = 4000  # more than the longest chunk
    CACHE_SIZE = 1024
    # Vectors are kept on disk under this name: change it with the vectors
    MODEL_ID = f"dsp3-{VECTOR_DIM}"

    KNOWS_MEANING = False  # words that are written alike are near each other
    COMMON_WEIGHT = 0.3  # of words like "the"; others have 1

    def __init__(self):
        """Initialize vectorizer - instant, no model loading."""
        self.vector_dim = self.VECTOR_DIM  # Expose as instance variable
        self._essence_cache: Dict[str, Any] = {}
        self._cache_lock = threading.Lock()  # the API calls from many threads
        self._cache_hits = 0
        self._cache_misses = 0
        self._model_loaded = True  # Always ready

        backend = "NumPy" if NUMPY_AVAILABLE else "Pure Python"
        logger.info(
            f"[>] Flamehaven Gravitas Vectorizer v3.0 initialized "
            f"(backend={backend}, dim={self.VECTOR_DIM})"
        )

    def _attuned_text(self, text: str) -> str:
        """
        Normalize text to canonical form.
        """
        if not text:
            return ""

        # Lowercase and strip
        text = text.strip().lower()

        # Collapse whitespace
        text = re.sub(r"\s+", " ", text)

        # Remove noise but keep file-relevant chars
        text = re.sub(r"[^\w\s\.\-_/]", "", text)

        # Truncate
        if len(text) > self.MAX_TEXT_LENGTH:
            text = text[: self.MAX_TEXT_LENGTH]

        return text

    @staticmethod
    def _l2_normalize(values: List[float]) -> Any:
        """
        Scale to unit length; a zero vector stays zero.

        Returns a float32 array with NumPy, a list of floats without it.
        """
        if NUMPY_AVAILABLE:
            vector = np.array(values, dtype=np.float32)
            norm = np.linalg.norm(vector)
            return vector / norm if norm > 1e-10 else vector

        norm = math.sqrt(sum(v * v for v in values))
        return [v / norm for v in values] if norm > 1e-10 else values

    def _vectorize_text(
        self, text: str, importance: Optional[Callable[[str], float]] = None
    ) -> Any:
        """
        Signed hashing of the features.

        Every word has the same length in the vector, however many parts it has,
        times its weight. Half of it are the terms, half the parts.
        """
        dim = self.VECTOR_DIM
        vector = [0.0] * dim
        for word, count in Counter(_split(text)).items():
            common, *features = _features(word, dim)
            weight = math.sqrt(count) * (self.COMMON_WEIGHT if common else 1.0)
            if importance is not None:
                weight *= importance(word)
            for slots in filter(None, features):
                share = weight / math.sqrt(len(slots))
                for slot in slots:
                    if slot < dim:
                        vector[slot] += share
                    else:
                        vector[slot - dim] -= share

        return self._l2_normalize(vector)

    def generate(
        self, text: str, importance: Optional[Callable[[str], float]] = None
    ) -> Any:
        """
        Generate the vector of a text - instant and deterministic.

        Args:
            text: Input text
            importance: Weight of each word, for questions: BM25.importance of the
                store that is searched. The vectors of documents have none, so that
                they stay the same when other documents are added.

        Returns:
            1000-dimensional numpy array or list
        """
        if not text:
            return (
                np.zeros(self.VECTOR_DIM)
                if NUMPY_AVAILABLE
                else [0.0] * self.VECTOR_DIM
            )

        # Normalize
        attuned = self._attuned_text(text)
        if importance is not None:
            return self._vectorize_text(attuned, importance)

        # Cache check
        cached = self._essence_cache.get(attuned)
        if cached is not None:
            self._cache_hits += 1
            return cached

        self._cache_misses += 1
        vector = self._vectorize_text(attuned)

        # Cache management (LRU-like)
        with self._cache_lock:
            if len(self._essence_cache) >= self.CACHE_SIZE:
                self._essence_cache.pop(next(iter(self._essence_cache)))
            self._essence_cache[attuned] = vector

        return vector

    def generate_image_bytes(self, image_bytes: bytes) -> Any:
        """
        Generate deterministic vector from image bytes.
        Uses a byte-hash projection to stay dependency-free.
        """
        if not image_bytes:
            return (
                np.zeros(self.VECTOR_DIM)
                if NUMPY_AVAILABLE
                else [0.0] * self.VECTOR_DIM
            )

        vector = [0.0] * self.VECTOR_DIM
        seed = hashlib.sha256(image_bytes).digest()
        idx = 0
        while idx < self.VECTOR_DIM:
            for b in seed:
                if idx >= self.VECTOR_DIM:
                    break
                vector[idx] = (b - 128) / 128.0
                idx += 1
            seed = hashlib.sha256(seed + image_bytes[:16]).digest()

        return self._l2_normalize(vector)

    def generate_multimodal(
        self,
        text: str,
        image_bytes: Optional[bytes],
        text_weight: float,
        image_weight: float,
        importance: Optional[Callable[[str], float]] = None,
    ) -> Any:
        """
        Generate a weighted multimodal vector from text + optional image bytes.
        """
        text_vector = self.generate(text, importance)
        if not image_bytes:
            return text_vector

        image_vector = self.generate_image_bytes(image_bytes)

        if not NUMPY_AVAILABLE:
            return self._l2_normalize(
                [
                    t * float(text_weight) + i * float(image_weight)
                    for t, i in zip(text_vector, image_vector)
                ]
            )

        text_vector = np.array(text_vector, dtype=np.float32)
        image_vector = np.array(image_vector, dtype=np.float32)
        combined = (text_vector * float(text_weight)) + (
            image_vector * float(image_weight)
        )
        norm = np.linalg.norm(combined)
        if norm > 1e-10:
            combined = combined / norm
        return combined

    def batch_generate(self, texts: List[str]) -> List[Any]:
        """Generate vectors for batch of texts."""
        return [self.generate(text) for text in texts]

    def get_cache_stats(self) -> Dict[str, Any]:
        """Get cache performance statistics."""
        total = self._cache_hits + self._cache_misses
        hit_rate = (self._cache_hits / total * 100) if total > 0 else 0.0

        return {
            "cache_size": len(self._essence_cache),
            "cache_max_size": self.CACHE_SIZE,
            "cache_hits": self._cache_hits,
            "cache_misses": self._cache_misses,
            "hit_rate": hit_rate,
            "total_queries": total,
            "backend": "numpy" if NUMPY_AVAILABLE else "pure_python",
            "algorithm": "DSP-v3.0",
        }

    def clear_cache(self) -> None:
        """Clear cache and reset stats."""
        self._essence_cache.clear()
        self._cache_hits = 0
        self._cache_misses = 0
        logger.info("[>] Cache cleared")

    def reset_stats(self) -> None:
        """Reset stats without clearing cache."""
        self._cache_hits = 0
        self._cache_misses = 0
        logger.info("[>] Stats reset")


class OllamaEmbeddingProvider:
    """
    Neural embedding provider via Ollama's local embeddings API.

    Replaces DSP v3.0 as the embedding backend when
    EMBEDDING_PROVIDER=ollama is set. Requires a running Ollama server
    with an embeddings-capable model pulled (e.g. embeddinggemma).

    Fully offline — no external API calls. Falls back to DSP on failure.

    Usage:
        EMBEDDING_PROVIDER=ollama
        OLLAMA_EMBEDDING_MODEL=embeddinggemma     # 768-dim
        OLLAMA_BASE_URL=http://localhost:11434     # default
    """

    DEFAULT_MODEL = "embeddinggemma"  # more than 100 languages
    CACHE_SIZE = 1024
    BATCH_SIZE = 32
    KNOWS_MEANING = True
    # What stands before a document and before a question in the training of a model;
    # without it, it finds less. Models that are not here get the text alone.
    PREFIXES = {
        "nomic-embed-text": ("search_document: ", "search_query: "),
        "embeddinggemma": (
            "title: none | text: ",
            "task: search result | query: ",
        ),
    }
    # Trained with English alone. For a question in Korean their nearest documents are
    # worse than those that have its words, see docs/wiki/Benchmarks.md
    ENGLISH_ONLY = {"nomic-embed-text", "mxbai-embed-large", "all-minilm"}

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        base_url: str = "http://localhost:11434",
        fallback: Optional["EmbeddingGenerator"] = None,
    ):
        self._model = model
        self._prefixes = self.PREFIXES.get(model.split(":")[0], ("", ""))
        # Kept vectors are computed anew when this changes
        self.MODEL_ID = f"ollama-{model}" + ("-prefixed" if any(self._prefixes) else "")
        self._base_url = base_url.rstrip("/")
        self._fallback = fallback or EmbeddingGenerator()
        self._vector_dim: Optional[int] = None  # discovered on first call
        self._cache: Dict[str, Any] = {}
        self._cache_lock = threading.Lock()
        self._cache_hits = 0
        self._cache_misses = 0
        self._consecutive_failures = 0
        self._available: Optional[bool] = None  # None = not yet probed

        # Import requests lazily so missing dep doesn't break DSP path
        try:
            import requests as _req  # noqa: F401

            self._requests_available = True
        except ImportError:
            self._requests_available = False
            logger.warning(
                "[OllamaEmbed] 'requests' not installed — falling back to DSP. "
                "Install with: pip install requests"
            )

    def understands(self, text: str) -> bool:
        """Whether the model knows the language, as far as the letters tell."""
        if self._model.split(":")[0] not in self.ENGLISH_ONLY:
            return True
        return not any(c.isalpha() and ord(c) > 0x24F for c in text)  # not Latin

    def _probe(self) -> bool:
        """Check if Ollama is reachable and the model is available."""
        if not self._requests_available:
            return False
        try:
            import requests

            r = requests.get(f"{self._base_url}/api/tags", timeout=3)
            if r.status_code != 200:
                return False
            models = [m.get("name", "") for m in r.json().get("models", [])]
            # Model names may include tags like "nomic-embed-text:latest"
            model_base = self._model.split(":")[0]
            available = any(m.split(":")[0] == model_base for m in models)
            if not available:
                logger.warning(
                    "[OllamaEmbed] Model '%s' not found in Ollama. "
                    "Pull it with: ollama pull %s",
                    self._model,
                    self._model,
                )
            return available
        except Exception as e:
            logger.debug("[OllamaEmbed] Probe failed: %s", e)
            return False

    def _call_api(self, texts: List[str]) -> Optional[List[Any]]:
        """The vectors of the texts from Ollama /api/embed, or None."""
        if not self._requests_available:
            return None
        import requests

        try:
            r = requests.post(
                f"{self._base_url}/api/embed",
                json={"model": self._model, "input": texts},
                timeout=30 + 5 * len(texts),
            )
            if r.status_code != 200:
                logger.warning(
                    "[OllamaEmbed] API error %s: %s", r.status_code, r.text[:120]
                )
                return None
            vectors = r.json().get("embeddings") or []
            if len(vectors) != len(texts) or not all(vectors):
                return None
            return [EmbeddingGenerator._l2_normalize(vector) for vector in vectors]
        except Exception as e:
            logger.debug("[OllamaEmbed] API call failed: %s", e)
            return None

    @property
    def vector_dim(self) -> int:
        """Return vector dimension, probing Ollama on first access."""
        if self._vector_dim is not None:
            return self._vector_dim
        # Try to discover dim via a warm-up probe
        if self._available is None:
            self._available = self._probe()
        if self._available:
            found = self._call_api(["test"])
            if found:
                dim = len(found[0])
                self._vector_dim = dim
                logger.info("[OllamaEmbed] Model '%s' ready — dim=%d", self._model, dim)
                return self._vector_dim
        # Fall back to DSP dimension
        self._vector_dim = self._fallback.vector_dim
        return self._vector_dim

    def generate(
        self, text: str, importance: Optional[Callable[[str], float]] = None
    ) -> Any:
        """
        Generate embedding via Ollama, with DSP fallback on failure.

        Caches results in memory (LRU-style, CACHE_SIZE limit).
        After 3 consecutive Ollama failures, switches to DSP for the session.
        """
        if not text:
            return self._fallback.generate(text, importance)

        # If Ollama is confirmed unavailable, use DSP directly
        if self._available is False or self._consecutive_failures >= 3:
            return self._fallback.generate(text, importance)

        # A question comes with the importance of its words, a document without
        prompt = self._prompt(text, question=importance is not None)
        cached = self._cache.get(prompt)
        if cached is not None:
            self._cache_hits += 1
            return cached

        if not self._ready():
            logger.warning(
                "[OllamaEmbed] Ollama unavailable — using DSP fallback. "
                "Start Ollama and pull '%s' to enable neural embeddings.",
                self._model,
            )
            return self._fallback.generate(text, importance)

        self._cache_misses += 1
        found = self._ask([prompt])
        return found[0] if found else self._fallback.generate(text, importance)

    def _prompt(self, text: str, question: bool) -> str:
        """The text as the model was trained to get it."""
        document_prefix, question_prefix = self._prefixes
        # Ollama models have context limits
        return (question_prefix if question else document_prefix) + text[:2000]

    def _ready(self) -> bool:
        """Whether Ollama has the model; asked once, before the first vector."""
        if self._available is None:
            self._available = self._probe()
            if self._available:
                _ = self.vector_dim
        return self._available

    def _ask(self, prompts: List[str]) -> Optional[List[Any]]:
        """The vectors of the prompts, kept in the cache; None if Ollama fails."""
        found = self._call_api(prompts)
        if found is None:
            self._consecutive_failures += 1
            if self._consecutive_failures >= 3:
                logger.warning(
                    "[OllamaEmbed] 3 consecutive failures — session fallback to DSP"
                )
            return None
        self._consecutive_failures = 0
        with self._cache_lock:  # LRU-style eviction
            for prompt, vector in zip(prompts, found):
                if len(self._cache) >= self.CACHE_SIZE:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[prompt] = vector
        return found

    def generate_image_bytes(self, image_bytes: bytes) -> Any:
        """Image embedding via DSP fallback (Ollama text-only models)."""
        return self._fallback.generate_image_bytes(image_bytes)

    def generate_multimodal(
        self,
        text: str,
        image_bytes: Optional[bytes],
        text_weight: float,
        image_weight: float,
        importance: Optional[Callable[[str], float]] = None,
    ) -> Any:
        """Multimodal embedding (neural text + DSP image hash blend)."""
        return self._fallback.generate_multimodal(
            text, image_bytes, text_weight, image_weight, importance
        )

    def batch_generate(self, texts: List[str]) -> List[Any]:
        """The vectors of the passages of a document, with few requests."""
        vectors: List[Any] = []
        for start in range(0, len(texts), self.BATCH_SIZE):
            batch = texts[start : start + self.BATCH_SIZE]
            found = None
            if all(batch) and self._consecutive_failures < 3 and self._ready():
                found = self._ask([self._prompt(t, question=False) for t in batch])
            vectors += found or [self.generate(text) for text in batch]
        return vectors

    def get_cache_stats(self) -> Dict[str, Any]:
        total = self._cache_hits + self._cache_misses
        return {
            "cache_size": len(self._cache),
            "cache_max_size": self.CACHE_SIZE,
            "cache_hits": self._cache_hits,
            "cache_misses": self._cache_misses,
            "hit_rate": (self._cache_hits / total * 100) if total else 0.0,
            "total_queries": total,
            "backend": "ollama",
            "model": self._model,
            "algorithm": "neural-ollama",
            "vector_dim": self._vector_dim,
            "ollama_available": self._available,
        }

    def clear_cache(self) -> None:
        self._cache.clear()
        self._cache_hits = 0
        self._cache_misses = 0

    def reset_stats(self) -> None:
        self._cache_hits = 0
        self._cache_misses = 0


# ── Factory + Singleton ────────────────────────────────────────────────────────


def create_embedding_provider(
    provider: str = "dsp",
    ollama_model: str = "embeddinggemma",
    ollama_base_url: str = "http://localhost:11434",
) -> "EmbeddingGenerator | OllamaEmbeddingProvider":
    """
    Factory that returns the appropriate embedding provider.

    provider="dsp"    — deterministic hash (default, zero-dep, <1ms)
    provider="ollama" — neural quality via local Ollama server (~5-30ms)

    Environment variable overrides:
        EMBEDDING_PROVIDER=ollama
        OLLAMA_EMBEDDING_MODEL=embeddinggemma
        OLLAMA_BASE_URL=http://localhost:11434
    """
    resolved = (os.getenv("EMBEDDING_PROVIDER") or provider).strip().lower()
    if resolved == "ollama":
        model = os.getenv("OLLAMA_EMBEDDING_MODEL") or ollama_model
        base_url = os.getenv("OLLAMA_BASE_URL") or ollama_base_url
        dsp_fallback = EmbeddingGenerator()
        provider_obj = OllamaEmbeddingProvider(
            model=model,
            base_url=base_url,
            fallback=dsp_fallback,
        )
        logger.info(
            "[>] Embedding provider: Ollama (model=%s, url=%s) with DSP fallback",
            model,
            base_url,
        )
        return provider_obj
    else:
        logger.info("[>] Embedding provider: DSP v3.0 (deterministic, zero-dep)")
        return EmbeddingGenerator()


# Singleton
_shared_generator: Optional["EmbeddingGenerator | OllamaEmbeddingProvider"] = None


def get_embedding_generator() -> "EmbeddingGenerator | OllamaEmbeddingProvider":
    """Get singleton instance. Provider chosen via EMBEDDING_PROVIDER env var."""
    global _shared_generator
    if _shared_generator is None:
        logger.info("[>] Initializing Flamehaven embedding provider (singleton)")
        _shared_generator = create_embedding_provider()
    return _shared_generator


def reset_embedding_generator() -> None:
    """Reset singleton (testing)."""
    global _shared_generator
    if _shared_generator is not None:
        _shared_generator.clear_cache()
    _shared_generator = None
    logger.info("[>] Singleton reset")
