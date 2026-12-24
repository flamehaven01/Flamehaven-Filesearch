# Flamehaven Embedding Generator - Gravitas Vectorizer v2.0 (Unified)
# ZERO torch/transformers dependency - Pure algorithmic semantic hashing
# Combines SIDRCE hybrid features + current implementation efficiency
#
# v2.1 patch: EmbeddingProvider abstraction
#   EMBEDDING_PROVIDER=dsp (default, zero-dep, <1ms)
#   EMBEDDING_PROVIDER=ollama (neural quality, requires running Ollama server)
#   OLLAMA_EMBEDDING_MODEL=nomic-embed-text | mxbai-embed-large | etc.

import hashlib
import logging
import math
import os
import re
import threading
from collections import Counter
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

try:
    import numpy as np

    NUMPY_AVAILABLE = True
except ImportError:
    NUMPY_AVAILABLE = False
    logger.warning("NumPy not found. Using pure Python fallback.")


# Only texts with Chinese characters or Japanese kana are split by language
_HAN_OR_KANA = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")


@lru_cache(maxsize=65536)
def _hash_feature(feature: str, dim: int) -> Tuple[int, float]:
    """
    Position and sign of a feature in the vector, from its SHA-256 hash.

    Cached because the same character n-grams come back in every text.
    """
    h = hashlib.sha256(feature.encode("utf-8")).digest()
    # Index from first 4 bytes, sign from next 4 bytes (collision mitigation)
    idx = int.from_bytes(h[:4], "big") % dim
    sign = 1.0 if int.from_bytes(h[4:8], "big") % 2 == 0 else -1.0
    return idx, sign


@lru_cache(maxsize=65536)
def _gram_slot(gram: str, dim: int) -> int:
    """Position of a character n-gram; the negative ones follow the positive ones."""
    # The same numbers as in _hash_feature, taken in one step
    head = int.from_bytes(hashlib.sha256(f"c:{gram}".encode()).digest()[:8], "big")
    return (head >> 32) % dim + dim * (head & 1)


class EmbeddingGenerator:
    """
    Flamehaven Gravitas Vectorizer v2.0 - Unified Implementation

    Architecture: Deterministic Semantic Projection (DSP)
    - Hybrid feature extraction (word tokens + char n-grams)
    - Signed feature hashing (collision mitigation)
    - Differential weighting (semantic precision)
    - LRU caching (performance optimization)

    Zero Dependencies: No torch, no transformers, no model download
    Instant Init: <1ms cold start
    Deterministic: Same text = same vector always
    """

    # Configuration
    VECTOR_DIM = 384
    MAX_TEXT_LENGTH = 512
    CACHE_SIZE = 1024
    # Vectors are kept on disk under this name: change it with the vectors
    MODEL_ID = f"dsp2-{MAX_TEXT_LENGTH}"

    # Feature engineering (SIDRCE optimization)
    CHAR_NGRAM_RANGE = (3, 5)  # 3-5 grams for robustness
    USE_WORD_TOKENS = True
    WORD_WEIGHT = 2.0  # Words more important than n-grams
    CHAR_WEIGHT = 1.0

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
            f"[>] Flamehaven Gravitas Vectorizer v2.0 initialized "
            f"(backend={backend}, dim={self.VECTOR_DIM})"
        )

    def _attuned_text(self, text: str) -> str:
        """
        Normalize text to canonical form.
        Combines current simplicity + SIDRCE robustness.
        """
        if not text:
            return ""

        # Lowercase and strip
        text = text.strip().lower()

        # Collapse whitespace
        text = re.sub(r"\s+", " ", text)

        # Remove noise but keep file-relevant chars (SIDRCE addition)
        text = re.sub(r"[^\w\s\.\-_/]", "", text)

        # Truncate
        if len(text) > self.MAX_TEXT_LENGTH:
            text = text[: self.MAX_TEXT_LENGTH]

        return text

    def _extract_features(self, text: str, lang: str = None) -> List[tuple]:
        """
        Hybrid feature extraction (SIDRCE algorithm) with language-aware tokenization.

        Returns list of (feature, weight) tuples.
        """
        # 1. Word tokens (semantic anchors), language-aware
        features = self._word_features(text, lang)

        # 2. Character n-grams (morphological resilience)
        features += [(f"c:{gram}", self.CHAR_WEIGHT) for gram in self._grams(text)]

        return features

    def _word_features(self, text: str, lang: str = None) -> List[tuple]:
        from .lang_processor import tokenize

        if not self.USE_WORD_TOKENS:
            return []
        words = tokenize(text, lang)
        return [(f"w:{word}", self.WORD_WEIGHT) for word in words if len(word) > 1]

    def _grams(self, text: str) -> List[str]:
        """Character n-grams that are not only whitespace."""
        min_n, max_n = self.CHAR_NGRAM_RANGE
        padded = f" {text} "
        return [
            gram
            for n in range(min_n, max_n + 1)
            for gram in [padded[i : i + n] for i in range(len(padded) - n + 1)]
            if not gram.isspace()
        ]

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

    def _vectorize_text(self, text: str, lang: str = None) -> Any:
        """
        SIDRCE Signed Hashing + Current efficiency.

        Algorithm:
        1. Extract hybrid features (language-aware)
        2. Signed hashing projection (collision mitigation)
        3. L2 normalization
        """
        vector = [0.0] * self.VECTOR_DIM

        # Signed feature hashing (SIDRCE core algorithm)
        for feature, weight in self._word_features(text, lang=lang):
            idx, sign = _hash_feature(feature, self.VECTOR_DIM)
            vector[idx] += sign * weight

        # Whole numbers, so counting first gives the same sums as adding one by one
        slots = Counter(_gram_slot(gram, self.VECTOR_DIM) for gram in self._grams(text))
        for slot, count in slots.items():
            idx = slot % self.VECTOR_DIM
            vector[idx] += (count if idx == slot else -count) * self.CHAR_WEIGHT

        return self._l2_normalize(vector)

    def generate(self, text: str, lang: str = None) -> Optional[Any]:
        """
        Generate semantic vector - instant, deterministic, language-aware.

        Args:
            text: Input text
            lang: ISO 639-1 language code (auto-detected if None)

        Returns:
            384-dimensional numpy array or list
        """
        from .lang_processor import detect_language

        if not text:
            return (
                np.zeros(self.VECTOR_DIM)
                if NUMPY_AVAILABLE
                else [0.0] * self.VECTOR_DIM
            )

        # Normalize
        attuned = self._attuned_text(text)

        # Cache check
        cached = self._essence_cache.get(attuned)
        if cached is not None:
            self._cache_hits += 1
            return cached

        self._cache_misses += 1

        # Detecting the language takes longer than the vector, and only Chinese and
        # Japanese are split differently
        resolved_lang = lang
        if lang is None and _HAN_OR_KANA.search(attuned):
            resolved_lang = detect_language(attuned)

        # Generate vector
        vector = self._vectorize_text(attuned, lang=resolved_lang)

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
    ) -> Any:
        """
        Generate a weighted multimodal vector from text + optional image bytes.
        """
        text_vector = self.generate(text)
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
            "algorithm": "DSP-v2.0",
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

    Replaces DSP v2.0 as the embedding backend when
    EMBEDDING_PROVIDER=ollama is set. Requires a running Ollama server
    with an embeddings-capable model pulled (e.g. nomic-embed-text).

    Quality: ~88-92% similarity (vs DSP 78.7%) at cost of ~5-30ms/call.
    Fully offline — no external API calls. Falls back to DSP on failure.

    Usage:
        EMBEDDING_PROVIDER=ollama
        OLLAMA_EMBEDDING_MODEL=nomic-embed-text   # 768-dim
        OLLAMA_BASE_URL=http://localhost:11434     # default
    """

    DEFAULT_MODEL = "nomic-embed-text"
    CACHE_SIZE = 1024

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        base_url: str = "http://localhost:11434",
        fallback: Optional["EmbeddingGenerator"] = None,
    ):
        self._model = model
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

    def _call_api(self, text: str) -> Optional[Any]:
        """Call Ollama /api/embeddings and return numpy array or None."""
        if not self._requests_available:
            return None
        import requests

        try:
            r = requests.post(
                f"{self._base_url}/api/embeddings",
                json={"model": self._model, "prompt": text},
                timeout=30,
            )
            if r.status_code != 200:
                logger.warning(
                    "[OllamaEmbed] API error %s: %s", r.status_code, r.text[:120]
                )
                return None
            embedding = r.json().get("embedding")
            if not embedding:
                return None
            if NUMPY_AVAILABLE:
                import numpy as np

                vec = np.array(embedding, dtype=np.float32)
                norm = np.linalg.norm(vec)
                if norm > 1e-10:
                    vec = vec / norm
                return vec
            return embedding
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
            test_vec = self._call_api("test")
            if test_vec is not None:
                dim = len(test_vec) if not NUMPY_AVAILABLE else int(test_vec.shape[0])
                self._vector_dim = dim
                logger.info("[OllamaEmbed] Model '%s' ready — dim=%d", self._model, dim)
                return self._vector_dim
        # Fall back to DSP dimension
        self._vector_dim = self._fallback.vector_dim
        return self._vector_dim

    def generate(self, text: str, lang: str = None) -> Any:
        """
        Generate embedding via Ollama, with DSP fallback on failure.

        Caches results in memory (LRU-style, CACHE_SIZE limit).
        After 3 consecutive Ollama failures, switches to DSP for the session.
        """
        if not text:
            return self._fallback.generate(text, lang)

        # If Ollama is confirmed unavailable, use DSP directly
        if self._available is False or self._consecutive_failures >= 3:
            return self._fallback.generate(text, lang)

        # Cache lookup
        prompt = text[:2000]  # Ollama models have context limits
        cache_key = f"{self._model}:{prompt}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._cache_hits += 1
            return cached

        # Lazy probe on first real call
        if self._available is None:
            self._available = self._probe()
            if self._available:
                # Trigger vector_dim discovery
                _ = self.vector_dim

        if not self._available:
            logger.warning(
                "[OllamaEmbed] Ollama unavailable — using DSP fallback. "
                "Start Ollama and pull '%s' to enable neural embeddings.",
                self._model,
            )
            return self._fallback.generate(text, lang)

        # Call API
        self._cache_misses += 1
        vec = self._call_api(prompt)
        if vec is None:
            self._consecutive_failures += 1
            if self._consecutive_failures >= 3:
                logger.warning(
                    "[OllamaEmbed] 3 consecutive failures — session fallback to DSP"
                )
            return self._fallback.generate(text, lang)

        self._consecutive_failures = 0

        # LRU-style cache eviction
        with self._cache_lock:
            if len(self._cache) >= self.CACHE_SIZE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[cache_key] = vec
        return vec

    def generate_image_bytes(self, image_bytes: bytes) -> Any:
        """Image embedding via DSP fallback (Ollama text-only models)."""
        return self._fallback.generate_image_bytes(image_bytes)

    def generate_multimodal(
        self,
        text: str,
        image_bytes: Optional[bytes],
        text_weight: float,
        image_weight: float,
    ) -> Any:
        """Multimodal embedding (neural text + DSP image hash blend)."""
        return self._fallback.generate_multimodal(
            text, image_bytes, text_weight, image_weight
        )

    def batch_generate(self, texts: List[str]) -> List[Any]:
        return [self.generate(t) for t in texts]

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
    ollama_model: str = "nomic-embed-text",
    ollama_base_url: str = "http://localhost:11434",
) -> "EmbeddingGenerator | OllamaEmbeddingProvider":
    """
    Factory that returns the appropriate embedding provider.

    provider="dsp"    — deterministic hash (default, zero-dep, <1ms)
    provider="ollama" — neural quality via local Ollama server (~5-30ms)

    Environment variable overrides:
        EMBEDDING_PROVIDER=ollama
        OLLAMA_EMBEDDING_MODEL=nomic-embed-text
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
        logger.info("[>] Embedding provider: DSP v2.0 (deterministic, zero-dep)")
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
