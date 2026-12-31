"""DocumentMixin: which documents a store has; reading and deleting one."""

import logging
from typing import Any, Dict, Optional

from .engine.letters import plain
from .guard import clean_text, hide_keys

logger = logging.getLogger(__name__)
_STILL_ON_DISK = "Deleted, but not on disk: it will be back after a restart"
_NOT_DELETED = "The database did not delete the document; see the server log."


class DocumentMixin:
    """Mixin: list_documents, read_document, delete_document."""

    def _document_error(self, store_name: str) -> Optional[Dict[str, Any]]:
        if self._use_native_client:
            message = (
                "Gemini's own file search holds the documents and cannot list them"
            )
            return {"status": "error", "message": message}
        return self._ensure_store(store_name)

    def _document(self, store_name: str, uri: str) -> Optional[Dict[str, Any]]:
        """A document of the store; a passage of one is none."""
        return None if self._is_passage(uri) else self._get_doc_by_uri(store_name, uri)

    @staticmethod
    def _described(doc: Dict[str, Any]) -> Dict[str, Any]:
        metadata = doc.get("metadata") or {}
        return {
            "title": clean_text(doc.get("title") or ""),
            "uri": doc.get("uri"),
            "path": clean_text(str(metadata.get("file_path") or "")),
            "characters": len(doc.get("content") or ""),
            # None: added by version 1.11 or older
            "added_at": metadata.get("added_at"),
        }

    def count_documents(self, store_name: str) -> int:
        return len(self._local_store_docs.get(store_name, []))

    def list_documents(
        self,
        store_name: str = "default",
        find: str = "",
        limit: int = 100,
        skip: int = 0,
    ) -> Dict[str, Any]:
        """The documents of a store by title.

        Args:
            find: Only documents with this in their title or path.
        """
        error = self._document_error(store_name)
        if error:
            return error
        with self._index_lock:
            docs = list(self._local_store_docs.get(store_name, []))
        found = [self._described(doc) for doc in docs]
        needle = plain(find.strip())
        found = [d for d in found if needle in plain(f"{d['title']}\n{d['path']}")]
        found.sort(key=lambda d: (plain(d["title"]), d["uri"]))
        return {
            "status": "success",
            "store": store_name,
            "total": len(found),
            "documents": found[skip : skip + limit],
        }

    def read_document(self, store_name: str, uri: str) -> Dict[str, Any]:
        """A document with the text that was read from its file."""
        error = self._document_error(store_name)
        if error:
            return error
        with self._index_lock:
            doc = self._document(store_name, uri)
        if not doc:
            return {"status": "error", "message": "Document not found"}
        text = hide_keys(clean_text(doc.get("content") or ""))
        return {
            "status": "success",
            "store": store_name,
            **self._described(doc),
            "text": text,
        }

    def delete_document(self, store_name: str, uri: str) -> Dict[str, Any]:
        """Delete a document with its passages."""
        error = self._document_error(store_name)
        if error:
            return error
        with self._save_lock:
            with self._index_lock:
                doc = self._document(store_name, uri)
                if not doc:
                    return {"status": "error", "message": "Document not found"}
                try:
                    if self._database:
                        self._database.delete_doc(store_name, uri)
                    if self.vector_store:
                        self.vector_store.replace_document(store_name, uri, [])
                except Exception as e:
                    logger.error("Database did not delete %s: %s", uri, e)
                    return {"status": "error", "message": _NOT_DELETED}
                self._remove_chunks(store_name, uri)
                self.chronos_grid.remove_essence(uri)
                docs = self._local_store_docs[store_name]
                docs[:] = [d for d in docs if d.get("uri") != uri]
                self._db_ids.get(store_name, {}).pop(uri, None)
                self._bm25_dirty.add(store_name)
            saved = self._snapshot_store(store_name)
        logger.info("Deleted document: %s", uri)
        title = clean_text(doc.get("title") or "")
        result = {"status": "success", "store": store_name, "title": title}
        if saved is not None:
            result["persisted"] = saved
        if saved is False:
            result["message"] = _STILL_ON_DISK
        return result
