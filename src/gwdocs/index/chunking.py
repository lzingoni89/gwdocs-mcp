"""Group ordered blocks into search chunks that respect sections, headings, code and tables."""

from dataclasses import dataclass

TARGET_CHARS = 1800
MAX_CHARS = 3000
SEPARATOR = "\n\n"


@dataclass(frozen=True)
class Chunk:
    section_path: tuple[str, ...]
    page_start: int
    page_end: int
    kinds: tuple[str, ...]
    text: str


@dataclass
class _Unit:
    kind: str
    page: int
    text: str
    page_end: int = 0  # last page of a block continued across page breaks; 0 means same as page


def _is_table_row(line: str) -> bool:
    return line.lstrip().startswith("|")


def split_table(text: str, max_chars: int = MAX_CHARS) -> list[str]:
    """Split a markdown table by rows, repeating any caption plus the header in every piece.

    A single row larger than the budget still becomes its own piece; rows are never cut.
    """
    lines = text.splitlines()
    first = next((i for i, line in enumerate(lines) if _is_table_row(line)), None)
    if first is None or len(text) <= max_chars:
        return [text]
    header_end = first + 2 if first + 1 < len(lines) and set(lines[first + 1].strip()) <= set("|-: ") else first + 1
    head, rows = lines[:header_end], lines[header_end:]
    head_len = sum(len(line) + 1 for line in head)
    pieces, current, size = [], [], head_len
    for row in rows:
        if current and size + len(row) + 1 > max_chars:
            pieces.append("\n".join(head + current))
            current, size = [], head_len
        current.append(row)
        size += len(row) + 1
    if current:
        pieces.append("\n".join(head + current))
    return pieces


def _split_words(text: str, max_chars: int) -> list[str]:
    """Split prose on spaces so each piece fits; a single huge word stays whole."""
    pieces, current = [], ""
    for word in text.split(" "):
        candidate = f"{current} {word}" if current else word
        if current and len(candidate) > max_chars:
            pieces.append(current.strip())
            current = word
        else:
            current = candidate
    if current.strip():
        pieces.append(current.strip())
    return pieces


def _units(block: dict, max_chars: int) -> list[_Unit]:
    kind, page, text = block["kind"], block["page"], block["text"]
    if len(text) <= max_chars or kind in ("code", "image", "heading"):
        return [_Unit(kind, page, text, block.get("page_end", page))]
    if kind == "table":
        return [_Unit(kind, page, piece) for piece in split_table(text, max_chars)]
    return [_Unit(kind, page, piece) for piece in _split_words(text, max_chars)]


def _make_chunk(path: tuple[str, ...], units: list[_Unit]) -> Chunk:
    return Chunk(
        section_path=path,
        page_start=min(u.page for u in units),
        page_end=max(max(u.page, u.page_end) for u in units),
        kinds=tuple(dict.fromkeys(u.kind for u in units)),
        text=SEPARATOR.join(u.text for u in units),
    )


def chunk_blocks(blocks: list[dict], target: int = TARGET_CHARS, max_chars: int = MAX_CHARS) -> list[Chunk]:
    """Chunk ordered blocks: one section per chunk, a heading opens a new chunk, ~target chars each.

    Code blocks and fitting tables are atomic; oversized tables are split by rows and oversized prose
    by words. Image markdown stays inline. Chunks made only of headings are dropped because the
    section path is already part of every chunk's indexed context.
    """
    chunks: list[Chunk] = []
    path: tuple[str, ...] | None = None
    current: list[_Unit] = []
    size = 0

    def flush() -> None:
        nonlocal current, size
        if any(u.kind != "heading" for u in current):
            chunks.append(_make_chunk(path, current))
        current, size = [], 0

    for block in blocks:
        block_path = tuple(block["section_path"])
        if block_path != path or block["kind"] == "heading":
            flush()
            path = block_path
        for unit in _units(block, max_chars):
            added = len(unit.text) + (len(SEPARATOR) if current else 0)
            if current and (size >= target or size + added > max_chars) and not _heading_tail(current):
                flush()
                added = len(unit.text)
            current.append(unit)
            size += added
    flush()
    return chunks


def _heading_tail(units: list[_Unit]) -> bool:
    """True while the chunk holds only headings, so a heading is never left alone before its body."""
    return all(u.kind == "heading" for u in units)
