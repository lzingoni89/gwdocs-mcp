"""Assign TOC-based section paths to blocks, since Docling reports every heading at one level."""
import re

from gwdocs.ingest.metadata import TocEntry

LOOKAHEAD = 4
# Words ignored when counting the words a heading shares with a TOC title.
_STOPWORDS = {"and", "the", "for", "with", "from", "into", "your"}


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


def _content_tokens(text: str) -> list[str]:
    return [t for t in text.split() if len(t) > 2 and t not in _STOPWORDS]


def _stem(token: str) -> str:
    return re.sub(r"(ing|ed|es|s|e)$", "", token)


def _same_word(a: str, b: str) -> bool:
    # Stricter than _token_match: "naming" matches "name", "property" does not match "procedure".
    a, b = _stem(a), _stem(b)
    return a.startswith(b) or b.startswith(a) if min(len(a), len(b)) >= 3 else a == b


def _shared_words(toc_title: str, heading: str) -> tuple[int, int]:
    """(TOC content words found in the heading, TOC content words)."""
    toc_tokens, heading_tokens = _content_tokens(toc_title), _content_tokens(heading)
    return sum(any(_same_word(t, h) for h in heading_tokens) for t in toc_tokens), len(toc_tokens)


class SectionTracker:
    """Walks the TOC in step with the blocks of a document (in reading order).

    Headings advance through pending TOC entries (exact match within a small lookahead, then a
    fuzzy match restricted to the entry's own page). A match may skip pending entries (TOC titles
    that never show up as headings) only when it stays on the heading's page and does not jump
    into another branch. Failing that, the next pending entry on the heading's page matches a
    heading sharing at least two words and half of its own words (a single shared word, such as
    "component" or "client", also links unrelated subheadings and is not enough), unless a later
    heading on the same page matches that entry better.
    Entries whose page is already behind the current block can no longer match, so they are
    skipped and the last one becomes the current section. Headings that match nothing become a
    single sub-level under the current TOC path.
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

    def _can_skip_to(self, j: int, page: int) -> bool:
        """Whether matching entry j may skip the pending entries before it."""
        target = self._toc[j]
        if j > self._next and target.page > page:
            return False
        # Skipping a shallower entry that is not an ancestor would move the match into another branch.
        return all(
            s.level >= target.level or target.path[: len(s.path)] == s.path for s in self._toc[self._next : j]
        )

    def _weak_match(self, norm: str, page: int, later: list[str]) -> int | None:
        if self._next >= len(self._toc) or self._toc[self._next].page != page:
            return None
        entry = self._norm[self._next]
        shared, total = _shared_words(entry, norm)
        if shared < 2 or 2 * shared < total:
            return None
        for other in map(normalize_title, later):
            if other == entry or _fuzzy_match(entry, other) or _shared_words(entry, other)[0] > shared:
                return None
        return self._next

    def heading(self, text: str, page: int, later: list[str] = ()) -> list[str]:
        """Section path for a heading; `later` holds the texts of the headings after it on its page."""
        self._sync_page(page)
        norm = normalize_title(text)
        window = [j for j in range(self._next, min(self._next + self._lookahead, len(self._toc))) if self._can_skip_to(j, page)]
        match = next((j for j in window if self._norm[j] == norm), None)
        if match is None:
            match = next((j for j in window if self._toc[j].page == page and _fuzzy_match(self._norm[j], norm)), None)
        if match is None:
            match = self._weak_match(norm, page, later)
        if match is None:
            self._sub = " ".join(text.split())
        else:
            self._path, self._sub = list(self._toc[match].path), None
            self._next = match + 1
        return self._current()


def assign_section_paths(blocks: list, tracker: SectionTracker) -> None:
    """Set `section_path` on each block (objects with kind, text, page) in order."""
    for i, block in enumerate(blocks):
        if block.kind == "heading":
            later = [b.text for b in blocks[i + 1 :] if b.kind == "heading" and b.page == block.page]
            block.section_path = tracker.heading(block.text, block.page, later)
        else:
            block.section_path = tracker.block(block.page)
