"""
Format Backend Plugin system for Flamehaven FileSearch.

Architecture absorbed from Docling (backend/abstract_backend.py):
  AbstractDocumentBackend -> supports() + extract()

Each backend encapsulates one format family's extraction logic.
The BackendRegistry maps file extensions to their backend class.
New formats are registered via BackendRegistry.register() without
touching the dispatcher.

Zero new external dependencies — optional heavy libs (pymupdf, python-docx,
etc.) are still guarded with ImportError inside each backend.
"""

import io
import logging
import os
import re
import subprocess
import zipfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Type

from ..guard import without_comments
from .format_parsers import (
    extract_csv,
    extract_html,
    extract_image,
    extract_latex,
    extract_vtt,
    read_text,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------


class AbstractFormatBackend(ABC):
    """Base class for all format-specific text extractors.

    Subclasses implement extract() and declare their supported extensions
    via the supported_extensions class variable.
    """

    supported_extensions: Set[str] = set()

    @abstractmethod
    def extract(self, file_path: str) -> str:
        """Return extracted plain-text content, or empty string on failure."""

    def _warn_missing(self, lib: str, extra: str) -> None:
        logger.warning(
            "[%s] %s not installed. Run: pip install flamehaven-filesearch[%s]",
            self.__class__.__name__,
            lib,
            extra,
        )

    def _read_plain(self, file_path: str) -> str:
        try:
            return read_text(file_path)
        except OSError:
            return ""


# the entry of the main part in [Content_Types].xml of a Word or PowerPoint file
_MAIN_TYPE = re.compile(
    rb"application/vnd\.(?:openxmlformats-officedocument|ms-word|ms-powerpoint)"
    rb"\.[A-Za-z.]*main\+xml"
)


def _open_office(open_file: Callable[[Any], Any], file_path: str, main: str) -> Any:
    """Open with python-docx or python-pptx, which refuse templates and macro files.

    They go by the type that the file says it has, so such a file is read as a
    copy that says it is a plain one.
    """
    try:
        return open_file(file_path)
    except ValueError:
        copy = io.BytesIO()
        kind = f"application/vnd.openxmlformats-officedocument.{main}".encode()
        with zipfile.ZipFile(file_path) as source, zipfile.ZipFile(copy, "w") as out:
            for item in source.infolist():
                data = source.read(item)
                if item.filename == "[Content_Types].xml":
                    data = _MAIN_TYPE.sub(kind, data)
                out.writestr(item, data)
        return open_file(copy)


# ---------------------------------------------------------------------------
# Backend registry
# ---------------------------------------------------------------------------


class BackendRegistry:
    """Maps file extensions to their AbstractFormatBackend class.

    Usage::

        registry = BackendRegistry.default()
        backend = registry.get(".pdf")
        text = backend.extract(file_path)
    """

    def __init__(self) -> None:
        self._map: Dict[str, Type[AbstractFormatBackend]] = {}

    def register(self, backend_cls: Type[AbstractFormatBackend]) -> None:
        """Register a backend class for all its declared extensions."""
        for ext in backend_cls.supported_extensions:
            self._map[ext.lower()] = backend_cls

    def get(self, ext: str) -> Optional[Type[AbstractFormatBackend]]:
        """Return the backend class for a given extension, or None."""
        return self._map.get(ext.lower())

    def supported_extensions(self) -> Set[str]:
        return set(self._map.keys())

    @classmethod
    def default(cls) -> "BackendRegistry":
        """Build and return the canonical backend registry."""
        registry = cls()
        for backend_cls in _ALL_BACKENDS:
            registry.register(backend_cls)
        return registry


# ---------------------------------------------------------------------------
# Concrete backends
# ---------------------------------------------------------------------------


class PDFBackend(AbstractFormatBackend):
    """PDF extraction: pymupdf (primary) -> pypdf (fallback)."""

    supported_extensions = {".pdf"}

    def extract(self, file_path: str) -> str:
        return whole_words(self._try_pymupdf(file_path) or self._try_pypdf(file_path))

    def _try_pymupdf(self, file_path: str) -> str:
        try:
            import pymupdf

            doc = pymupdf.open(file_path)
            pages = [_visible_pdf_text(page) for page in doc]
            doc.close()
            return "\n\n".join(page for page in pages if page.strip())
        except ImportError:
            return ""
        except Exception as exc:
            logger.debug("[PDFBackend] pymupdf failed for %s: %s", file_path, exc)
            return ""

    def _try_pypdf(self, file_path: str) -> str:
        try:
            from pypdf import PdfReader

            reader = PdfReader(file_path)
            pages = [
                p.extract_text() or ""
                for p in reader.pages
                if (p.extract_text() or "").strip()
            ]
            return "\n\n".join(pages)
        except ImportError:
            self._warn_missing("pymupdf or pypdf", "parsers")
            return ""
        except Exception as exc:
            logger.warning("[PDFBackend] pypdf failed for %s: %s", file_path, exc)
            return ""


class DOCXBackend(AbstractFormatBackend):
    """DOCX extraction: python-docx (paragraphs + tables)."""

    supported_extensions = {".docx", ".dotx", ".docm", ".dotm"}

    def extract(self, file_path: str) -> str:
        try:
            import docx
        except ImportError:
            self._warn_missing("python-docx", "parsers")
            return ""  # a zip archive: read as text it is noise
        try:
            document = _open_office(
                docx.Document, file_path, "wordprocessingml.document.main+xml"
            )
            _remove_hidden_runs(document)
            blocks = [p.text for p in document.paragraphs if p.text.strip()]
            for table in document.tables:
                blocks.extend(_table_rows(table))
            return "\n".join(blocks)
        except Exception as exc:
            logger.warning("[DOCXBackend] failed for %s: %s", file_path, exc)
            return ""


class DOCBackend(AbstractFormatBackend):
    """Legacy .doc extraction: antiword -> python-docx fallback."""

    supported_extensions = {".doc"}

    def extract(self, file_path: str) -> str:
        result = self._try_antiword(file_path)
        if result:
            return result
        result = self._try_docx(file_path)
        if result:
            return result
        logger.warning(
            "[DOCBackend] .doc extraction failed for %s. Convert to .docx or install antiword.",
            file_path,
        )
        return ""

    def _try_antiword(self, file_path: str) -> str:
        try:
            proc = subprocess.run(
                ["antiword", file_path],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout
        except FileNotFoundError:
            logger.debug("[DOCBackend] antiword not found; trying python-docx")
        except subprocess.TimeoutExpired:
            logger.warning("[DOCBackend] antiword timed out for %s", file_path)
        return ""

    def _try_docx(self, file_path: str) -> str:
        try:
            import docx

            document = docx.Document(file_path)
            lines = [p.text for p in document.paragraphs if p.text.strip()]
            return "\n".join(lines)
        except Exception as exc:
            logger.debug(
                "[DOCBackend] python-docx fallback failed for %s: %s", file_path, exc
            )
            return ""


class XLSXBackend(AbstractFormatBackend):
    """Excel extraction: openpyxl (multi-sheet)."""

    supported_extensions = {".xlsx", ".xls", ".xlsm"}

    def extract(self, file_path: str) -> str:
        try:
            import openpyxl
        except ImportError:
            self._warn_missing("openpyxl", "parsers")
            return ""  # a zip archive: read as text it is noise
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        try:
            lines: List[str] = []
            for sheet in wb.worksheets:
                lines.append(f"[Sheet: {sheet.title}]")
                lines.extend(_xlsx_sheet_rows(sheet))
            return "\n".join(lines)
        finally:
            wb.close()


class PPTXBackend(AbstractFormatBackend):
    """PowerPoint extraction: python-pptx (text + tables)."""

    supported_extensions = {
        ".pptx",
        ".potx",
        ".ppsx",
        ".pptm",
        ".potm",
        ".ppsm",
        ".ppt",
    }

    def extract(self, file_path: str) -> str:
        try:
            from pptx import Presentation
            from pptx.shapes.graphfrm import GraphicFrame
        except ImportError:
            self._warn_missing("python-pptx", "parsers")
            return ""
        prs = _open_office(
            Presentation, file_path, "presentationml.presentation.main+xml"
        )
        lines: List[str] = []
        for i, slide in enumerate(prs.slides, 1):
            lines.append(f"[Slide {i}]")
            lines.extend(_slide_text(slide, GraphicFrame))
        return "\n".join(lines)


class RTFBackend(AbstractFormatBackend):
    """RTF extraction: striprtf -> plain-text fallback."""

    supported_extensions = {".rtf"}

    def extract(self, file_path: str) -> str:
        try:
            from striprtf.striprtf import rtf_to_text
        except ImportError:
            self._warn_missing("striprtf", "parsers")
            return self._read_plain(file_path)
        return rtf_to_text(read_text(file_path))


class HTMLBackend(AbstractFormatBackend):
    """HTML/XHTML extraction: stdlib html.parser (zero deps)."""

    supported_extensions = {".html", ".htm", ".xhtml"}

    def extract(self, file_path: str) -> str:
        return extract_html(file_path)


class VTTBackend(AbstractFormatBackend):
    """WebVTT subtitle extraction: internal regex parser."""

    supported_extensions = {".vtt"}

    def extract(self, file_path: str) -> str:
        return extract_vtt(file_path)


class LaTeXBackend(AbstractFormatBackend):
    """LaTeX extraction: internal regex stripper."""

    supported_extensions = {".tex", ".latex"}

    def extract(self, file_path: str) -> str:
        return extract_latex(file_path)


class CSVBackend(AbstractFormatBackend):
    """CSV extraction: stdlib csv.Sniffer auto-delimiter detection."""

    supported_extensions = {".csv"}

    def extract(self, file_path: str) -> str:
        return extract_csv(file_path)


class ImageBackend(AbstractFormatBackend):
    """Image OCR extraction: pytesseract ([vision] extra)."""

    supported_extensions = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}

    def extract(self, file_path: str) -> str:
        return extract_image(file_path)


class PlainTextBackend(AbstractFormatBackend):
    """Plain UTF-8 read for .txt, .md, and unknown text formats."""

    supported_extensions = {
        ".md",
        ".txt",
        ".text",
        ".qmd",
        ".rmd",
    }

    def extract(self, file_path: str) -> str:
        text = self._read_plain(file_path)
        if file_path.lower().endswith((".md", ".qmd", ".rmd")):
            return without_comments(text)
        return text


# ---------------------------------------------------------------------------
# Ordered registration list (determines dispatch priority)
# ---------------------------------------------------------------------------

_ALL_BACKENDS: List[Type[AbstractFormatBackend]] = [
    PDFBackend,
    DOCXBackend,
    DOCBackend,
    XLSXBackend,
    PPTXBackend,
    RTFBackend,
    HTMLBackend,
    VTTBackend,
    LaTeXBackend,
    CSVBackend,
    ImageBackend,
    PlainTextBackend,
]


# ---------------------------------------------------------------------------
# Private helpers shared by multiple backends
# ---------------------------------------------------------------------------


_WORD = DOCXBackend.supported_extensions
_EXCEL = {".xlsx", ".xlsm"}
_POWERPOINT = PPTXBackend.supported_extensions - {".ppt"}


def why_no_text(file_path: str) -> str:
    """
    Why extract_text() gave nothing for a PDF or Office file that is not empty.

    Returns "no parser" (not installed), "broken", "password" or "empty" (it opens,
    but has no text), and "" for other formats.
    """
    ext = Path(file_path).suffix.lower()
    if not os.path.getsize(file_path):
        return ""
    try:
        if ext == ".pdf":
            return _why_no_pdf_text(file_path)
        if ext in _WORD:
            import docx

            _open_office(docx.Document, file_path, "wordprocessingml.document.main+xml")
        elif ext in _EXCEL:
            import openpyxl

            openpyxl.load_workbook(file_path, read_only=True).close()
        elif ext in _POWERPOINT:
            from pptx import Presentation

            _open_office(
                Presentation, file_path, "presentationml.presentation.main+xml"
            )
        else:
            return ""
    except ImportError:
        return "no parser"
    except Exception:
        # Office files with a password are no zip archives but OLE containers
        with open(file_path, "rb") as handle:
            ole = handle.read(8) == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        return "password" if ole and ext != ".pdf" else "broken"
    return "empty"


def _why_no_pdf_text(file_path: str) -> str:
    try:
        import pymupdf
    except ImportError:
        from pypdf import PdfReader

        reader = PdfReader(file_path)
        if reader.is_encrypted and not reader.decrypt(""):
            return "password"
        return "empty" if len(reader.pages) else "broken"
    with pymupdf.open(file_path) as document:
        if document.needs_pass:
            return "password"
        return "empty" if document.page_count else "broken"


# Letters of this size are dots, on paper and on a screen
_DOT_SIZE_PT = 1


def _remove_hidden_runs(document: object) -> None:
    """Take text out of a Word document that is hidden, tiny or white on white."""
    from docx.oxml.ns import qn

    body = document.element.body  # type: ignore[attr-defined]
    for run in list(body.iter(qn("w:r"))):
        looks = run.find(qn("w:rPr"))
        if looks is None:
            continue
        vanish = looks.find(qn("w:vanish"))
        hidden = vanish is not None and vanish.get(qn("w:val")) not in ("0", "false")
        size = looks.find(qn("w:sz"))
        if size is not None:
            half_points = size.get(qn("w:val")) or ""
            hidden |= half_points.isdigit() and int(half_points) <= 2 * _DOT_SIZE_PT
        color = looks.find(qn("w:color"))
        if color is not None and (color.get(qn("w:val")) or "").upper() == "FFFFFF":
            # white letters are normal on a colored background
            hidden |= not _has_background(run, qn)
        if hidden:
            run.getparent().remove(run)


def _has_background(run: object, qn: Callable[[str], str]) -> bool:
    """True if a Word run stands, or may stand, on a color."""
    element = run
    while element is not None:
        for looks in ("w:rPr", "w:pPr", "w:tcPr", "w:tblPr"):
            found = element.find(qn(looks))  # type: ignore[attr-defined]
            if found is not None and any(
                found.find(qn(name)) is not None
                for name in ("w:shd", "w:highlight", "w:tblStyle")
            ):
                return True
        if element.tag == qn("w:txbxContent"):  # type: ignore[attr-defined]
            return True  # the color of a text box is set elsewhere
        element = element.getparent()  # type: ignore[attr-defined]
    return False


_LIGATURES = {
    0xFB00: "ff",
    0xFB01: "fi",
    0xFB02: "fl",
    0xFB03: "ffi",
    0xFB04: "ffl",
    0xFB05: "st",
    0xFB06: "st",
}
_LETTERS = r"(?<![^\W\d_])[^\W\d_]+"
_CUT_WORD = re.compile(rf"({_LETTERS})-[ \t]*\n[ \t]*([^\W\d_]+)")
_WITH_HYPHEN = re.compile(rf"(?=({_LETTERS}-[^\W\d_]+))")


def whole_words(text: str) -> str:
    """
    The text of a PDF with its words as they were written.

    Google Docs puts a zero-width space before and after each word, often without
    a real space; typeset papers cut words at the end of a line and print "fi" as
    one sign. A search would not find any of these words.
    """
    text = re.sub("\u200b{2,}", " ", text).translate(_LIGATURES)
    with_hyphen = set(_WITH_HYPHEN.findall(text))

    def join(cut: "re.Match[str]") -> str:
        start, end = cut.groups()
        if not end[0].islower():
            return cut.group()
        whole = f"{start}-{end}"
        return whole if whole in with_hyphen else start + end

    return _CUT_WORD.sub(join, text)


def _visible_pdf_text(page: Any) -> str:
    """Text of a PDF page without tiny, transparent or white-on-white parts."""
    text = page.get_text()
    if not text.strip():
        return text
    import pymupdf

    lines = [
        line["spans"]
        for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
        for line in block.get("lines", [])
    ]
    spans = [span for line in lines for span in line if span["text"].strip()]
    hidden = {
        id(span)
        for span in spans
        if span["size"] <= _DOT_SIZE_PT or span.get("alpha", 255) == 0
    }
    white = [span for span in spans if _is_white(span["color"])]
    if white:
        colored = _colored_areas(page)
        for span in white:
            left, top, right, bottom = span["bbox"]
            x, y = (left + right) / 2, (top + bottom) / 2
            if not any(a <= x <= c and b <= y <= d for a, b, c, d in colored):
                hidden.add(id(span))
    if not hidden:
        return text
    return "\n".join(
        "".join(span["text"] for span in line if id(span) not in hidden)
        for line in lines
    )


def _is_white(color: int) -> bool:
    return all((color >> shift) & 255 >= 250 for shift in (0, 8, 16))


def _colored_areas(page: Any) -> List[Tuple[float, float, float, float]]:
    """Where white letters can be read: pictures and filled shapes."""
    areas = [tuple(image["bbox"]) for image in page.get_image_info()]
    for drawing in page.get_drawings():
        fill = drawing.get("fill")
        if fill and min(fill) < 0.98:
            areas.append(tuple(drawing["rect"]))
    return areas


def _table_rows(table: object) -> List[str]:
    """Extract tab-separated rows from a docx/pptx table object."""
    rows: List[str] = []
    for row in table.rows:  # type: ignore[attr-defined]
        row_text = "\t".join(c.text.strip() for c in row.cells if c.text.strip())
        if row_text:
            rows.append(row_text)
    return rows


def _xlsx_sheet_rows(sheet: object) -> List[str]:
    """Extract non-empty rows from an openpyxl worksheet."""
    rows: List[str] = []
    for row in sheet.iter_rows(values_only=True):  # type: ignore[attr-defined]
        row_text = "\t".join("" if c is None else str(c) for c in row)
        if row_text.strip():
            rows.append(row_text)
    return rows


def _slide_text(slide: object, graphic_frame_cls: type) -> List[str]:
    """Extract text from all shapes on a single PPTX slide."""
    parts: List[str] = []
    for shape in slide.shapes:  # type: ignore[attr-defined]
        if isinstance(shape, graphic_frame_cls) and shape.has_table:
            parts.extend(_table_rows(shape.table))
        elif hasattr(shape, "text") and shape.text.strip():
            parts.append(shape.text.strip())
    return parts
