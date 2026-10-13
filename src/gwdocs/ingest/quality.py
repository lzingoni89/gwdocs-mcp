"""Quality report for one ingested document version (counts only, no document content)."""
import json
import re
import sys
from collections import Counter
from pathlib import Path

# Paragraph text that reads like a code line the extractor missed.
_CODE_LIKE = re.compile(r"[{};]\s*$|^\s*(import|public|<\w+)")


def _code_body(fenced: str) -> str:
    return fenced.split("\n", 1)[1].rsplit("\n```", 1)[0] if "\n" in fenced else ""


def quality_report(version_dir) -> dict:
    """Summarize a version dir's manifest.json and blocks.jsonl into extraction quality counts."""
    version_dir = Path(version_dir)
    manifest = json.loads((version_dir / "manifest.json").read_text(encoding="utf-8"))
    lines = (version_dir / "blocks.jsonl").read_text(encoding="utf-8").splitlines()
    blocks = [json.loads(line) for line in lines if line.strip()]

    converted = manifest.get("pages_converted") or list(range(1, manifest["page_count"] + 1))
    with_blocks = {b["page"] for b in blocks}
    toc_titles = [e["title"] for e in manifest.get("toc", []) if e["title"].strip()]
    used = {title for b in blocks for title in b["section_path"]}
    title = manifest.get("title", "").strip()

    codes = [b for b in blocks if b["kind"] == "code"]
    continuations = sum(
        1
        for a, b in zip(blocks, blocks[1:])
        if a["kind"] == b["kind"] == "code" and b["page"] == a.get("page_end", a["page"]) + 1
    )
    tables = [b for b in blocks if b["kind"] == "table"]
    paragraphs = [b for b in blocks if b["kind"] == "paragraph"]
    return {
        "blocks": len(blocks),
        "by_kind": dict(Counter(b["kind"] for b in blocks)),
        "pages": {
            "total": manifest["page_count"],
            "converted": len(converted),
            "with_blocks": len(with_blocks),
            "without_blocks": [p for p in converted if p not in with_blocks],
        },
        "toc": {
            "entries": len(toc_titles),
            "used": sum(t in used for t in toc_titles),
            "missing": [t for t in toc_titles if t not in used],
        },
        "blocks_without_section": sum(not b["section_path"] for b in blocks),
        "replacement_chars": sum(b["text"].count("\ufffd") for b in blocks),
        "running_header_blocks": sum(bool(title) and b["text"].strip() == title for b in blocks),
        "code": {
            "total": len(codes),
            "single_line": sum("\n" not in _code_body(b["text"]).strip() for b in codes),
            "languages": dict(Counter(b["text"].split("\n", 1)[0].removeprefix("```") or "-" for b in codes)),
            # Consecutive code blocks on adjacent pages: a listing still split by a page break.
            "page_continuations": continuations,
        },
        "tables": {"total": len(tables), "empty_cells": sum(t["text"].count("|  |") for t in tables)},
        "code_like_paragraphs": sum(bool(_CODE_LIKE.search(b["text"])) for b in paragraphs),
    }


if __name__ == "__main__":
    print(json.dumps(quality_report(sys.argv[1]), ensure_ascii=False, indent=2))
