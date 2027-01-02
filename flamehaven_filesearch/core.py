"""
FLAMEHAVEN FileSearch - Open Source Semantic Document Search
Fast, simple, and transparent file search powered by Google Gemini
Now enhanced with Chronos-Grid (hyper-speed indexing) and
Intent-Refiner (query optimization)
"""

import logging
import os
import threading
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    from google import genai as google_genai
except ImportError:  # pragma: no cover - optional dependency
    google_genai = None

from .config import Config
from .engine import ChronosConfig, ChronosGrid, GravitasPacker, IntentRefiner
from .engine.quality_gate import SearchQualityGate, SearchMetaLearner
from .engine.llm_providers import AbstractLLMProvider, create_llm_provider
from .engine.embedding_generator import (
    EmbeddingGenerator,
    create_embedding_provider,
    get_embedding_generator,
)
from .multimodal import VisionModal, get_multimodal_processor
from .persistence import FlamehavenPersistence, VectorFile, get_persistence
from .storage import MemoryMetadataStore, create_metadata_store
from .vector_store import create_vector_store
from ._documents import DocumentMixin
from ._ingest import IngestMixin
from ._passages import PassageMixin
from ._retrieval import RetrievalMixin
from ._search_local import LocalSearchMixin
from ._search_cloud import CloudSearchMixin

logger = logging.getLogger(__name__)


class _SavedVectors:
    """Vectors while the stores are loaded: from the file, else computed."""

    def __init__(self, file: Optional[VectorFile], generator: Any) -> None:
        self._file = file
        self._generator = generator
        self._saved = file.read() if file else {}
        self._used: Dict[bytes, Any] = {}

    def generate(self, text: str) -> Any:
        if self._file is None:
            return self._generator.generate(text)
        key = VectorFile.key(text)
        vector = self._saved.get(key)
        if vector is None:
            vector = self._generator.generate(text)
        if len(vector) == self._file.dim:
            self._used[key] = vector
        return vector

    def tidy(self) -> None:
        """Leave in the file what the stores need, no more and no less."""
        if self._file and self._used.keys() != self._saved.keys():
            self._file.write(self._used.items(), append=False)


class FlamehavenFileSearch(
    IngestMixin,
    RetrievalMixin,
    LocalSearchMixin,
    CloudSearchMixin,
    PassageMixin,
    DocumentMixin,
):
    """
    FLAMEHAVEN FileSearch - Open source semantic document search

    Examples:
        >>> searcher = FlamehavenFileSearch()
        >>> result = searcher.upload_file("document.pdf")
        >>> answer = searcher.search("What are the key findings?")
        >>> print(answer['answer'])
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        config: Optional[Config] = None,
        allow_offline: bool = False,
        vision_modal: Optional[VisionModal] = None,
        keep_documents_here: bool = False,
    ):
        """
        With a Gemini key the documents go to Google's own file search, unless
        `allow_offline`. `keep_documents_here` stores and searches them here as with
        any other model: Gemini gets the passages that were found and writes the
        answer. The API server works like that.
        """
        self.config = config or Config(api_key=api_key)

        # The API searches and uploads in worker threads. _index_lock guards the
        # in-memory index; _save_lock keeps snapshots in order and is always
        # taken first.
        self._index_lock = threading.RLock()
        self._save_lock = threading.RLock()

        # Provider-RAG mode: local retrieval, and a language model that reads it
        self._use_provider_rag: bool = self.config.llm_provider.lower() != "gemini"
        self._llm_provider: Optional[AbstractLLMProvider] = None
        if self._use_provider_rag:
            self._llm_provider = create_llm_provider(self.config)
        elif keep_documents_here and self.config.api_key:
            try:
                self._llm_provider = create_llm_provider(self.config)
                self._use_provider_rag = True
            except ImportError as exc:
                logger.warning("Answers will be passages, not written: %s", exc)

        self._use_native_client = (
            bool(google_genai)
            and not allow_offline
            and not keep_documents_here
            and not self._use_provider_rag
            and bool(self.config.api_key)
        )

        # Validate config — API key only required for Gemini cloud mode
        self.config.validate(require_api_key=not (allow_offline or keep_documents_here))

        self._local_store_docs: Dict[str, List[Dict[str, str]]] = {}
        self._metadata_store = None
        self.client = None

        if self._use_provider_rag and self._llm_provider:
            mode_label = self._llm_provider.provider_name
        elif self._use_native_client:
            self.client = google_genai.Client(api_key=self.config.api_key)
            mode_label = "google-genai"
        else:
            mode_label = "local-fallback"
            logger.warning("No language model: answers are the best passages")

        self.stores: Dict[str, str] = {}  # Track remote IDs or local handles

        # PostgreSQL holds the documents; they are searched in memory
        self._database: Any = None
        # store_name -> state of the store in the database when it was last loaded
        self._db_revisions: Dict[str, Any] = {}
        # store_name -> uri -> id of the row that is in memory
        self._db_ids: Dict[str, Dict[str, int]] = {}
        if not self._use_native_client:
            self._metadata_store = MemoryMetadataStore(self._local_store_docs)
            if self.config.postgres_enabled:
                self._database = create_metadata_store(self.config)

        # Persistence layer (opt-in via PERSIST_PATH env var)
        self._persistence: Optional[FlamehavenPersistence] = None
        persist_path = self.config.persist_path or os.getenv("PERSIST_PATH", "").strip()
        # Where nothing is saved in the folder, it must not be locked either
        if persist_path and self._database:
            logger.warning("PERSIST_PATH is not used: PostgreSQL holds the documents")
        elif persist_path and self._use_native_client:
            logger.warning(
                "PERSIST_PATH is not used: Google holds the documents, and after a "
                "restart this program no longer knows its stores"
            )
        else:
            self._persistence = get_persistence(persist_path)

        # Use config-driven provider if specified; fall back to env-driven singleton
        _emb_provider = getattr(self.config, "embedding_provider", "dsp")
        _emb_model = getattr(self.config, "ollama_embedding_model", "embeddinggemma")
        if _emb_provider != "dsp":
            self.embedding_generator = create_embedding_provider(
                provider=_emb_provider,
                ollama_model=_emb_model,
                ollama_base_url=getattr(
                    self.config, "ollama_base_url", "http://localhost:11434"
                ),
            )
        else:
            self.embedding_generator = get_embedding_generator()
        self.multimodal_processor = get_multimodal_processor(
            self.config, vision_modal=vision_modal
        )
        self.vector_store = create_vector_store(
            self.config,
            self.embedding_generator.vector_dim,
            self.embedding_generator.MODEL_ID,
        )
        chronos_config = ChronosConfig(
            vector_index_backend=self.config.vector_index_backend,
            hnsw_m=self.config.vector_hnsw_m,
            hnsw_ef_construction=self.config.vector_hnsw_ef_construction,
            hnsw_ef_search=self.config.vector_hnsw_ef_search,
            vector_essence_dimension=self.embedding_generator.vector_dim,
        )
        self.chronos_grid = ChronosGrid(config=chronos_config)
        # Optional non-neural query expansion (DSP recall lever). Off unless
        # config.query_expansion_path points to a JSON synonym map.
        from .engine.query_expansion import load_query_expander

        _expander = load_query_expander(
            getattr(self.config, "query_expansion_path", None),
            max_extra=getattr(self.config, "query_expansion_max_extra", 6),
        )
        self.intent_refiner = IntentRefiner(expander=_expander)
        self.gravitas_packer = GravitasPacker()

        # KnowledgeAtom chunk store: store_name -> {atom_uri -> doc}
        self._atom_store_docs: Dict[str, Dict[str, Any]] = {}
        # BM25 per store: store_name -> (BM25, uri_map)
        self._bm25_indices: Dict[str, Any] = {}
        # store_name -> uri -> (doc, its word counts), reused while doc is the same
        self._bm25_counts: Dict[str, Dict[str, Any]] = {}
        # store_name -> uri of a document -> the word counts of its chunks
        self._bm25_parts: Dict[str, Dict[str, Any]] = {}
        self._bm25_asked: Dict[str, Dict[str, str]] = {}
        # store_name -> uri -> position in the store's documents
        self._doc_positions: Dict[str, Dict[str, int]] = {}
        # Stores needing BM25 rebuild before next hybrid search
        self._bm25_dirty: Set[str] = set()
        # How sure a result is, and which kind of search a store needs
        self._quality_gate = SearchQualityGate()
        self._meta_learner = SearchMetaLearner()
        self._meta_alpha: Dict[str, float] = {}

        if self._database:
            for store_name in self._database.list_store_names():
                self._sync_from_database(store_name)

        if not self._use_native_client and "default" not in self.stores:
            self.create_store("default")

        # The vectors of a model only if it answers now: its name then stands for
        # vectors of this length, and a substitute has another one and is not kept
        self._vector_file: Optional[VectorFile] = None
        if self._persistence and (
            type(self.embedding_generator) is EmbeddingGenerator
            or getattr(self.embedding_generator, "KNOWS_MEANING", False) is True
            and self.embedding_generator.vector_dim != EmbeddingGenerator.VECTOR_DIM
        ):
            self._vector_file = self._persistence.vector_file(
                self.embedding_generator.MODEL_ID, self.embedding_generator.vector_dim
            )

        # Restore persisted stores on startup (if PERSIST_PATH is set)
        if self._persistence and not self._use_native_client:
            self._restore_from_persistence()

        if self.vector_store and self.vector_store.outdated():
            self._renew_vector_store()

        logger.info(
            "FLAMEHAVEN FileSearch initialized with model: %s (mode=%s)",
            self.config.default_model,
            mode_label,
        )
        logger.info(
            "[>] Advanced components initialized: Chronos-Grid, "
            "Intent-Refiner, Gravitas-Packer, EmbeddingGenerator"
        )

    def close(self) -> None:
        """Let another process use PERSIST_PATH; do not upload or delete after it."""
        if self._persistence:
            with self._save_lock:
                self._persistence.release()
                self._persistence = None

    def _resolve_vector_backend(self, override: Optional[str]) -> str:
        backend = (override or "auto").strip().lower()
        if backend in {"auto", "default", ""}:
            return "postgres" if self.vector_store else "memory"
        if backend in {"memory", "chronos"}:
            return "memory"
        if backend == "postgres":
            return "postgres" if self.vector_store else "memory"
        return "memory"

    def create_store(self, name: str = "default") -> str:
        """Create a file search store. Returns store resource name."""
        if name in self.stores:
            logger.info("Store '%s' already exists", name)
            return self.stores[name]

        if self._use_native_client:
            try:
                store = self.client.file_search_stores.create()
                self.stores[name] = store.name
                logger.info("Created store '%s': %s", name, store.name)
                if self.vector_store:
                    self.vector_store.ensure_store(name)
                return store.name
            except Exception as e:
                logger.error("Failed to create store '%s': %s", name, e)
                raise

        if self._database:
            self._database.ensure_store(name)
        store_id = f"local://{name}"
        self.stores[name] = store_id
        self._local_store_docs.setdefault(name, [])
        if self._metadata_store:
            self._metadata_store.ensure_store(name)
        if self.vector_store:
            self.vector_store.ensure_store(name)
        # So that it exists after a restart, even if nothing is uploaded
        if self._persistence and not self._persistence.has_store(name):
            self._snapshot_store(name)
        logger.info("Created local store '%s' (fallback mode)", name)
        return store_id

    def list_stores(self) -> Dict[str, str]:
        """Return a copy of the store name -> resource ID mapping."""
        if self._database:
            try:
                names = self._database.list_store_names()
            except Exception as e:
                logger.warning("Database not read, listing known stores: %s", e)
            else:
                for name in {*names, *self.stores}:
                    self._sync_from_database(name)
        return self.stores.copy()

    def delete_store(self, store_name: str) -> Dict[str, Any]:
        """Delete a store and all associated resources."""
        if store_name not in self.stores:
            return {"status": "error", "message": f"Store '{store_name}' not found"}

        if self._use_native_client:
            try:
                self.client.file_search_stores.delete(name=self.stores[store_name])
                del self.stores[store_name]
                if self.vector_store:
                    self.vector_store.delete_store(store_name)
                logger.info("Deleted store: %s", store_name)
                return {"status": "success", "store": store_name}
            except Exception as e:
                logger.error("Failed to delete store '%s': %s", store_name, e)
                return {"status": "error", "message": str(e)}

        with self._save_lock, self._index_lock:
            if self._database:
                self._database.delete_store(store_name)
            self._forget_store(store_name)
            if self.vector_store:
                self.vector_store.delete_store(store_name)
            # Remove persisted snapshot
            if self._persistence:
                self._persistence.delete_store(store_name)
        logger.info("Deleted local store: %s", store_name)
        return {"status": "success", "store": store_name}

    def _forget_store(self, store_name: str) -> None:
        """Remove a store from memory."""
        with self._index_lock:
            for doc in self._local_store_docs.pop(store_name, []):
                self.chronos_grid.remove_essence(doc.get("uri"))
            for uri in self._atom_store_docs.pop(store_name, {}):
                self.chronos_grid.remove_essence(uri)
            self.stores.pop(store_name, None)
            self._bm25_indices.pop(store_name, None)
            self._bm25_counts.pop(store_name, None)
            self._bm25_parts.pop(store_name, None)
            self._bm25_asked.pop(store_name, None)
            self._doc_positions.pop(store_name, None)
            self._bm25_dirty.discard(store_name)
            self._db_revisions.pop(store_name, None)
            self._db_ids.pop(store_name, None)

    def _remove_chunks(self, store_name: str, uri: str) -> None:
        """Remove the chunks of one document from memory."""
        atoms = self._atom_store_docs.setdefault(store_name, {})
        for old in [u for u in atoms if u.startswith(f"{uri}#")]:
            del atoms[old]
            self.chronos_grid.remove_essence(old)

    def _sync_from_database(self, store_name: str) -> None:
        """Load what changed in a store: saved before a restart or by another server.

        If the database does not answer, what is in memory stays in use.
        """
        if not self._database:
            return
        with self._index_lock:
            try:
                revision = self._database.revision(store_name)
                if revision is None:
                    if store_name in self.stores:
                        self._forget_store(store_name)
                    return
                if self._db_revisions.get(store_name) == revision:
                    return
                known = self._db_ids.get(store_name, {})
                ids = self._database.doc_ids(store_name)
                changed = [i for uri, i in ids.items() if known.get(uri) != i]
                docs = self._database.get_docs(store_name, changed) if changed else []
            except Exception as e:
                logger.warning("Database not read, using what is in memory: %s", e)
                return
            self.stores.setdefault(store_name, f"local://{store_name}")
            stale = {d["uri"] for d in docs} | (known.keys() - ids.keys())
            for uri in stale:
                self._remove_chunks(store_name, uri)
                self.chronos_grid.remove_essence(uri)
            in_memory = self._local_store_docs.setdefault(store_name, [])
            in_memory[:] = [d for d in in_memory if d.get("uri") not in stale]
            for doc in docs:
                del doc["id"]
                self._restore_store_atoms(store_name, doc.pop("atoms"))
            self._restore_store_docs(store_name, docs)
            self._db_ids[store_name] = ids
            self._db_revisions[store_name] = revision
            self._bm25_dirty.add(store_name)

    def _renew_vector_store(self) -> None:
        """Compute the vectors in PostgreSQL again, all of them in one transaction."""
        logger.warning("Vectors in PostgreSQL are of another kind, computing them anew")

        def stores():
            for name, docs in self._local_store_docs.items():
                parts = {doc["uri"]: doc for doc in docs}
                parts.update(self._atom_store_docs.get(name, {}))
                rows = [self._vector_row(uri, d, name) for uri, d in parts.items()]
                yield name, [row for row in rows if row]

        self.vector_store.replace_all(stores())

    # ── Persistence helpers ────────────────────────────────────────────────────

    def _inject_into_chronos(
        self,
        uri: str,
        doc: Dict[str, Any],
        store_name: str = "",
        vectors: Optional["_SavedVectors"] = None,
    ) -> None:
        """Inject the doc with the vector of its content into ChronosGrid."""
        row = self._vector_row(uri, doc, store_name, vectors)
        if row:
            uri, vec, essence = row
            self.chronos_grid.inject_essence(uri, essence, vec)

    def _vector_row(
        self,
        uri: str,
        doc: Dict[str, Any],
        store_name: str,
        vectors: Optional["_SavedVectors"] = None,
    ) -> Optional[Tuple[str, Any, Dict[str, Any]]]:
        """A doc or chunk as the vector indexes hold it: uri, vector, essence."""
        content = (doc.get("content") or "")[:2000]
        if not (content and uri):
            return None
        essence = {
            "file_name": doc.get("title", ""),
            "store": store_name,
            "uri": uri,
            **(doc.get("metadata") or {}),
        }
        return uri, (vectors or self.embedding_generator).generate(content), essence

    def _restore_store_docs(
        self,
        store_name: str,
        docs: List[Dict[str, Any]],
        vectors: Optional["_SavedVectors"] = None,
    ) -> int:
        """Merge persisted docs into _local_store_docs; return count added."""
        existing = self._local_store_docs.setdefault(store_name, [])
        existing_uris = {d.get("uri") for d in existing}
        added = 0
        for doc in docs:
            uri = doc.get("uri")
            if uri not in existing_uris:
                existing.append(doc)
                existing_uris.add(uri)
                resolved_uri = uri or doc.get("metadata", {}).get("file_path", "")
                self._inject_into_chronos(resolved_uri, doc, store_name, vectors)
                added += 1
        return added

    def _restore_store_atoms(
        self,
        store_name: str,
        atoms: Dict[str, Any],
        vectors: Optional["_SavedVectors"] = None,
    ) -> int:
        """Merge persisted atoms into _atom_store_docs; return count added."""
        atom_map = self._atom_store_docs.setdefault(store_name, {})
        added = 0
        for atom_uri, atom in atoms.items():
            if atom_uri not in atom_map:
                atom_map[atom_uri] = atom
                self._inject_into_chronos(atom_uri, atom, store_name, vectors)
                added += 1
        return added

    def _restore_from_persistence(self) -> int:
        """Load all persisted store snapshots back into memory on startup.

        Returns total number of documents restored.
        """
        if not self._persistence:
            return 0

        total_restored = 0
        vectors = _SavedVectors(self._vector_file, self.embedding_generator)
        for store_name in self._persistence.list_persisted_stores():
            docs, atoms = self._persistence.load_store(store_name)
            if not self._persistence.has_store(store_name):  # unreadable, set aside
                continue

            if store_name not in self.stores:
                self.create_store(store_name)

            total_restored += self._restore_store_docs(store_name, docs, vectors)
            total_restored += self._restore_store_atoms(store_name, atoms, vectors)
            self._bm25_dirty.add(store_name)
        vectors.tidy()

        if total_restored > 0:
            logger.info(
                "[Persist] Restored %d documents across %d stores",
                total_restored,
                len(self._persistence.list_persisted_stores()),
            )
        return total_restored

    def _snapshot_store(self, store_name: str) -> Optional[bool]:
        """
        Persist current state of one store. Called after each upload.

        Returns None if persistence is off, else whether the store was saved.
        """
        if not self._persistence or self._use_native_client:
            return None
        with self._save_lock:
            with self._index_lock:
                if store_name not in self.stores:  # deleted meanwhile
                    return None
                docs = list(self._local_store_docs.get(store_name, []))
                atoms = dict(self._atom_store_docs.get(store_name, {}))
            return self._persistence.save_store(store_name, docs, atoms)

    def get_metrics(self) -> Dict[str, Any]:
        """Return metrics from all engine components."""
        return {
            "stores_count": len(self.stores),
            "stores": list(self.stores.keys()),
            "config": self.config.to_dict(),
            "vector_store": (
                self.vector_store.get_stats()
                if self.vector_store
                else {"backend": "memory"}
            ),
            "chronos_grid": {
                "indexed_files": self.chronos_grid.total_lore_essences,
                "stats": {
                    "total_seeks": self.chronos_grid.stats.total_resonance_seeks,
                    "spark_buffer_hits": self.chronos_grid.stats.spark_buffer_hits,
                    "time_shard_hits": self.chronos_grid.stats.time_shard_hits,
                    "hit_rate": self.chronos_grid.stats.resonance_hit_rate(),
                },
            },
            "intent_refiner": self.intent_refiner.get_stats(),
            "gravitas_packer": self.gravitas_packer.get_stats(),
            "embedding_generator": self.embedding_generator.get_cache_stats(),
        }
