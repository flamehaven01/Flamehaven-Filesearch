"""
Chronos-Grid Engine: Hyper-Speed Semantic File Indexing
"""

import array
import logging
import math
from collections import OrderedDict
from dataclasses import dataclass
from operator import mul
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

try:
    import numpy as np

    NUMPY_AVAILABLE = True
except ImportError:
    NUMPY_AVAILABLE = False

try:
    import hnswlib

    HNSW_AVAILABLE = True
except ImportError:
    HNSW_AVAILABLE = False


def quantize(vector: Any) -> Any:
    """
    The vector in one byte per value instead of four, as the index holds it.

    Each vector is scaled by its own largest absolute value. The scale is not
    stored: cosine similarity depends only on the direction of a vector. What is
    quantized already stays as it is.
    """
    if not NUMPY_AVAILABLE:
        peak = max(map(abs, vector))
        scale = 127.0 / peak if peak > 0 else 0.0
        return array.array("b", [round(v * scale) for v in vector])

    vector = np.asarray(vector, dtype=np.float32)
    peak = float(np.abs(vector).max())
    scale = 127.0 / peak if peak > 0 else 0.0
    return np.rint(vector * scale).astype(np.int8)


@dataclass
class ChronosConfig:
    """Configuration for the Chronos-Grid Resonance Matrix."""

    spark_buffer_size: int = 256
    echo_screen_glyphs: int = 512
    time_shards_count: int = 1024
    enable_resonance_telemetry: bool = True
    enable_vector_essence: bool = True
    vector_essence_dimension: int = 384
    enable_vector_quantization: bool = True  # Phase 3.5: Memory optimization
    vector_index_backend: str = "brute"  # "brute" or "hnsw"
    hnsw_m: int = 16
    hnsw_ef_construction: int = 200
    hnsw_ef_search: int = 50


@dataclass
class ChronosStats:
    """Chronicle of Chronos-Grid performance metrics."""

    total_resonance_seeks: int = 0
    spark_buffer_hits: int = 0
    time_shard_hits: int = 0
    echo_screen_rejections: int = 0
    false_positive_echoes: int = 0
    time_shards_scanned: int = 0
    time_shards_skipped: int = 0
    vector_essence_seeks: int = 0

    def resonance_hit_rate(self) -> float:
        """Calculate overall resonance hit rate."""
        if self.total_resonance_seeks == 0:
            return 0.0
        return (
            self.spark_buffer_hits + self.time_shard_hits
        ) / self.total_resonance_seeks


class ChronosGrid:
    """
    Flamehaven Chronos-Grid - Quantum-Resonant Probabilistic Index
    Tuned for hybrid (keyword + vector semantic) file search with < 10ms latency
    """

    def __init__(self, config: Optional[ChronosConfig] = None):
        self.config = config or ChronosConfig()

        # L1: SparkBuffer (OrderedDict for O(1) LRU access)
        self._spark_buffer: OrderedDict = OrderedDict()
        self._spark_buffer_max = self.config.spark_buffer_size

        # L2: EchoScreen (Probabilistic filter - bit array)
        self._echo_screen_size = self.config.echo_screen_glyphs
        self._echo_screen = array.array("B", [0] * self._echo_screen_size)

        # L3: TimeShards (Fragmented Lore repositories)
        self._time_shards_count = self.config.time_shards_count
        self._time_shards: List[List[Tuple[Any, Any]]] = [
            [] for _ in range(self._time_shards_count)
        ]
        self._shard_min_glyph: List[Optional[Any]] = [None] * self._time_shards_count
        self._shard_max_glyph: List[Optional[Any]] = [None] * self._time_shards_count

        # Vector Essence Storage (for semantic search)
        self._vector_essences: List[Any] = []
        # Length of the vectors -> their positions, the vectors as rows, and norms;
        # made by the first search after a change
        self._matrices: Dict[int, Tuple[List[int], Any, Any]] = {}
        self._essence_glyphs: List[Any] = []
        self._vector_index: Dict[Any, int] = {}  # glyph -> position in the above
        self._norms: Dict[Any, float] = {}  # glyph -> length of its vector, no NumPy

        # Optional HNSW index for vector search
        self._hnsw_index = None
        self._hnsw_labels = {}
        self._hnsw_reverse_labels = {}
        self._hnsw_next_label = 0

        # Statistics
        self.stats = ChronosStats()
        self.total_lore_essences = 0

        quant_status = "ON" if self.config.enable_vector_quantization else "OFF"
        logger.info(
            f"[>] Chronos-Grid initialized: "
            f"spark_buffer={self._spark_buffer_max}, "
            f"echo_screen={self._echo_screen_size}, "
            f"time_shards={self._time_shards_count}, "
            f"quantization={quant_status}"
        )

        if self._hnsw_enabled():
            self._init_hnsw_index(self.config.vector_essence_dimension)

    def _hnsw_enabled(self) -> bool:
        return (
            self.config.vector_index_backend == "hnsw"
            and NUMPY_AVAILABLE
            and HNSW_AVAILABLE
        )

    def _init_hnsw_index(self, dim: int) -> None:
        if not self._hnsw_enabled():
            if self.config.vector_index_backend == "hnsw" and not HNSW_AVAILABLE:
                logger.warning("HNSW backend requested but hnswlib is not available")
            return
        self._hnsw_index = hnswlib.Index(space="cosine", dim=dim)
        self._hnsw_index.init_index(
            max_elements=max(1024, self._time_shards_count),
            ef_construction=self.config.hnsw_ef_construction,
            M=self.config.hnsw_m,
        )
        self._hnsw_index.set_ef(self.config.hnsw_ef_search)
        self._hnsw_index.set_num_threads(1)
        logger.info("[>] HNSW index initialized (dim=%d)", dim)

    def _ensure_hnsw_capacity(self, desired: int) -> None:
        if not self._hnsw_index:
            return
        current = self._hnsw_index.get_max_elements()
        if desired <= current:
            return
        new_size = max(desired, current * 2)
        self._hnsw_index.resize_index(new_size)

    def _prepare_vector_for_index(self, vector: Any) -> Any:
        if not isinstance(vector, np.ndarray):
            vector = np.array(vector, dtype=np.float32)
        return vector.astype(np.float32)

    def _gravitas_hash(self, glyph: Any) -> int:
        """Gravitas-aware hashing function for temporal distribution."""
        if isinstance(glyph, int):
            h = glyph
            h ^= h >> 19
            h *= 0xEDD5AD4BB
            h ^= h >> 13
            h *= 0xAC4C1B55
            h ^= h >> 17
            return h & 0x7FFFFFFF
        else:
            # String hashing (modified DJB2)
            h = 5399
            for c in str(glyph):
                h = ((h << 7) + h) + ord(c)
            return h & 0x7FFFFFFF

    def _etch_echo_screen(self, glyph: Any) -> None:
        """Etch a glyph onto the EchoScreen."""
        h = self._gravitas_hash(glyph)
        self._echo_screen[h % self._echo_screen_size] = 1
        self._echo_screen[(h >> 17) % self._echo_screen_size] = 1

    def _scan_echo_screen(self, glyph: Any) -> bool:
        """Scan the EchoScreen for a glyph."""
        h = self._gravitas_hash(glyph)
        return (
            self._echo_screen[h % self._echo_screen_size] == 1
            and self._echo_screen[(h >> 17) % self._echo_screen_size] == 1
        )

    def _map_shard_index(self, glyph: Any) -> int:
        """Map a glyph to its corresponding TimeShard."""
        return self._gravitas_hash(glyph) % self._time_shards_count

    def _quantize_vector(self, vector: Any) -> Any:
        return quantize(vector) if self.config.enable_vector_quantization else vector

    def _dequantize_vector(self, quantized: Any) -> Any:
        """
        Convert a stored vector, or a matrix with one per row, to float32
        vectors of length 1 (NumPy only). Zero vectors stay zero.
        """
        restored = np.asarray(quantized, dtype=np.float32)
        norms = np.linalg.norm(restored, axis=-1, keepdims=True)
        return restored / np.where(norms == 0, 1.0, norms)

    def _upsert_vector(self, glyph: Any, vector_essence: Any) -> None:
        """Insert or update a quantized vector in the in-memory index."""
        quantized = self._quantize_vector(vector_essence)
        self._matrices.clear()
        self._norms.pop(glyph, None)
        v_idx = self._vector_index.get(glyph)
        if v_idx is not None:
            self._vector_essences[v_idx] = quantized
        else:
            self._vector_index[glyph] = len(self._essence_glyphs)
            self._vector_essences.append(quantized)
            self._essence_glyphs.append(glyph)
        self._maybe_update_hnsw(glyph, vector_essence)

    def inject_essence(
        self, glyph: Any, essence: Any, vector_essence: Optional[Any] = None
    ) -> None:
        """
        Inject Lore essence into the Chronos-Grid.

        Args:
            glyph: Unique identifier (e.g., file path)
            essence: File metadata/content summary
            vector_essence: Optional vector embedding for semantic search
        """
        self._etch_echo_screen(glyph)
        self._spark_buffer.pop(glyph, None)  # may hold the previous essence
        shard_idx = self._map_shard_index(glyph)
        time_shard = self._time_shards[shard_idx]

        # Update existing essence
        for i, (k, _v) in enumerate(time_shard):
            if k == glyph:
                time_shard[i] = (glyph, essence)
                if vector_essence is not None:
                    self._upsert_vector(glyph, vector_essence)
                return

        # Binary insertion for sorted state
        left, right = 0, len(time_shard)
        while left < right:
            mid = (left + right) // 2
            if time_shard[mid][0] < glyph:
                left = mid + 1
            else:
                right = mid

        time_shard.insert(left, (glyph, essence))
        self.total_lore_essences += 1

        # Attach vector essence (Phase 3.5: Quantize)
        if vector_essence is not None:
            self._upsert_vector(glyph, vector_essence)

        # Update TimeShard boundaries
        if (
            self._shard_min_glyph[shard_idx] is None
            or glyph < self._shard_min_glyph[shard_idx]
        ):
            self._shard_min_glyph[shard_idx] = glyph
        if (
            self._shard_max_glyph[shard_idx] is None
            or glyph > self._shard_max_glyph[shard_idx]
        ):
            self._shard_max_glyph[shard_idx] = glyph

    def remove_essence(self, glyph: Any) -> None:
        """Remove a glyph with its essence and vector; no effect if unknown."""
        time_shard = self._time_shards[self._map_shard_index(glyph)]
        for i, (k, _v) in enumerate(time_shard):
            if k == glyph:
                del time_shard[i]
                self.total_lore_essences -= 1
                break
        self._spark_buffer.pop(glyph, None)

        self._norms.pop(glyph, None)
        v_idx = self._vector_index.pop(glyph, None)
        if v_idx is not None:
            # The last vector takes the free place
            last_glyph = self._essence_glyphs.pop()
            self._matrices.clear()
            last_vector = self._vector_essences.pop()
            if last_glyph != glyph:
                self._essence_glyphs[v_idx] = last_glyph
                self._vector_essences[v_idx] = last_vector
                self._vector_index[last_glyph] = v_idx

        label = self._hnsw_labels.pop(glyph, None)
        if label is not None:
            del self._hnsw_reverse_labels[label]
            self._hnsw_index.mark_deleted(label)

    def seek_resonance(self, glyph: Any) -> Optional[Any]:
        """
        Seek resonance for a given glyph (keyword search).

        Returns:
            Essence if found, None otherwise
        """
        self.stats.total_resonance_seeks += 1

        # L1: SparkBuffer (O(1))
        if glyph in self._spark_buffer:
            self.stats.spark_buffer_hits += 1
            self._spark_buffer.move_to_end(glyph)
            return self._spark_buffer[glyph]

        # L2: EchoScreen (Fast rejection)
        if not self._scan_echo_screen(glyph):
            self.stats.echo_screen_rejections += 1
            return None

        # L3: Binary search within TimeShard
        shard_idx = self._map_shard_index(glyph)
        time_shard = self._time_shards[shard_idx]

        left, right = 0, len(time_shard) - 1
        while left <= right:
            mid = (left + right) // 2
            mid_glyph, mid_essence = time_shard[mid]

            if mid_glyph == glyph:
                self.stats.time_shard_hits += 1
                self._spark_inject(glyph, mid_essence)
                return mid_essence
            elif mid_glyph < glyph:
                left = mid + 1
            else:
                right = mid - 1

        self.stats.false_positive_echoes += 1
        return None

    def _hnsw_vector_resonance(
        self, query_vector_essence: Any, top_k: int, accept: Optional[Callable] = None
    ) -> List[Tuple[Any, float]]:
        """HNSW index path: ANN lookup via hnswlib."""
        if len(query_vector_essence) != self.config.vector_essence_dimension:
            return []
        # hnswlib raises if it holds fewer vectors than asked for
        available = len(self._hnsw_labels)
        k = min(top_k if accept is None else top_k * 10, available)
        if k == 0:
            return []
        query_vec = self._prepare_vector_for_index(query_vector_essence)
        labels, distances = self._hnsw_index.knn_query(query_vec, k=k)
        results = []
        for label, dist in zip(labels[0], distances[0]):
            glyph = self._hnsw_reverse_labels.get(int(label))
            if glyph is None or (accept is not None and not accept(glyph)):
                continue
            essence = self.seek_resonance(glyph)
            if essence is not None:
                results.append((essence, 1.0 - float(dist)))
        if len(results) < top_k and k < available:
            # Too few of the nearest vectors were accepted: look at all of them
            return self._brute_vector_resonance(query_vector_essence, top_k, accept)
        return results[:top_k]

    def _comparable(self, length: int, accept: Optional[Callable]) -> List[int]:
        """
        Positions of the accepted vectors that have the query's length. Ollama
        vectors and its DSP fallback can differ in length.
        """
        return [
            i
            for i, (glyph, vector) in enumerate(
                zip(self._essence_glyphs, self._vector_essences)
            )
            if len(vector) == length and (accept is None or accept(glyph))
        ]

    def _brute_vector_resonance(
        self, query_vector_essence: Any, top_k: int, accept: Optional[Callable] = None
    ) -> List[Tuple[Any, float]]:
        """Brute-force cosine similarity over stored vectors of the same length."""
        query = self._dequantize_vector(query_vector_essence)
        positions, matrix, norms = self._matrix(len(query))
        if not positions:
            return []
        used = np.flatnonzero(query)  # few: a question has few words
        products = matrix[:, used].astype(np.float32) @ query[used]
        resonance_scores = products / norms

        results: List[Tuple[Any, float]] = []
        for idx in np.argsort(resonance_scores, kind="stable")[::-1]:
            if len(results) == top_k:
                break
            glyph = self._essence_glyphs[positions[idx]]
            if accept is not None and not accept(glyph):
                continue
            essence = self.seek_resonance(glyph)
            if essence is not None:
                results.append((essence, float(resonance_scores[idx])))
        return results

    def _matrix(self, length: int) -> Tuple[List[int], Any, Any]:
        """The vectors of a length: their positions, the rows, and their norms."""
        if length not in self._matrices:
            positions = self._comparable(length, None)
            if not positions:
                return [], None, None
            matrix = np.stack([self._vector_essences[i] for i in positions])
            for i, row in zip(positions, matrix):
                self._vector_essences[i] = row  # not a second copy in memory
            norms = np.sqrt(
                np.einsum(
                    "ij,ij->i", matrix, matrix, dtype=np.float32, casting="same_kind"
                )
            )
            norms[norms == 0] = 1.0
            self._matrices[length] = positions, matrix, norms
        return self._matrices[length]

    def _pure_vector_resonance(
        self, query_vector_essence: Any, top_k: int, accept: Optional[Callable] = None
    ) -> List[Tuple[Any, float]]:
        """
        Brute-force cosine similarity without NumPy. A question fills few places
        of its vector, so only those are multiplied.
        """
        query = list(query_vector_essence)
        used = [i for i, value in enumerate(query) if value]
        weights = [query[i] for i in used]
        query_norm = math.sqrt(sum(map(mul, weights, weights)))
        scored = []
        for idx in self._comparable(len(query), accept):
            glyph, vector = self._essence_glyphs[idx], self._vector_essences[idx]
            if glyph not in self._norms:
                self._norms[glyph] = math.sqrt(sum(map(mul, vector, vector)))
            norm = query_norm * self._norms[glyph]
            values = map(vector.__getitem__, used)
            score = sum(map(mul, weights, values)) / norm if norm > 0 else 0.0
            scored.append((score, idx))
        scored.sort(reverse=True)

        results = []
        for score, idx in scored[:top_k]:
            essence = self.seek_resonance(self._essence_glyphs[idx])
            if essence is not None:
                results.append((essence, score))
        return results

    def seek_vector_resonance(
        self,
        query_vector_essence: Any,
        top_k_resonances: int = 3,
        top_k: Optional[int] = None,
        accept: Optional[Callable[[Any], bool]] = None,
    ) -> List[Tuple[Any, float]]:
        """
        Seek vector resonance for semantic search.

        Args:
            query_vector_essence: Query embedding vector
            top_k_resonances: Number of results to return
            top_k: Optional alias for top_k_resonances to support legacy callers
            accept: Optional test on a glyph; others are left out of the search

        Returns:
            List of (essence, similarity_score) tuples
        """
        if not self._vector_essences:
            return []
        if top_k is not None:
            top_k_resonances = top_k
        self.stats.vector_essence_seeks += 1
        if not NUMPY_AVAILABLE:
            search = self._pure_vector_resonance
        elif self._hnsw_enabled() and self._hnsw_index is not None:
            search = self._hnsw_vector_resonance
        else:
            search = self._brute_vector_resonance
        return search(query_vector_essence, top_k_resonances, accept)

    def _maybe_update_hnsw(self, glyph: Any, vector_essence: Any) -> None:
        if not self._hnsw_enabled():
            return
        if self._hnsw_index is None:
            self._init_hnsw_index(self.config.vector_essence_dimension)
        if self._hnsw_index is None:
            return
        vector = self._prepare_vector_for_index(vector_essence)
        if vector.ndim == 1:
            vector = vector.reshape(1, -1)
        label = self._hnsw_labels.get(glyph)
        if label is None:
            label = self._hnsw_next_label
            self._hnsw_next_label += 1
            self._hnsw_labels[glyph] = label
            self._hnsw_reverse_labels[label] = glyph
        self._ensure_hnsw_capacity(label + 1)
        try:
            self._hnsw_index.add_items(vector, [label])
        except Exception as e:
            logger.debug("HNSW add_items failed for glyph %s: %s", glyph, e)

    def _spark_inject(self, glyph: Any, essence: Any) -> None:
        """Inject glyph-essence pair into SparkBuffer with LRU eviction."""
        if glyph in self._spark_buffer:
            self._spark_buffer.move_to_end(glyph)
        else:
            if len(self._spark_buffer) >= self._spark_buffer_max:
                self._spark_buffer.popitem(last=False)
            self._spark_buffer[glyph] = essence

    def get_stats(self) -> ChronosStats:
        """Get performance statistics."""
        return self.stats

    def reset_stats(self) -> None:
        """Reset statistics."""
        self.stats = ChronosStats()

    def clear(self) -> None:
        """Clear all stored essences."""
        self._spark_buffer.clear()
        self._echo_screen = array.array("B", [0] * self._echo_screen_size)
        self._time_shards = [[] for _ in range(self._time_shards_count)]
        self._shard_min_glyph = [None] * self._time_shards_count
        self._shard_max_glyph = [None] * self._time_shards_count
        self._vector_essences = []
        self._matrices = {}
        self._essence_glyphs = []
        self._vector_index = {}
        self._norms = {}
        self._hnsw_index = None
        self._hnsw_labels = {}
        self._hnsw_reverse_labels = {}
        self._hnsw_next_label = 0
        self.total_lore_essences = 0
        self.reset_stats()
        logger.info("[>] Chronos-Grid cleared")
