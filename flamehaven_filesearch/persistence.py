"""
Keeps the documents of the in-memory mode in PERSIST_PATH.

Layout:
    {PERSIST_PATH}/
        stores/{name}_docs.db   # SQLite: the documents and chunks of one store
        .lock                   # locked while a process uses the folder
        vectors-{model}-int8.bin   # vectors of the texts, only to start
                                   # faster; made again if missing

- A save writes only what changed since the last one, in one transaction: after a
  crash the store is as it was after the last complete save.
- A file that cannot be read is renamed, never overwritten.
- For one process: each one would overwrite what the others saved. So the first one
  locks the folder, and the others get PersistPathInUse. The operating system ends
  the lock with the process, also after a crash; the file `.lock` stays and means
  nothing by itself.
- Stores of v1.7.0 and older ({name}_docs.json) are taken over at the first start.
"""

import errno
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
import weakref
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple
from urllib.parse import unquote

from .engine.chronos_grid import quantize

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]
    import msvcrt

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = 1
_SUFFIX = "_docs.db"
_OLD_SUFFIX = "_docs.json"
# Characters that end or change a file name on Linux or Windows
_UNSAFE_CHARS = {ord(c): f"%{ord(c):02X}" for c in '%/\\:*?"<>|'}
_UNSAFE_CHARS.update({code: f"%{code:02X}" for code in range(32)})

_Docs = List[Dict[str, Any]]
_Atoms = Dict[str, Dict[str, Any]]


class _Saved(NamedTuple):
    """What the file of a store holds, to find out what changed since."""

    token: str  # also in the file, new with each save
    docs: _Docs
    atoms: _Atoms


# errno EDEADLOCK of Windows
_WINDOWS_LOCKED = 36


class PersistPathInUse(RuntimeError):
    """Another process keeps its documents in this PERSIST_PATH."""


class _FolderLock:
    """
    Keeps other processes out of a folder while an object here uses it.

    Objects of one process share the lock. It ends with the last of them or with
    the process.
    """

    _held: "Dict[Path, _FolderLock]" = {}
    _guard = threading.RLock()  # a finalizer can run while this thread holds it
    # Windows keeps others from reading what is locked, so it is not the text
    _BYTE = 1 << 20

    def __init__(self, file: Optional[int]) -> None:
        self.file = file
        self.users = 0

    @classmethod
    def take(cls, folder: Path, user: object) -> "weakref.finalize":
        """Lock the folder until `user` is gone or the result is called."""
        with cls._guard:
            lock = cls._held.get(folder)
            if lock is None:
                lock = cls._held[folder] = cls(cls._open(folder))
            lock.users += 1
            return weakref.finalize(user, cls._leave, folder, lock)

    @classmethod
    def _leave(cls, folder: Path, lock: "_FolderLock") -> None:
        with cls._guard:
            lock.users -= 1
            if not lock.users and cls._held.get(folder) is lock:
                del cls._held[folder]
                if lock.file is not None:
                    os.close(lock.file)  # unlocks

    @classmethod
    def _open(cls, folder: Path) -> Optional[int]:
        path = folder / ".lock"
        try:
            file = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            if isinstance(exc, PermissionError) and path.exists():
                raise PersistPathInUse(
                    f"PERSIST_PATH {folder} belongs to another user: whether a "
                    f"process uses it cannot be seen, because {path} cannot be "
                    "opened. Run as that user, or use another folder."
                ) from None
            logger.warning("[Persist] %s is not locked: %s", folder, exc)
            return None
        try:
            if fcntl:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                os.lseek(file, cls._BYTE, os.SEEK_SET)
                msvcrt.locking(file, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            os.lseek(file, 0, os.SEEK_SET)
            owner = os.read(file, 20)
            os.close(file)
            if exc.errno not in (errno.EACCES, errno.EAGAIN, _WINDOWS_LOCKED):
                # a file system without locks: as it was before there was one
                logger.warning("[Persist] %s is not locked: %s", folder, exc)
                return None
            process = f" (process {owner.decode()})" if owner.isdigit() else ""
            raise PersistPathInUse(
                f"PERSIST_PATH {folder} is in use by another process{process}. Two "
                "would overwrite each other's documents: stop that one, send the "
                "files to its API, or use another folder."
            ) from None
        try:
            os.lseek(file, 0, os.SEEK_SET)
            os.truncate(file, 0)
            os.write(file, str(os.getpid()).encode())
        except OSError:  # only for the message above
            pass
        return file

    @classmethod
    def _forget(cls) -> None:
        """A forked child has copies of the locks, which would outlive the parent."""
        for lock in cls._held.values():
            if lock.file is not None:
                os.close(lock.file)
                lock.file = None
        cls._held = {}
        cls._guard = threading.RLock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_FolderLock._forget)


class FlamehavenPersistence:
    """
    Saves and loads the stores of the in-memory mode.

    Not thread-safe. A document that was given to save_store() must not be changed
    in place: it is saved again only if it is another object.
    """

    def __init__(self, persist_path: str):
        self.root = Path(persist_path).expanduser().resolve()
        self._saved: Dict[str, _Saved] = {}
        self._stores_dir = self.root / "stores"
        self._stores_dir.mkdir(parents=True, exist_ok=True)
        # Call it to let another process use the folder; saves must have ended
        self.release = _FolderLock.take(self.root, self)
        for path in self._stores_dir.glob(f"*{_OLD_SUFFIX}"):
            name = path.name[: -len(_OLD_SUFFIX)]
            if path != self._old_file(unquote(name)):
                # saved before names were encoded: the file name is the store name
                path.replace(self._old_file(name))
        logger.info("[Persist] Root: %s", self.root)

    def _store_file(self, store_name: str) -> Path:
        """File of a store, always directly inside the stores folder."""
        name = store_name.translate({**_UNSAFE_CHARS, ord("^"): "%5E"})
        # Windows and macOS do not tell "Team" from "team"
        name = "".join(c if c == c.lower() else f"^{c}" for c in name)
        return self._stores_dir / f"{name}{_SUFFIX}"

    def _old_file(self, store_name: str) -> Path:
        """File of a store that v1.7.0 or an older version wrote."""
        return self._stores_dir / f"{store_name.translate(_UNSAFE_CHARS)}{_OLD_SUFFIX}"

    # ── Save ──────────────────────────────────────────────────────────────────

    def save_store(self, store_name: str, docs: _Docs, atoms: _Atoms) -> bool:
        """
        Write what changed in a store since it was last saved or loaded.

        Returns False if that failed; the next save then makes up for it.
        """
        path = self._store_file(store_name)
        try:
            try:
                self._saved[store_name] = self._write(store_name, path, docs, atoms)
            except sqlite3.OperationalError:  # no space, no permission, ...
                raise
            except sqlite3.DatabaseError as exc:  # the file was damaged meanwhile
                self._set_aside(path, exc)
                self._saved[store_name] = self._write(store_name, path, docs, atoms)
            return True
        except Exception as exc:
            logger.error("[Persist] Failed to save store '%s': %s", store_name, exc)
            return False

    def _write(self, name: str, path: Path, docs: _Docs, atoms: _Atoms) -> _Saved:
        with closing(sqlite3.connect(str(path), isolation_level=None)) as db:
            db.execute("PRAGMA secure_delete = ON")  # no old text in the file
            db.execute("BEGIN IMMEDIATE")  # undone by close() if anything fails
            db.execute("CREATE TABLE IF NOT EXISTS state (version INTEGER, token TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS docs (id INTEGER PRIMARY KEY, data)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS atoms "
                "(id INTEGER PRIMARY KEY, uri TEXT UNIQUE, data)"
            )
            old = self._saved.get(name)
            if not old or db.execute("SELECT token FROM state").fetchone() != (
                old.token,
            ):  # new, or not written by this object: write everything
                old = _Saved("", [], {})
                db.execute("DELETE FROM docs")
                db.execute("DELETE FROM atoms")

            db.execute("DELETE FROM docs WHERE id >= ?", (len(docs),))
            db.executemany(
                "INSERT OR REPLACE INTO docs VALUES (?, ?)",
                (
                    (i, _to_json(doc))
                    for i, doc in enumerate(docs)
                    if i >= len(old.docs) or old.docs[i] is not doc
                ),
            )
            db.executemany(
                "DELETE FROM atoms WHERE uri = ?",
                ((k,) for k, atom in old.atoms.items() if atoms.get(k) is not atom),
            )
            db.executemany(
                "INSERT INTO atoms (uri, data) VALUES (?, ?)",
                (
                    (uri, _to_json(atom))
                    for uri, atom in atoms.items()
                    if old.atoms.get(uri) is not atom
                ),
            )
            token = uuid.uuid4().hex
            db.execute("DELETE FROM state")
            db.execute("INSERT INTO state VALUES (?, ?)", (_SCHEMA_VERSION, token))
            db.execute("COMMIT")
        return _Saved(token, list(docs), dict(atoms))

    # ── Load ──────────────────────────────────────────────────────────────────

    def load_store(self, store_name: str) -> Tuple[_Docs, _Atoms]:
        """
        Load the documents and chunks of a store.

        Returns ([], {}) if it is not there. Also if it cannot be read: the file is
        then renamed so that the next save does not overwrite it.
        """
        path = self._store_file(store_name)
        old_file = self._old_file(store_name)
        if path.exists() and self._never_saved(path):
            logger.warning("[Persist] %s: its first save was not finished", path)
            path.unlink()
        if old_file.exists():
            try:
                docs, atoms = _read_old(old_file)
            except Exception as exc:
                self._set_aside(old_file, exc)
            else:
                if not path.exists() and not self.save_store(store_name, docs, atoms):
                    return docs, atoms  # still in the old file, for the next start
                try:
                    taken_over = self._read(path)[1:] == (docs, atoms)
                except Exception:
                    taken_over = False
                if taken_over:
                    old_file.unlink()
                else:
                    self._set_aside(old_file, f"{path.name} is used instead")
        if not path.exists():
            return [], {}
        try:
            saved = self._read(path)
        except Exception as exc:
            self._set_aside(path, exc)
            return [], {}
        self._saved[store_name] = saved
        logger.info(
            "[Persist] Loaded store '%s': %d docs, %d atoms",
            store_name,
            len(saved.docs),
            len(saved.atoms),
        )
        return list(saved.docs), dict(saved.atoms)

    @staticmethod
    def _never_saved(path: Path) -> bool:
        """Whether the process stopped during the first save of a store."""
        try:
            with closing(sqlite3.connect(str(path))) as db:  # undoes that save
                return not db.execute("SELECT 1 FROM sqlite_master").fetchone()
        except sqlite3.Error:
            return False

    @staticmethod
    def _read(path: Path) -> _Saved:
        with closing(sqlite3.connect(str(path), isolation_level=None)) as db:
            (problem,) = db.execute("PRAGMA quick_check(1)").fetchone()
            if problem != "ok":
                raise ValueError(problem)
            version, token = db.execute("SELECT version, token FROM state").fetchone()
            if version != _SCHEMA_VERSION:
                raise ValueError(
                    f"schema version {version}, expected {_SCHEMA_VERSION}"
                )
            docs = db.execute("SELECT data FROM docs ORDER BY id")
            atoms = db.execute("SELECT uri, data FROM atoms ORDER BY id").fetchall()
            return _Saved(
                token,
                _from_json(data for (data,) in docs),
                dict(zip((u for u, _ in atoms), _from_json(d for _, d in atoms))),
            )

    @staticmethod
    def _set_aside(path: Path, reason: object) -> None:
        """Rename a file instead of losing it."""
        kept = path.with_name(f"{path.name}.unreadable-{time.time_ns()}")
        path.replace(kept)
        logger.error(
            "[Persist] %s was NOT loaded: %s. It is kept as %s", path, reason, kept
        )

    # ── Discovery ─────────────────────────────────────────────────────────────

    def vector_file(self, model: str, dim: int) -> "Optional[VectorFile]":
        """File with the vectors of the stored texts; None without NumPy."""
        return VectorFile(self.root, model, dim) if np else None

    def has_store(self, store_name: str) -> bool:
        """Whether this store is on disk."""
        return (
            self._store_file(store_name).exists() or self._old_file(store_name).exists()
        )

    def list_persisted_stores(self) -> List[str]:
        """Return the names of all stores on disk."""
        names = {
            unquote(re.sub(r"\^(.)", r"\1", path.name[: -len(_SUFFIX)], flags=re.S))
            for path in self._stores_dir.glob(f"*{_SUFFIX}")
        }
        old = self._stores_dir.glob(f"*{_OLD_SUFFIX}")
        names.update(unquote(path.name[: -len(_OLD_SUFFIX)]) for path in old)
        return sorted(names)

    # ── Delete ────────────────────────────────────────────────────────────────

    def delete_store(self, store_name: str) -> bool:
        """Remove a store from the disk. Returns True if it was there."""
        found = False
        self._saved.pop(store_name, None)
        for file in (self._store_file(store_name), self._old_file(store_name)):
            try:
                file.unlink()
                found = True
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning(
                    "[Persist] Failed to delete store '%s': %s", store_name, exc
                )
        if found:
            logger.info("[Persist] Deleted store '%s'", store_name)
        return found


class VectorFile:
    """
    Vectors of the stored texts, so that a restart does not compute them again.

    Only a copy: without the file, or for texts that are not in it, the vectors
    are computed. Each row is the hash of a text and its vector, in the same form
    as in memory. The name of the file says how the vectors were made and written,
    so others are never read.
    """

    def __init__(self, root: Path, model: str, dim: int):
        # Names of models can have signs that file names cannot
        self.path = root / f"vectors-{re.sub('[^A-Za-z0-9._-]', '_', model)}-int8.bin"
        self.dim = dim
        self._row = np.dtype([("key", "V16"), ("vector", "i1", (dim,))])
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
        # A model that did not answer was replaced by vectors of another length
        rows = np.array(
            [(k, quantize(v)) for k, v in vectors if len(v) == self.dim],
            dtype=self._row,
        )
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


def _to_json(data: Dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, default=_json_default)


def _from_json(rows: Iterable[str]) -> List[Any]:
    return json.loads(f"[{','.join(rows)}]")  # one call is faster than many


def _read_old(path: Path) -> Tuple[_Docs, _Atoms]:
    """Documents and chunks from a JSON file of v1.7.0 or older."""
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("schema_version", 0)
    if version != 1:
        raise ValueError(f"schema version {version}, expected 1")
    return data.get("docs") or [], data.get("atoms") or {}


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

    Raises:
        PersistPathInUse: Another process uses the folder.
    """
    resolved = persist_path or os.getenv("PERSIST_PATH", "").strip()
    if not resolved:
        return None
    try:
        p = FlamehavenPersistence(resolved)
        logger.info("[Persist] Enabled — path: %s", p.root)
        return p
    except PersistPathInUse:
        raise  # without the folder, all uploads would be lost
    except Exception as exc:
        logger.warning("[Persist] Could not initialize at '%s': %s", resolved, exc)
        return None
