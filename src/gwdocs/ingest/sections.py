"""Assign TOC-based section paths to blocks, since Docling reports every heading at one level."""
import re

from gwdocs.ingest.metadata import TocEntry

LOOKAHEAD = 4


def normalize_title(text: str) -> str:
    """Casefold, drop punctuation and leading chapter numbers, collapse whitespace."""
    text = re.sub(r"[^\w\s]", " ", text.casefold())
    text = re.sub(r"^\s*\d+(\s+\d+)*\s+", "", text)
    return " ".join(text.split())


def _token_match(toc_token: str, heading_tokens: list[str]) -> bool:
    # TOC titles are often abbreviated ("env vars" for "environment variables").
    return any(h.startswith(toc_token) or toc_token.startswith(h) or h[:3] == toc_token[:3] for h in heading_tokens)


def _fuzzy_match(toc_title: str, heading: str) -> bool:
    toc_tokens, heading_tokens = toc_title.split(), heading.split()
    if not toc_tokens or not heading_tokens:
        return False
    matched = sum(_token_match(t, heading_tokens) for t in toc_tokens)
    return matched == len(toc_tokens) or (len(toc_tokens) > 2 and matched / len(toc_tokens) >= 0.75)


class SectionTracker:
    """Walks the TOC in step with the blocks of a document (in reading order).

    Headings advance through pending TOC entries (exact match within a small lookahead, then a
    fuzzy match restricted to the entry's own page). Entries whose page is already behind the
    current block can no longer match, so they are skipped and the last one becomes the current
    section. Headings that match nothing become a single sub-level under the current TOC path.
    """

    def __init__(self, toc: list[TocEntry], lookahead: int = LOOKAHEAD):
        self._toc = toc
        self._norm = [normalize_title(e.title) for e in toc]
        self._next = 0
        self._lookahead = lookahead
        self._path: list[str] = []
        self._sub: str | None = None

    def _sync_page(self, page: int) -> None:
        skipped = None
        while self._next < len(self._toc) and self._toc[self._next].page < page:
            skipped = self._toc[self._next]
            self._next += 1
        if skipped is not None:
            self._path, self._sub = list(skipped.path), None

    def _current(self) -> list[str]:
        return self._path + ([self._sub] if self._sub else [])

    def block(self, page: int) -> list[str]:
        self._sync_page(page)
        return self._current()

    def heading(self, text: str, page: int) -> list[str]:
        self._sync_page(page)
        norm = normalize_title(text)
        window = range(self._next, min(self._next + self._lookahead, len(self._toc)))
        match = next((j for j in window if self._norm[j] == norm), None)
        if match is None:
            match = next((j for j in window if self._toc[j].page == page and _fuzzy_match(self._norm[j], norm)), None)
        if match is None:
            self._sub = " ".join(text.split())
        else:
            self._path, self._sub = list(self._toc[match].path), None
            self._next = match + 1
        return self._current()


def assign_section_paths(blocks: list, tracker: SectionTracker) -> None:
    """Set `section_path` on each block (objects with kind, text, page) in order."""
    for block in blocks:
        if block.kind == "heading":
            block.section_path = tracker.heading(block.text, block.page)
        else:
            block.section_path = tracker.block(block.page)
