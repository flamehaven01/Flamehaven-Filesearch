"""
IngestMixin: file upload and local indexing logic.
Extracted from core.py to maintain < 250L per file.
"""

import logging
import os
import time
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .engine.format_backends import why_no_text
from .engine.knowledge_atom import chunk_and_inject, inject_chunks
from .guard import refuse_file
from .persistence import VectorFile

logger = logging.getLogger(__name__)
_FILENAME_ALIAS_SPLIT_RE = re.compile(r"[\s._\-]+")
_NOT_SAVED = "Indexed, but not saved to disk: it will be gone after a restart"
_NO_TEXT = (
    "No text could be read from this file, so only its name can be found. "
    "PDF and Office files need: pip install flamehaven-filesearch[parsers]"
)
_NO_TEXT_EMPTY = "The file has no text, so only its name can be found."
# Not stored: a document without its text looks like one that can be searched
_REFUSED = {
    "broken": "The file is damaged or not what its name says: it could not be opened.",
    "password": "The file is protected with a password. Upload it without one.",
    "empty": (
        "The file has no text that can be read. If its pages are scanned, run text "
        "recognition (OCR) on it and upload it again."
    ),
}
_NO_TEXT_PICTURE = (
    "Text in pictures is not read, so only the name can be found. "
    "The server reads it with VISION_ENABLED=true and VISION_PROVIDER=tesseract."
)
_NO_TEXT_IN_PICTURE = (
    "No text was found in this picture, so only its name can be found."
)
# Old formats that no parser of [parsers] reads -> the format that one does
_OLD_OFFICE = {".doc": ".docx", ".xls": ".xlsx", ".ppt": ".pptx"}
_NO_TEXT_OLD = (
    "No text could be read from this old Office format, so only its name can "
    "be found. Save it as {} and upload it again."
)


_NO_DATABASE = "The database did not accept the document; see the server log."


class _StagedChunks:
    """Collects chunk vectors so that they enter the index all at once."""

    def __init__(self) -> None:
        self.items: List[Dict[str, Any]] = []

    def inject_essence(self, **item: Any) -> None:
        self.items.append(item)


_SUPPORTED_EXTS = {
    ".pdf",
    ".docx",
    ".doc",
    ".md",
    ".txt",
    ".xlsx",
    ".xls",
    ".pptx",
    ".ppt",
    ".rtf",
}


class IngestMixin:
    """Mixin providing upload_file, upload_files, _local_upload."""

    @staticmethod
    def _normalize_alias_text(value: str) -> str:
        lowered = (value or "").strip().lower()
        lowered = _FILENAME_ALIAS_SPLIT_RE.sub(" ", lowered)
        lowered = " ".join(lowered.split())
        return lowered

    def _filename_aliases(
        self,
        file_path: str,
        *,
        obsidian_note: Optional[Any] = None,
        embedded_title: Optional[str] = None,
    ) -> List[str]:
        path = Path(file_path)
        values = [path.name, path.stem]
        if embedded_title:
            values.append(embedded_title)
        if obsidian_note is not None:
            values.extend(getattr(obsidian_note, "aliases", []) or [])
            fm = getattr(obsidian_note, "frontmatter", {}) or {}
            title = fm.get("title")
            if isinstance(title, str) and title.strip():
                values.append(title.strip())

        aliases: List[str] = []
        seen = set()
        for value in values:
            normalized = self._normalize_alias_text(str(value))
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            aliases.append(normalized)
            collapsed = normalized.replace(" ", "")
            if collapsed and collapsed not in seen:
                seen.add(collapsed)
                aliases.append(collapsed)
        return aliases

    @staticmethod
    def _content_fingerprint(content: str) -> str:
        normalized = (content or "").replace("\r\n", "\n").strip()
        payload = normalized.encode("utf-8", errors="ignore")
        # finds copies, protects nothing; stored with the documents
        return hashlib.sha1(payload).hexdigest()  # nosec B324

    def _find_duplicate_upload(
        self,
        store_name: str,
        *,
        file_abs_path: str,
        file_name: str,
        content: str,
        obsidian_note: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        docs = (
            self._metadata_store.get_docs(store_name)
            if self._metadata_store
            else self._local_store_docs.get(store_name, [])
        )
        if not docs or not content:
            return None

        candidate_aliases = set(
            self._filename_aliases(file_name, obsidian_note=obsidian_note)
        )
        if not candidate_aliases:
            candidate_aliases = set(self._filename_aliases(file_abs_path))
        fingerprint = self._content_fingerprint(content)
        file_path_lower = file_abs_path.lower()

        paths = [str((d.get("metadata") or {}).get("file_path") or "") for d in docs]
        if file_path_lower in (path.lower() for path in paths):
            return None  # an update of that file

        for existing, existing_path in zip(docs, paths):
            metadata = existing.get("metadata") or {}
            existing_fingerprint = str(metadata.get("content_fingerprint") or "")
            if (
                fingerprint
                and existing_fingerprint
                and existing_fingerprint != fingerprint
            ):
                continue

            existing_aliases = set(
                self._filename_aliases(
                    existing_path or str(existing.get("title") or ""),
                    obsidian_note=None,
                    embedded_title=str(existing.get("title") or ""),
                )
            )
            existing_obsidian = metadata.get("obsidian") or {}
            if isinstance(existing_obsidian, dict):
                for alias in existing_obsidian.get("aliases") or []:
                    normalized = self._normalize_alias_text(str(alias))
                    if normalized:
                        existing_aliases.add(normalized)

            if candidate_aliases & existing_aliases and (
                fingerprint == existing_fingerprint or not existing_fingerprint
            ):
                return existing
        return None

    def _store_local_doc(self, store_name: str, doc: Dict[str, Any]) -> None:
        if isinstance(self._metadata_store, type(None)):
            docs = self._local_store_docs.setdefault(store_name, [])
            for idx, existing in enumerate(docs):
                if existing.get("uri") == doc.get("uri"):
                    docs[idx] = doc
                    return
            docs.append(doc)
            return

        if hasattr(self._metadata_store, "_stores"):
            docs = self._local_store_docs.setdefault(store_name, [])
            for idx, existing in enumerate(docs):
                if existing.get("uri") == doc.get("uri"):
                    docs[idx] = doc
                    return
            docs.append(doc)
            return

        self._metadata_store.add_doc(store_name, doc)

    @staticmethod
    def _image_extensions() -> set:
        return {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}

    def upload_file(
        self,
        file_path: str,
        store_name: str = "default",
        max_size_mb: Optional[int] = None,
        source_path: Optional[str] = None,
        save: bool = True,
    ) -> Dict[str, Any]:
        """
        Upload and index a file. Returns status dict.

        Args:
            source_path: What identifies the document in its store: uploading
                again with the same value replaces it. Default: the absolute
                path of file_path.
            save: Write the store to PERSIST_PATH (if set) right away.
        """
        max_size_mb = max_size_mb or self.config.max_file_size_mb

        if not os.path.exists(file_path):
            return {"status": "error", "message": f"File not found: {file_path}"}

        size_mb = os.path.getsize(file_path) / (1024 * 1024)
        if size_mb > max_size_mb:
            return {
                "status": "error",
                "message": f"File too large: {size_mb:.1f}MB > {max_size_mb}MB",
            }

        # Gemini decides which formats it takes, but the file is unpacked here too
        refusal = refuse_file(
            file_path,
            self.config.max_unpacked_size_mb,
            any_format=self._use_native_client,
        )
        if refusal:
            return {"status": "error", "message": refusal}

        ext = Path(file_path).suffix.lower()
        supported = _SUPPORTED_EXTS | self._image_extensions()
        if ext not in supported:
            logger.warning("File extension '%s' may not be supported", ext)

        try:
            self._sync_from_database(store_name)
            if store_name not in self.stores:
                self.create_store(store_name)
        except Exception as e:
            if not self._database:
                raise
            logger.error("Database refused store '%s': %s", store_name, e)
            return {"status": "error", "message": _NO_DATABASE}

        file_abs_path = source_path or str(Path(file_path).resolve())
        uri = self._stable_uri(store_name, file_abs_path)
        file_metadata = {
            "file_name": Path(file_path).name,
            "file_path": file_abs_path,
            "size_bytes": os.path.getsize(file_path),
            "file_type": ext,
            "store": store_name,
            "uri": uri,
            "timestamp": time.time(),
        }
        self.gravitas_packer.compress_metadata(file_metadata)

        vector_essence, vision_text = self._generate_file_vector(
            file_path, ext, file_metadata
        )

        extracted_content = file_metadata.pop("_extracted_content", None)
        if extracted_content == "" and not self._use_native_client:
            reason = _REFUSED.get(why_no_text(file_path))
            if reason:
                logger.warning("Refused %s: %s", file_path, reason)
                return {"status": "error", "message": reason}
        obsidian_note = file_metadata.pop("_obsidian_note", None)
        with self._index_lock:
            duplicate = self._find_duplicate_upload(
                store_name,
                file_abs_path=file_abs_path,
                file_name=Path(file_path).name,
                content=(
                    getattr(obsidian_note, "body", "")
                    if obsidian_note is not None
                    else ""
                )
                or extracted_content
                or vision_text
                or "",
                obsidian_note=obsidian_note,
            )
        if duplicate is not None:
            logger.info(
                "Skipped duplicate upload by filename/content alias: %s -> %s",
                file_path,
                duplicate.get("uri"),
            )
            return {
                "status": "success",
                "store": store_name,
                "file": source_path or file_path,
                "size_mb": round(size_mb, 2),
                "indexed": False,
                "deduplicated": True,
                "existing_uri": duplicate.get("uri"),
            }

        if self.vector_store and self._use_native_client:
            try:
                self.vector_store.add_vector(
                    store_name=store_name,
                    glyph=uri,
                    vector=vector_essence,
                    essence=file_metadata,
                )
            except Exception as e:
                logger.warning("Vector store insert failed: %s", e)

        file_vector = {
            "glyph": uri,
            "essence": file_metadata,
            "vector_essence": vector_essence,
        }

        if self._use_native_client:
            with self._index_lock:
                self.chronos_grid.inject_essence(**file_vector)
            try:
                logger.info("Uploading file: %s (%.2f MB)", file_path, size_mb)
                upload_op = self.client.file_search_stores.upload_to_file_search_store(
                    file_search_store_name=self.stores[store_name], file=file_path
                )
                timeout = self.config.upload_timeout_sec
                start = time.time()
                while not upload_op.done:
                    if time.time() - start > timeout:
                        return {"status": "error", "message": "Upload timeout"}
                    time.sleep(3)
                    upload_op = self.client.operations.get(upload_op)
                return {
                    "status": "success",
                    "store": store_name,
                    "file": file_path,
                    "size_mb": round(size_mb, 2),
                    "indexed": True,
                }
            except Exception as e:
                logger.error("Upload failed: %s", e)
                return {"status": "error", "message": str(e)}

        return self._local_upload(
            file_path,
            store_name,
            size_mb,
            vision_text=vision_text,
            extracted_content=extracted_content,
            obsidian_note=obsidian_note,
            source_path=source_path,
            file_vector=file_vector,
            save=save,
        )

    @staticmethod
    def _stable_uri(store_name: str, doc_path: str) -> str:
        """Key of a document in the stores and in the vector index."""
        return f"local://{store_name}/{quote(doc_path, safe='')}"

    def _generate_file_vector(
        self, file_path: str, ext: str, file_metadata: Dict[str, Any]
    ):
        """Return (vector_essence, vision_text). Side-effects file_metadata."""
        vision_text = ""
        if ext in self._image_extensions():
            try:
                with open(file_path, "rb") as f:
                    image_bytes = f.read()
            except OSError:
                image_bytes = b""
            if self.multimodal_processor:
                processed = self.multimodal_processor.describe_image_bytes(image_bytes)
                vision_text = processed.text
                file_metadata["vision"] = processed.metadata
                if vision_text:
                    file_metadata["vision_text"] = vision_text
            if vision_text:
                vec = self.embedding_generator.generate_multimodal(
                    vision_text,
                    image_bytes,
                    self.config.multimodal_text_weight,
                    self.config.multimodal_image_weight,
                )
            else:
                vec = self.embedding_generator.generate_image_bytes(image_bytes)
        else:
            from .engine.file_parser import extract_text as _extract_text

            content = _extract_text(file_path)
            if ext == ".md" and self.config.obsidian_light_mode:
                from .engine.obsidian_lite import (
                    build_obsidian_embedding_text,
                    parse_obsidian_markdown,
                )

                note = parse_obsidian_markdown(content)
                file_metadata["obsidian"] = note.to_metadata()
                file_metadata["_obsidian_note"] = note
                content = build_obsidian_embedding_text(note)
            embed_text = (
                content[:2000]
                if content.strip()
                else (f"{file_metadata['file_name']} {file_metadata['file_type']}")
            )
            vec = self.embedding_generator.generate(embed_text)
            file_metadata["_extracted_content"] = content
        return vec, vision_text

    def upload_files(
        self,
        file_paths: List[str],
        store_name: str = "default",
        source_paths: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Upload multiple files sequentially; the store is saved once at the end."""
        results = [
            {
                "file": source or fp,
                "result": self.upload_file(
                    fp, store_name, source_path=source, save=False
                ),
            }
            for fp, source in zip(file_paths, source_paths or [None] * len(file_paths))
        ]
        if any(r["result"]["status"] == "success" for r in results):
            saved = self._snapshot_store(store_name)
            for r in results:
                if r["result"]["status"] == "success":
                    self._report_saved(r["result"], saved)
        success_count = sum(1 for r in results if r["result"]["status"] == "success")
        return {
            "status": "completed",
            "total": len(file_paths),
            "success": success_count,
            "failed": len(file_paths) - success_count,
            "results": results,
        }

    def _local_upload(
        self,
        file_path: str,
        store_name: str,
        size_mb: float,
        vision_text: str = "",
        extracted_content: Optional[str] = None,
        obsidian_note: Optional[Any] = None,
        source_path: Optional[str] = None,
        file_vector: Optional[Dict[str, Any]] = None,
        save: bool = True,
    ) -> Dict[str, Any]:
        """Store doc locally, inject chunk atoms, mark BM25 dirty."""
        ext = Path(file_path).suffix.lower()
        if ext in self._image_extensions():
            content = vision_text or ""
        elif extracted_content is not None:
            content = extracted_content
        else:
            from .engine.file_parser import extract_text

            content = extract_text(file_path)

        abs_path = source_path or str(Path(file_path).resolve())
        metadata: Dict[str, Any] = {
            "file_type": ext,
            "file_path": abs_path,
            "added_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "content_fingerprint": (
                self._content_fingerprint(
                    getattr(obsidian_note, "body", "")
                    if obsidian_note is not None
                    else content
                )
                if content
                else ""
            ),
        }
        if vision_text:
            metadata["vision_text"] = vision_text
        if obsidian_note is not None:
            metadata["obsidian"] = obsidian_note.to_metadata()

        stable_uri = self._stable_uri(store_name, abs_path)
        doc = {
            "title": Path(file_path).name,
            "uri": stable_uri,
            "content": content,
            "metadata": metadata,
        }
        # Computing the vectors is the slow part, so it runs without the lock
        staged = _StagedChunks()
        atoms: Dict[str, Any] = {}
        if content:
            if (
                ext == ".md"
                and obsidian_note is not None
                and self.config.obsidian_light_mode
            ):
                from .engine.obsidian_lite import build_obsidian_chunks

                chunks = build_obsidian_chunks(
                    obsidian_note,
                    max_tokens=self.config.obsidian_chunk_max_tokens,
                    min_tokens=self.config.obsidian_chunk_min_tokens,
                    context_window=self.config.obsidian_context_window,
                    resplit_chunk_chars=self.config.obsidian_resplit_chunk_chars,
                    resplit_overlap_chars=self.config.obsidian_resplit_overlap_chars,
                )
                inject_chunks(
                    chunks=chunks,
                    file_abs_path=abs_path,
                    store_name=store_name,
                    stable_uri=stable_uri,
                    chronos_grid=staged,
                    embedding_generator=self.embedding_generator,
                    atom_store=atoms,
                )
            else:
                chunk_and_inject(
                    content=content,
                    file_abs_path=abs_path,
                    store_name=store_name,
                    stable_uri=stable_uri,
                    chronos_grid=staged,
                    embedding_generator=self.embedding_generator,
                    atom_store=atoms,
                )

        row_id = None
        try:
            if self.vector_store:
                vectors = [*staged.items, *([file_vector] if file_vector else [])]
                self.vector_store.replace_document(
                    store_name,
                    stable_uri,
                    [(v["glyph"], v["vector_essence"], v["essence"]) for v in vectors],
                )
            if self._database:
                row_id = self._database.add_doc(store_name, doc, atoms)
        except Exception as e:
            logger.error("Database refused %s: %s", file_path, e)
            return {"status": "error", "message": _NO_DATABASE}

        with self._index_lock:
            if store_name not in self.stores:  # deleted meanwhile
                self.create_store(store_name)
            if row_id is not None:
                self._db_ids.setdefault(store_name, {})[stable_uri] = row_id
            self._remove_chunks(store_name, stable_uri)
            store_atoms = self._atom_store_docs[store_name]
            if file_vector is not None:
                self.chronos_grid.inject_essence(**file_vector)
            for item in staged.items:
                self.chronos_grid.inject_essence(**item)
            store_atoms.update(atoms)
            self._store_local_doc(store_name, doc)
            self._bm25_dirty.add(store_name)
        if self._vector_file:
            texts = [(atoms[v["glyph"]]["content"], v) for v in staged.items]
            if content and file_vector and ext not in self._image_extensions():
                texts.append((content, file_vector))
            self._vector_file.write(
                [(VectorFile.key(t[:2000]), v["vector_essence"]) for t, v in texts]
            )
        logger.info("Stored file locally: %s", file_path)

        result = {
            "status": "success",
            "store": store_name,
            "file": source_path or file_path,
            "size_mb": round(size_mb, 2),
        }
        if not content:
            logger.warning("No text extracted from %s", file_path)
            result["message"] = self._no_text_notice(file_path, ext)
        # Persist snapshot so the store survives server restarts
        if save:
            self._report_saved(result, self._snapshot_store(store_name))
        return result

    def _no_text_notice(self, file_path: str, ext: str) -> str:
        """Why only the name of a document can be found."""
        if not os.path.getsize(file_path):
            return _NO_TEXT_EMPTY
        if ext in self._image_extensions() and self.multimodal_processor:
            return _NO_TEXT_IN_PICTURE
        if ext in self._image_extensions() | {".tif", ".tiff"}:
            return _NO_TEXT_PICTURE
        newer = _OLD_OFFICE.get(ext)
        if newer:
            return _NO_TEXT_OLD.format(newer)
        return _NO_TEXT if why_no_text(file_path) == "no parser" else _NO_TEXT_EMPTY

    @staticmethod
    def _report_saved(result: Dict[str, Any], saved: Optional[bool]) -> None:
        """Add to an upload result whether it is on disk (None: persistence off)."""
        if saved is None:
            return
        result["persisted"] = saved
        if not saved:
            result["message"] = " ".join(
                filter(None, [result.get("message"), _NOT_SAVED])
            )
