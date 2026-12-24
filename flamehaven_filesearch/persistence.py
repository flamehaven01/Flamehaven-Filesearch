"""
flamehaven_filesearch/persistence.py
──────────────────────────────────────
Lightweight JSON snapshot persistence for in-memory mode.

Solves the #1 operational pain point: ChronosGrid and _local_store_docs
are fully in-memory — every server restart wipes the index and requires
a full re-ingest.

Design principles:
  • Opt-in via PERSIST_PATH env var (or Config.persist_path)
  • Zero new dependencies (stdlib json + optional numpy for vectors)
  • Save after each upload (append-safe, atomic rename on POSIX)
  • Load on startup: restore docs → read or compute the vectors → refill ChronosGrid
  • No lock files — single-process use case (run one worker: with more, each
    process overwrites what the others saved)
  • A snapshot that cannot be read is renamed, never overwritten

Usage:
    Set in .env:
        PERSIST_PATH=./.flamehaven_data

    The FAS server will automatically:
        - On startup: load all persisted stores
        - On each upload: snapshot the updated store
        - On delete_store: remove persisted files

File layout:
    {PERSIST_PATH}/
        stores/
            {store_name}_docs.json     # list of main docs + chunk atoms;
                                        # characters unsafe in
                                        # file names are %XX-encoded
        vectors-{model}.bin             # vectors of the texts, only to start
                                        # faster; made again if missing
"""

import hashlib
import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = 1
_SUFFIX = "_docs.json"
# Characters that end or change a file name on Linux or Windows
_UNSAFE_CHARS = {ord(c): f"%{ord(c):02X}" for c in '%/\\:*?"<>|'}
_UNSAFE_CHARS.update({code: f"%{code:02X}" for code in range(32)})


class FlamehavenPersistence:
    """
    Snapshot-based persistence for FAS in-memory store.

    Thread safety: not thread-safe (FAS uses single worker by default).
    For several servers, use the PostgreSQL backend instead.
    """

    def __init__(self, persist_path: str):
        self.root = Path(persist_path).expanduser().resolve()
        self._stores_dir = self.root / "stores"
        self._stores_dir.mkdir(parents=True, exist_ok=True)
        for path in self._stores_dir.glob(f"*{_SUFFIX}"):
            if path != self._store_file(self._store_name(path)):
                # saved before names were encoded: the file name is the store name
                path.replace(self._store_file(path.name[: -len(_SUFFIX)]))
        logger.info("[Persist] Root: %s", self.root)

    def _store_file(self, store_name: str) -> Path:
        """Snapshot path of a store, always directly inside the stores folder."""
        return self._stores_dir / f"{store_name.translate(_UNSAFE_CHARS)}{_SUFFIX}"

    @staticmethod
    def _store_name(path: Path) -> str:
        return unquote(path.name[: -len(_SUFFIX)])

    # ── Save ──────────────────────────────────────────────────────────────────

    def save_store(
        self,
        store_name: str,
        docs: List[Dict[str, Any]],
        atoms: Dict[str, Dict[str, Any]],
    ) -> bool:
        """
        Snapshot docs + chunk atoms for one store to JSON.

        Uses atomic write (temp file + rename) where supported.
        Returns False if the snapshot could not be written.
        """
        target = self._store_file(store_name)
        tmp = target.with_suffix(".json.tmp")
        payload = {
            "schema_version": _SCHEMA_VERSION,
            "store_name": store_name,
            "saved_at": time.time(),
            "doc_count": len(docs),
            "atom_count": len(atoms),
            "docs": docs,
            "atoms": atoms,
        }
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                # dumps() uses the C encoder, dump() does not
                f.write(json.dumps(payload, ensure_ascii=False, default=_json_default))
                f.flush()
                os.fsync(f.fileno())
            # Atomic rename (POSIX) / best-effort on Windows
            try:
                os.replace(tmp, target)
            except OSError:
                shutil.move(str(tmp), str(target))
            logger.debug(
                "[Persist] Saved store '%s' — %d docs, %d atoms",
                store_name,
                len(docs),
                len(atoms),
            )
            return True
        except Exception as exc:
            logger.error("[Persist] Failed to save store '%s': %s", store_name, exc)
            if tmp.exists():
                tmp.unlink()
            return False

    # ── Load ──────────────────────────────────────────────────────────────────

    def load_store(
        self, store_name: str
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
        """
        Load persisted docs + atoms for one store.

        Returns ([], {}) if no snapshot exists. Also if it cannot be read: the
        file is then renamed so that the next save does not overwrite it.
        """
        target = self._store_file(store_name)
        if not target.exists():
            return [], {}
        try:
            with open(target, "r", encoding="utf-8") as f:
                payload = json.load(f)
            version = payload.get("schema_version", 0)
            if version != _SCHEMA_VERSION:
                raise ValueError(
                    f"schema version {version}, expected {_SCHEMA_VERSION}"
                )
            docs = payload.get("docs") or []
            atoms = payload.get("atoms") or {}
            logger.info(
                "[Persist] Loaded store '%s' — %d docs, %d atoms",
                store_name,
                len(docs),
                len(atoms),
            )
            return docs, atoms
        except Exception as exc:
            kept = target.with_name(f"{target.name}.unreadable-{time.time_ns()}")
            target.replace(kept)
            logger.error(
                "[Persist] Store '%s' was NOT loaded: %s. Its file is kept as %s",
                store_name,
                exc,
                kept,
            )
            return [], {}

    # ── Discovery ─────────────────────────────────────────────────────────────

    def vector_file(self, model: str, dim: int) -> "Optional[VectorFile]":
        """File with the vectors of the stored texts; None without NumPy."""
        return VectorFile(self.root, model, dim) if np else None

    def has_store(self, store_name: str) -> bool:
        """Whether there is a snapshot of this store."""
        return self._store_file(store_name).exists()

    def list_persisted_stores(self) -> List[str]:
        """Return names of all stores with persisted snapshots."""
        return [
            self._store_name(p) for p in sorted(self._stores_dir.glob(f"*{_SUFFIX}"))
        ]

    # ── Delete ────────────────────────────────────────────────────────────────

    def delete_store(self, store_name: str) -> bool:
        """Remove persisted snapshot for a store. Returns True if file existed."""
        target = self._store_file(store_name)
        if target.exists():
            try:
                target.unlink()
                logger.info("[Persist] Deleted snapshot for store '%s'", store_name)
                return True
            except Exception as exc:
                logger.warning(
                    "[Persist] Failed to delete store '%s': %s", store_name, exc
                )
        return False


class VectorFile:
    """
    Vectors of the stored texts, so that a restart does not compute them again.

    Only a copy: without the file, or for texts that are not in it, the vectors
    are computed. Each row is the hash of a text and its vector. The name of the
    file says how the vectors were made, so others are never read.
    """

    def __init__(self, root: Path, model: str, dim: int):
        self.path = root / f"vectors-{model}.bin"
        self._row = np.dtype([("key", "V16"), ("vector", "<f4", (dim,))])
        self._lock = threading.Lock()
        for other in root.glob("vectors-*.bin"):
            if other != self.path:
                other.unlink()

    @staticmethod
    def key(text: str) -> bytes:
        data = text.encode("utf-8", "surrogatepass")
        return hashlib.blake2b(data, digest_size=16).digest()

    def read(self) -> Dict[bytes, Any]:
        """Hash of a text -> its vector."""
        try:
            size = self.path.stat().st_size
            whole = size - size % self._row.itemsize
            if whole != size:  # stopped while writing: later rows must fit again
                os.truncate(self.path, whole)
            rows = np.fromfile(self.path, dtype=self._row)
        except FileNotFoundError:
            return {}
        except OSError as exc:
            logger.warning("[Persist] Vectors not read, computing them: %s", exc)
            return {}
        return {row["key"].tobytes(): row["vector"] for row in rows}

    def write(self, vectors: Iterable[Tuple[bytes, Any]], append: bool = True) -> None:
        """Add rows, or replace all of them."""
        rows = np.array(list(vectors), dtype=self._row)
        try:
            with self._lock:
                if append:
                    with open(self.path, "ab") as f:
                        f.write(rows.tobytes())
                else:
                    tmp = self.path.with_suffix(".tmp")
                    tmp.write_bytes(rows.tobytes())
                    os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning("[Persist] Vectors not saved: %s", exc)


# ── Module-level helpers ───────────────────────────────────────────────────────


def _json_default(obj: Any) -> Any:
    """JSON serializer for numpy types and non-serializable objects."""
    try:
        import numpy as np

        if isinstance(obj, (np.integer,)):
            return int(obj)
        if isinstance(obj, (np.floating,)):
            return float(obj)
        if isinstance(obj, np.ndarray):
            return obj.tolist()
    except ImportError:
        pass
    # Fallback: stringify unknown types
    return str(obj)


def get_persistence(
    persist_path: Optional[str] = None,
) -> Optional[FlamehavenPersistence]:
    """
    Factory — returns a FlamehavenPersistence if PERSIST_PATH is configured,
    otherwise None (persistence disabled).

    Args:
        persist_path: Override path. If None, reads PERSIST_PATH env var.

    Returns:
        FlamehavenPersistence instance or None.
    """
    resolved = persist_path or os.getenv("PERSIST_PATH", "").strip()
    if not resolved:
        return None
    try:
        p = FlamehavenPersistence(resolved)
        logger.info("[Persist] Enabled — path: %s", p.root)
        return p
    except Exception as exc:
        logger.warning("[Persist] Could not initialize at '%s': %s", resolved, exc)
        return None
