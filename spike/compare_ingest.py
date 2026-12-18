"""Spike: compare two ingested version directories (e.g. two Docling versions) without printing their text.

Usage: compare_ingest.py OLD_VERSION_DIR NEW_VERSION_DIR [RANGES] [EXAMPLES]
  RANGES   comma-separated 1-based pages or ranges reported separately, e.g. "13-14,37,30-45"
  EXAMPLES number of short (<= 80 chars) diff snippets per change class; 0 (default) prints none

Blocks are aligned page by page in reading order (sequence alignment on text hashes); blocks still
unmatched are then paired by text hash across pages (moved, same text). Changed pairs are classified.
"""

import difflib
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

FFFD = "�"
HYPHENS = re.compile(r"[\s\-­‐‑]+")
HEADING_MARKS = re.compile(r"^#+\s*")


def load(version_dir: Path) -> tuple[list[dict], dict]:
    with open(version_dir / "blocks.jsonl", encoding="utf-8") as fh:
        blocks = [json.loads(line) for line in fh if line.strip()]
    manifest = json.loads((version_dir / "manifest.json").read_text(encoding="utf-8"))
    return blocks, manifest


def digest(block: dict) -> str:
    return hashlib.sha256(f"{block['kind']}\0{block['text']}".encode()).hexdigest()


def parse_ranges(spec: str) -> list[tuple[str, set[int]]]:
    ranges = []
    for part in filter(None, spec.split(",")):
        first, _, last = part.partition("-")
        ranges.append((part, set(range(int(first), int(last or first) + 1))))
    return ranges


def classify(old: str, new: str) -> str:
    if old.split() == new.split():
        return "whitespace-only"
    if HYPHENS.sub("", old) == HYPHENS.sub("", new):
        return "hyphenation-only"
    if (FFFD in old) != (FFFD in new) or old.count(FFFD) != new.count(FFFD):
        return "other:replacement-char"
    if sorted(old.split()) == sorted(new.split()):
        return "other:word-order"
    old_words, new_words = set(old.split()), set(new.split())
    if old_words < new_words or new_words < old_words:
        return "other:text-added-or-dropped"
    return "other:content"


def snippet(old: str, new: str) -> str:
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            return f"{tag}: {old[max(i1 - 8, 0) : i2 + 8][:30]!r} -> {new[max(j1 - 8, 0) : j2 + 8][:30]!r}"
    return ""


def align(old: list[dict], new: list[dict]) -> tuple[list[tuple[dict, dict]], list[tuple[dict, dict]], list[dict], list[dict]]:
    """Return (identical pairs, changed pairs, only-old, only-new)."""
    identical, changed, only_old, only_new = [], [], [], []
    pages = sorted({b["page"] for b in old} | {b["page"] for b in new})
    for page in pages:
        a = [b for b in old if b["page"] == page]
        b = [x for x in new if x["page"] == page]
        matcher = difflib.SequenceMatcher(None, [digest(x) for x in a], [digest(x) for x in b], autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                identical.extend(zip(a[i1:i2], b[j1:j2]))
                continue
            left, right = list(a[i1:i2]), list(b[j1:j2])
            # Pair replaced blocks greedily by text similarity; weak matches stay one-sided.
            scored = sorted(
                ((difflib.SequenceMatcher(None, x["text"], y["text"], autojunk=False).ratio(), li, ri) for li, x in enumerate(left) for ri, y in enumerate(right)),
                reverse=True,
            )
            used_l, used_r = set(), set()
            for ratio, li, ri in scored:
                if ratio < 0.5 or li in used_l or ri in used_r:
                    continue
                used_l.add(li)
                used_r.add(ri)
                changed.append((left[li], right[ri]))
            only_old.extend(x for i, x in enumerate(left) if i not in used_l)
            only_new.extend(y for i, y in enumerate(right) if i not in used_r)

    by_hash: dict[str, list[dict]] = {}
    for block in only_new:
        by_hash.setdefault(digest(block), []).append(block)
    still_old = []
    for block in only_old:
        bucket = by_hash.get(digest(block))
        if bucket:
            identical.append((block, bucket.pop(0)))
        else:
            still_old.append(block)
    still_new = [b for bucket in by_hash.values() for b in bucket]
    return identical, changed, still_old, still_new


def report(title: str, old: list[dict], new: list[dict], examples: int) -> None:
    print(f"\n=== {title} ===")
    kinds = sorted({b["kind"] for b in old} | {b["kind"] for b in new})
    old_kinds, new_kinds = Counter(b["kind"] for b in old), Counter(b["kind"] for b in new)
    print(f"blocks: old={len(old)} new={len(new)}")
    print("by kind (old/new): " + ", ".join(f"{k}={old_kinds[k]}/{new_kinds[k]}" for k in kinds))

    old_pages, new_pages = Counter(b["page"] for b in old), Counter(b["page"] for b in new)
    differing = {p: (old_pages[p], new_pages[p]) for p in sorted(set(old_pages) | set(new_pages)) if old_pages[p] != new_pages[p]}
    print(f"pages with different block counts: {len(differing)} of {len(set(old_pages) | set(new_pages))}" + (f" {differing}" if differing else ""))

    identical, changed, only_old, only_new = align(old, new)
    moved = sum(1 for a, b in identical if a["page"] != b["page"])
    print(f"blocks identical={len(identical)} (moved page {moved}) changed={len(changed)} only-old={len(only_old)} only-new={len(only_new)}")
    print("  only-old by kind: " + str(dict(Counter(b["kind"] for b in only_old))))
    print("  only-new by kind: " + str(dict(Counter(b["kind"] for b in only_new))))
    print("  changed by kind (old->new): " + str(dict(Counter(f"{a['kind']}->{b['kind']}" for a, b in changed))))
    section_diff = sum(1 for a, b in identical + changed if a["section_path"] != b["section_path"])
    bbox_diff = sum(1 for a, b in identical if max(abs(x - y) for x, y in zip(a["bbox"], b["bbox"])) > 1.0)
    print(f"  matched blocks with different section_path: {section_diff}; identical blocks with bbox moved > 1pt: {bbox_diff}")

    old_heads = [HEADING_MARKS.sub("", b["text"]) for b in old if b["kind"] == "heading"]
    new_heads = [HEADING_MARKS.sub("", b["text"]) for b in new if b["kind"] == "heading"]
    head_ops = Counter(tag for tag, *_ in difflib.SequenceMatcher(None, old_heads, new_heads, autojunk=False).get_opcodes() if tag != "equal")
    levels_equal = [b["text"] for b in old if b["kind"] == "heading"] == [b["text"] for b in new if b["kind"] == "heading"]
    print(f"heading sequence equal: {old_heads == new_heads} (with levels: {levels_equal}); old={len(old_heads)} new={len(new_heads)} non-equal ops={dict(head_ops)}")

    for kind in ("table", "code"):
        pairs = [(a, b) for a, b in changed if a["kind"] == kind or b["kind"] == kind]
        unpaired = sum(1 for b in only_old if b["kind"] == kind) + sum(1 for b in only_new if b["kind"] == kind)
        print(f"{kind}: old={old_kinds[kind]} new={new_kinds[kind]} changed pairs={len(pairs)} unpaired={unpaired}")
    if any(a["kind"] == "table" for a, _ in changed):
        rows = Counter(
            "same-shape" if a["text"].count("\n") == b["text"].count("\n") and a["text"].count("|") == b["text"].count("|") else "shape-changed"
            for a, b in changed
            if a["kind"] == "table" and b["kind"] == "table"
        )
        print(f"  changed tables by shape (rows and cell separators): {dict(rows)}")
    code_pairs = [(a, b) for a, b in changed if a["kind"] == "code" and b["kind"] == "code"]
    if code_pairs:
        lines = Counter("same-line-count" if a["text"].count("\n") == b["text"].count("\n") else "line-count-changed" for a, b in code_pairs)
        print(f"  changed code by line count: {dict(lines)}")
    print(f"image: old={old_kinds['image']} new={new_kinds['image']}")
    print(f"U+FFFD chars: old={sum(b['text'].count(FFFD) for b in old)} new={sum(b['text'].count(FFFD) for b in new)}")

    classes: Counter = Counter()
    samples: dict[str, list[str]] = {}
    for a, b in changed:
        if a["kind"] != b["kind"]:
            continue
        label = classify(a["text"], b["text"])
        classes[(a["kind"], label)] += 1
        if examples and len(samples.setdefault(label, [])) < examples:
            samples[label].append(f"{a['id']}/{b['id']} {snippet(a['text'], b['text'])}"[:80])
    for kind in sorted({k for k, _ in classes}):
        print(f"changed {kind} classes: " + str({label: n for (k, label), n in sorted(classes.items()) if k == kind}))
    for label, lines in samples.items():
        for line in lines:
            print(f"  [{label}] {line}")


def main() -> None:
    old_dir, new_dir = Path(sys.argv[1]), Path(sys.argv[2])
    ranges = parse_ranges(sys.argv[3]) if len(sys.argv) > 3 else []
    examples = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    old, old_manifest = load(old_dir)
    new, new_manifest = load(new_dir)

    print("manifest:")
    for key in ("doc_id", "version_id", "title", "pipeline_version", "pages_converted", "toc", "products"):
        print(f"  {key} equal: {old_manifest.get(key) == new_manifest.get(key)}")
    print(f"  tools old={old_manifest.get('tools')} new={new_manifest.get('tools')}")
    print(f"  counts old={old_manifest.get('counts')}")
    print(f"  counts new={new_manifest.get('counts')}")
    pages = len(old_manifest.get("pages_converted") or []) or 1
    old_s, new_s = old_manifest.get("ingest_seconds", 0), new_manifest.get("ingest_seconds", 0)
    print(f"  ingest seconds old={old_s} ({old_s / pages:.2f}/page) new={new_s} ({new_s / pages:.2f}/page)")
    old_images = sorted(p.name for p in (old_dir / "images").glob("*.png"))
    new_images = sorted(p.name for p in (new_dir / "images").glob("*.png"))
    same_bytes = sum(1 for n in set(old_images) & set(new_images) if (old_dir / "images" / n).read_bytes() == (new_dir / "images" / n).read_bytes())
    print(f"  image files old={len(old_images)} new={len(new_images)} same name={len(set(old_images) & set(new_images))} same bytes={same_bytes}")

    report("all pages", old, new, examples)
    for label, pages_in in ranges:
        report(f"pages {label}", [b for b in old if b["page"] in pages_in], [b for b in new if b["page"] in pages_in], examples)


if __name__ == "__main__":
    main()
