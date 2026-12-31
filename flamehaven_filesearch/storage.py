"""
Metadata storage backends for local fallback mode.
"""

import json
import logging
import re
import threading
from abc import ABC, abstractmethod
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Tuple

from .config import Config

logger = logging.getLogger(__name__)


class MetadataStore(ABC):
    @abstractmethod
    def ensure_store(self, name: str) -> None: ...

    @abstractmethod
    def add_doc(self, store_name: str, doc: Dict[str, Any]) -> None: ...

    @abstractmethod
    def get_docs(self, store_name: str) -> List[Dict[str, Any]]: ...

    @abstractmethod
    def list_store_names(self) -> List[str]: ...

    @abstractmethod
    def delete_store(self, name: str) -> None: ...


class MemoryMetadataStore(MetadataStore):
    def __init__(self, backing: Optional[Dict[str, List[Dict[str, Any]]]] = None):
        self._stores = backing if backing is not None else {}

    def ensure_store(self, name: str) -> None:
        self._stores.setdefault(name, [])

    def add_doc(self, store_name: str, doc: Dict[str, Any]) -> None:
        self._stores.setdefault(store_name, []).append(doc)

    def get_docs(self, store_name: str) -> List[Dict[str, Any]]:
        return list(self._stores.get(store_name, []))

    def list_store_names(self) -> List[str]:
        return list(self._stores.keys())

    def delete_store(self, name: str) -> None:
        self._stores.pop(name, None)


class PostgresMetadataStore(MetadataStore):
    """The documents of all stores, with their chunks.

    A row gets a new id at each change, so that every server can tell which
    documents it has to load again.
    """

    def __init__(self, dsn: str, schema: str = "public"):
        try:
            import psycopg
        except Exception as e:
            raise RuntimeError("psycopg is required for PostgreSQL backend") from e

        self._psycopg = psycopg
        self._dsn = dsn
        self._schema = self._validate_schema(schema)
        self._lock = threading.RLock()
        self._conn: Any = None
        self._ensure_schema()

    @staticmethod
    def _validate_schema(schema: str) -> str:
        if not schema:
            return "public"
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", schema):
            raise ValueError("Invalid PostgreSQL schema name")
        return schema

    @contextmanager
    def _connect(self):
        """One transaction on the one connection, opened again if it was lost."""
        with self._lock:
            try:
                if self._conn is not None:
                    self._conn.execute("SELECT 1")
            except self._psycopg.OperationalError:
                self._conn = None
            if self._conn is None:
                self._conn = self._psycopg.connect(self._dsn, autocommit=True)
            with self._conn.transaction():
                yield self._conn

    def _ensure_schema(self) -> None:
        docs = f"{self._schema}.flamehaven_docs"
        with self._connect() as conn:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {self._schema}")
            conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {self._schema}.flamehaven_stores (
                    name TEXT PRIMARY KEY,
                    created_at TIMESTAMP DEFAULT NOW()
                )
                """
            )
            conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {docs} (
                    id SERIAL PRIMARY KEY,
                    store_name TEXT NOT NULL REFERENCES {self._schema}.flamehaven_stores(name) ON DELETE CASCADE,
                    title TEXT,
                    uri TEXT,
                    content TEXT,
                    metadata JSONB,
                    atoms JSON,
                    created_at TIMESTAMP DEFAULT NOW()
                )
                """
            )
            conn.execute(
                f"""
                CREATE INDEX IF NOT EXISTS flamehaven_docs_store_idx
                ON {docs}(store_name)
                """
            )
            # Up to 1.6.5 there were no chunks, and an update added a second row
            conn.execute(f"ALTER TABLE {docs} ADD COLUMN IF NOT EXISTS atoms JSON")
            index = "flamehaven_docs_uri_idx"
            found = conn.execute(
                "SELECT to_regclass(%s)", (f"{self._schema}.{index}",)
            ).fetchone()
            if not found[0]:
                conn.execute(
                    f"""
                    DELETE FROM {docs} old USING {docs} new
                    WHERE old.store_name = new.store_name
                    AND old.uri = new.uri AND old.id < new.id
                    """
                )
                # md5: an index entry has a size limit, a path has none
                conn.execute(
                    f"""
                    CREATE UNIQUE INDEX IF NOT EXISTS {index}
                    ON {docs}(store_name, md5(uri))
                    """
                )

    def ensure_store(self, name: str) -> None:
        with self._connect() as conn:
            conn.execute(
                f"""
                INSERT INTO {self._schema}.flamehaven_stores(name)
                VALUES (%s)
                ON CONFLICT (name) DO NOTHING
                """,
                (name,),
            )

    def add_doc(
        self,
        store_name: str,
        doc: Dict[str, Any],
        atoms: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Insert or replace a document; returns the id of its row."""
        with self._connect() as conn:
            row = conn.execute(
                f"""
                INSERT INTO {self._schema}.flamehaven_docs AS docs
                (store_name, title, uri, content, metadata, atoms)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (store_name, md5(uri)) DO UPDATE SET
                    id = EXCLUDED.id, title = EXCLUDED.title,
                    content = EXCLUDED.content, metadata = EXCLUDED.metadata,
                    atoms = EXCLUDED.atoms, created_at = EXCLUDED.created_at
                RETURNING id
                """,
                (
                    store_name,
                    doc.get("title"),
                    doc.get("uri"),
                    # PostgreSQL has no text with NUL characters
                    (doc.get("content") or "").replace(chr(0), ""),
                    json.dumps(doc.get("metadata") or {}),
                    json.dumps(atoms or {}),
                ),
            ).fetchone()
        return row[0]

    def get_docs(
        self, store_name: str, ids: Optional[List[int]] = None
    ) -> List[Dict[str, Any]]:
        """Documents with their chunks ("atoms"); ids: only these rows."""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, title, uri, content, metadata, atoms
                FROM {self._schema}.flamehaven_docs
                WHERE store_name = %s AND (%s::int[] IS NULL OR id = ANY(%s::int[]))
                ORDER BY id ASC
                """,
                (store_name, ids, ids),
            ).fetchall()
        return [
            {
                "id": row[0],
                "title": row[1],
                "uri": row[2],
                "content": row[3] or "",
                "metadata": row[4] or {},
                "atoms": row[5] or {},
            }
            for row in rows
        ]

    def revision(self, store_name: str) -> Optional[Tuple]:
        """Differs after each change of the store. None: there is no such store."""
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT COUNT(DISTINCT stores.name), COUNT(id), MAX(id), SUM(id)
                FROM {self._schema}.flamehaven_stores stores
                LEFT JOIN {self._schema}.flamehaven_docs ON store_name = name
                WHERE name = %s
                """,
                (store_name,),
            ).fetchone()
        return row[1:] if row[0] else None

    def doc_ids(self, store_name: str) -> Dict[str, int]:
        """uri -> row id"""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT uri, id FROM {self._schema}.flamehaven_docs
                WHERE store_name = %s
                """,
                (store_name,),
            ).fetchall()
        return dict(rows)

    def list_store_names(self) -> List[str]:
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT name FROM {self._schema}.flamehaven_stores ORDER BY name"
            ).fetchall()
        return [row[0] for row in rows]

    def delete_doc(self, store_name: str, uri: str) -> None:
        with self._connect() as conn:
            conn.execute(
                f"""
                DELETE FROM {self._schema}.flamehaven_docs
                WHERE store_name = %s AND md5(uri) = md5(%s)
                """,
                (store_name, uri),
            )

    def delete_store(self, name: str) -> None:
        with self._connect() as conn:
            conn.execute(
                f"DELETE FROM {self._schema}.flamehaven_stores WHERE name = %s",
                (name,),
            )


def create_metadata_store(config: Optional[Config] = None) -> MetadataStore:
    config = config or Config.from_env()
    if config.postgres_enabled:
        if not config.postgres_dsn:
            raise RuntimeError(
                "POSTGRES_DSN is required when postgres backend is enabled"
            )
        return PostgresMetadataStore(config.postgres_dsn, schema=config.postgres_schema)
    return MemoryMetadataStore()
