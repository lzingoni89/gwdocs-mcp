"""Document metadata from the cover pages, the PDF info dictionary and the outline (TOC)."""

import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import pymupdf

# Guidewire PDFs put the cover on page 1 and the "Product Name: ..." block on the copyright page.
COVER_PAGES = 3

_FIELDS = {
    "product_name": r"Product Name:\s*(.+)",
    "release": r"Product Release:\s*(.+)",
    "document_name": r"Document Name:\s*(.+)",
    "revision": r"Document Revision:\s*(.+)",
}
_DATE_FORMATS = ("%d-%B-%Y", "%d-%b-%Y", "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%Y-%m-%d")


@dataclass(frozen=True)
class TocEntry:
    level: int
    title: str
    page: int
    path: tuple[str, ...]


@dataclass(frozen=True)
class DocMetadata:
    doc_id: str
    version_id: str
    product_name: str | None
    release: str | None
    document_name: str
    revision: str | None
    title: str
    page_count: int
    source_file: str
    source_sha256: str

    def to_dict(self) -> dict:
        return asdict(self)


def parse_revision_date(text: str) -> str | None:
    """Parse a revision such as '25-September-2026' into an ISO date, or None."""
    text = " ".join(text.split())
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_cover_text(text: str) -> dict:
    """Extract product_name, release, document_name and ISO revision from cover/copyright text."""
    found = {}
    for key, pattern in _FIELDS.items():
        match = re.search(pattern, text)
        found[key] = match.group(1).strip() if match else None
    if not found["release"]:
        match = re.search(r"^Release:\s*(\S+)", text, re.MULTILINE)
        found["release"] = match.group(1) if match else None
    if found["revision"]:
        found["revision"] = parse_revision_date(found["revision"])
    return found


def slugify(text: str) -> str:
    text = re.sub(r"[™®©]", "", text)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def build_toc(raw_toc: list) -> list[TocEntry]:
    """Turn PyMuPDF `get_toc()` rows into entries with their title ancestry.

    Blank titles and the 'Contents' entry are skipped; their would-be children attach to the
    nearest shallower kept entry.
    """
    entries: list[TocEntry] = []
    stack: list[tuple[int, str]] = []
    for level, title, page, *_ in raw_toc:
        title = " ".join(title.split())
        if not title or title.casefold() == "contents":
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        entries.append(TocEntry(level, title, page, tuple(t for _, t in stack)))
    return entries


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_metadata(pdf: pymupdf.Document, pdf_path: Path) -> DocMetadata:
    cover_text = "\n".join(pdf[i].get_text() for i in range(min(COVER_PAGES, pdf.page_count)))
    cover = parse_cover_text(cover_text)
    title = " ".join((pdf.metadata or {}).get("title", "").split())
    document_name = cover["document_name"] or title or pdf_path.stem
    version_id = "_".join(part for part in (cover["release"], cover["revision"]) if part) or "unversioned"
    return DocMetadata(
        doc_id=slugify(document_name),
        version_id=version_id,
        product_name=cover["product_name"],
        release=cover["release"],
        document_name=document_name,
        revision=cover["revision"],
        title=title,
        page_count=pdf.page_count,
        source_file=pdf_path.name,
        source_sha256=file_sha256(pdf_path),
    )
