"""Rebuild code block layout from PyMuPDF spans and guess the code language."""
import json
import re
from statistics import median
from typing import NamedTuple

import pymupdf

# Spans whose baselines differ by less than this (points) belong to the same line.
SAME_LINE_TOLERANCE = 2.0
# Padding (points) around a Docling bbox so edge glyphs are not clipped away.
CLIP_PADDING = 2.0


class Span(NamedTuple):
    x0: float
    x1: float
    y: float  # baseline
    text: str


class CodeLayout(NamedTuple):
    text: str
    x0: float  # left edge (points) of the least indented line, i.e. column 0 of `text`
    char_width: float  # average glyph width (points); 0 when unknown


def page_spans(page: pymupdf.Page, rect: pymupdf.Rect) -> list[dict]:
    """Raw PyMuPDF text spans inside `rect`, padded slightly."""
    clip = pymupdf.Rect(rect.x0 - CLIP_PADDING, rect.y0 - CLIP_PADDING, rect.x1 + CLIP_PADDING, rect.y1 + CLIP_PADDING)
    spans = []
    for block in page.get_text("dict", clip=clip)["blocks"]:
        for line in block.get("lines", []):
            spans.extend(s for s in line["spans"] if s["text"].strip())
    return spans


def is_monospace(spans: list[dict]) -> bool:
    """True when every non-blank span uses a monospaced font."""
    return bool(spans) and all(
        s["flags"] & pymupdf.TEXT_FONT_MONOSPACED or re.search(r"mono|courier|consolas", s["font"], re.I) for s in spans
    )


def to_spans(raw_spans: list[dict]) -> list[Span]:
    return [Span(s["bbox"][0], s["bbox"][2], s["origin"][1], s["text"]) for s in raw_spans]


def rebuild_code_text(spans: list[Span]) -> str:
    """Rebuild lines, blank lines and leading indentation from span positions."""
    return layout_code(spans).text


def layout_code(spans: list[Span]) -> CodeLayout:
    """Code text rebuilt from spans, with the geometry needed to join it to another fragment.

    Indentation is measured in average character widths from the leftmost glyph of the block,
    which is exact for the monospaced fonts used in code samples.
    """
    spans = [s for s in spans if s.text.strip()]
    if not spans:
        return CodeLayout("", 0.0, 0.0)
    char_width = sum(s.x1 - s.x0 for s in spans) / sum(len(s.text) for s in spans)

    rows: list[list[Span]] = []
    for span in sorted(spans, key=lambda s: (s.y, s.x0)):
        if rows and abs(span.y - rows[-1][0].y) < SAME_LINE_TOLERANCE:
            rows[-1].append(span)
        else:
            rows.append([span])

    lines = []
    for row in rows:
        row.sort(key=lambda s: s.x0)
        # Leading spaces inside the first span still count as indentation.
        first = row[0]
        start = first.x0 + (len(first.text) - len(first.text.lstrip(" "))) * char_width
        text, cursor = "", None
        for span in row:
            if cursor is not None:
                text += " " * max(0, round((span.x0 - cursor) / char_width))
            text += span.text
            cursor = span.x1
        lines.append((start, row[0].y, text.strip()))

    min_x = min(start for start, _, _ in lines)
    gaps = [b[1] - a[1] for a, b in zip(lines, lines[1:])]
    line_height = median(gaps) if gaps else 0
    out = []
    for i, (start, _, text) in enumerate(lines):
        if i and line_height:
            out.extend([""] * max(0, round(gaps[i - 1] / line_height) - 1))
        out.append(" " * round((start - min_x) / char_width) + text)
    return CodeLayout("\n".join(out), min_x, char_width)


def join_code(first: CodeLayout, second: CodeLayout) -> CodeLayout:
    """Append `second` to `first`, keeping their relative indentation.

    Each part is indented by its offset from the leftmost of the two origins, so a continuation
    that starts further right (or left) than the first part keeps its nesting.
    """
    char_width = first.char_width or second.char_width
    x0 = min(first.x0, second.x0)

    def shifted(part: CodeLayout) -> list[str]:
        pad = " " * max(0, round((part.x0 - x0) / char_width)) if char_width else ""
        return [pad + line if line else line for line in part.text.splitlines()]

    return CodeLayout("\n".join(shifted(first) + shifted(second)), x0, char_width)


def detect_language(code: str) -> str:
    """Best-effort fence language for Guidewire docs: java, xml, json, yaml, gosu, properties, bash."""
    text = code.strip()
    if not text:
        return ""
    lines = [line for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    if text.startswith("<") and text.rstrip().endswith(">"):
        return "xml"
    if text[0] in "{[":
        try:
            json.loads(text)
            return "json"
        except ValueError:
            if re.search(r'"[^"]+"\s*:', text):
                return "json"
    if re.search(r"^\s*uses\s+[\w.]+|^\s*function\s+\w+\(|\bvar\s+\w+\s*:\s*\w+|\bproperty\s+get\b", text, re.M):
        return "gosu"
    if re.search(
        r"^\s*(import|package)\s+[\w.]+;|\b(public|private|protected)\s+(class|void|static|final)|@Override|"
        r"\bnew\s+\w+\(|(^|\.)(from|to|routeId|process|log|setBody|rest|get|post)\(",
        text,
        re.M,
    ):
        return "java"
    if re.search(r"^\s*(\$ |\./gradlew|gradlew|export |curl |cd |git |mvn |#!/bin/)", code, re.M):
        return "bash"
    if lines and sum(bool(re.match(r"^\s*[\w.\-]+\s*[=:]\s*\S", line)) for line in lines) / len(lines) >= 0.6 and all(
        "=" in line or ":" not in line for line in lines
    ):
        return "properties"
    if lines and sum(bool(re.match(r"^\s*(- )?[\w.\-\"']+:(\s|$)", line)) for line in lines) / len(lines) >= 0.6:
        return "yaml"
    return ""
