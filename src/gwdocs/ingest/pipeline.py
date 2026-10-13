"""End-to-end ingestion of one PDF into `<out_root>/<doc_id>/<version_id>/`."""
import json
import sys
import time
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import pymupdf

from gwdocs.ingest.extract import Block, extract_blocks, make_converter, merge_page_continuations
from gwdocs.ingest.images import select_images
from gwdocs.ingest.metadata import build_toc, read_metadata
from gwdocs.ingest.sections import SectionTracker, assign_section_paths, normalize_title
from gwdocs.ingest.writer import write_version
from gwdocs.registry import normalize_products

# Bump whenever a change to the ingestion code alters its output, so `registry.stale_versions` can
# list the versions to re-ingest from their `source.pdf`.
PIPELINE_VERSION = "1"
# Full documents are converted in runs of this many pages to bound memory and report progress.
RUN_PAGES = 20
MAX_HEADING_DEPTH = 6


def _log(message: str) -> None:
    print(f"[gwdocs.ingest] {message}", file=sys.stderr, flush=True)


def page_runs(pages: list[int], max_len: int = RUN_PAGES) -> list[tuple[int, int]]:
    """Group sorted 1-based pages into contiguous (first, last) runs of at most max_len pages."""
    runs: list[tuple[int, int]] = []
    for page in pages:
        if runs and page == runs[-1][1] + 1 and page - runs[-1][0] < max_len:
            runs[-1] = (runs[-1][0], page)
        else:
            runs.append((page, page))
    return runs


def _tool_versions() -> dict:
    versions = {}
    for name in ("gwdocs", "docling", "docling-core", "pymupdf"):
        try:
            versions[name] = version(name)
        except PackageNotFoundError:
            versions[name] = None
    return versions


def _finalize(blocks: list[Block]) -> tuple[list[Block], dict[str, int]]:
    """Drop decoration images, join code split by page breaks, name images, render headings, assign ids."""
    kept, dropped = select_images([b.image for b in blocks if b.kind == "image"])
    kept_ids = {id(image) for image in kept}
    # Page logos sit between a listing and its continuation, so join only once they are gone.
    blocks = merge_page_continuations([b for b in blocks if b.kind != "image" or id(b.image) in kept_ids])

    per_page: Counter = Counter()
    for block in blocks:
        if block.kind == "image":
            per_page[block.page] += 1
            image = block.image
            image.filename = f"p{block.page}_{per_page[block.page]}.png"
            alt = (image.caption or f"Figure on page {block.page}").replace("[", "(").replace("]", ")")
            block.text = f"![{alt}](images/{image.filename})"
        elif block.kind == "heading":
            depth = min(max(len(block.section_path), 1), MAX_HEADING_DEPTH)
            block.text = "#" * depth + " " + block.text

    numbers: dict[int, int] = defaultdict(int)
    for block in blocks:
        numbers[block.page] += 1
        block.id = f"p{block.page}-{numbers[block.page]}"
    return blocks, dropped


def _previous_manifest(version_dir: Path) -> dict:
    try:
        return json.loads((version_dir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ingest_pdf(pdf_path, out_root, pages: list[int] | None = None, products: list[str] | None = None) -> Path:
    """Convert a PDF into markdown, blocks, images and a manifest; return the version directory.

    `pages` (1-based) restricts conversion, mainly for tests; by default every page is converted.
    `products` tags the version (normalized); when omitted, a re-ingest keeps the previous tags.
    The PDF is kept as `source.pdf` in the version directory.
    """
    started = time.perf_counter()
    pdf_path, out_root = Path(pdf_path), Path(out_root)
    with pymupdf.open(pdf_path) as pdf:
        meta = read_metadata(pdf, pdf_path)
        toc = build_toc(pdf.get_toc())
        selected = sorted(set(pages)) if pages else list(range(1, pdf.page_count + 1))
        if selected[0] < 1 or selected[-1] > pdf.page_count:
            raise ValueError(f"pages must be within 1..{pdf.page_count}")

        converter = make_converter()
        tracker = SectionTracker(toc)
        running_header = normalize_title(meta.title)
        blocks: list[Block] = []
        for first, last in page_runs(selected):
            run_started = time.perf_counter()
            result = converter.convert(pdf_path, page_range=(first, last))
            run_blocks = [
                b
                for b in extract_blocks(result.document, pdf)
                if not (b.kind == "paragraph" and running_header and normalize_title(b.text) == running_header)
            ]
            assign_section_paths(run_blocks, tracker)
            blocks.extend(run_blocks)
            _log(f"{meta.doc_id}: pages {first}-{last} -> {len(run_blocks)} blocks in {time.perf_counter() - run_started:.1f}s")

        blocks, dropped = _finalize(blocks)
        images = [b.image for b in blocks if b.kind == "image"]
        version_dir = out_root / meta.doc_id / meta.version_id
        previous = _previous_manifest(version_dir)
        # Re-ingesting the same PDF (e.g. from the kept source.pdf) keeps its original file name.
        same_pdf = previous.get("source_sha256") == meta.source_sha256
        manifest = {
            **meta.to_dict(),
            "source_file": previous.get("source_file") if same_pdf and previous.get("source_file") else meta.source_file,
            "products": normalize_products(previous.get("products") if products is None else products),
            "pipeline_version": PIPELINE_VERSION,
            "toc": [asdict(entry) for entry in toc],
            "pages_converted": selected,
            "counts": {
                "blocks": len(blocks),
                "by_kind": dict(Counter(b.kind for b in blocks)),
                "images_kept": len(images),
                "images_dropped": dropped,
            },
            "ingested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "ingest_seconds": round(time.perf_counter() - started, 2),
            "tools": _tool_versions(),
        }
    # Written after closing the PDF: Windows cannot swap a version directory holding an open source.pdf.
    version_dir = write_version(version_dir, blocks, images, manifest, source_pdf=pdf_path)
    _log(f"{meta.doc_id}: wrote {version_dir} ({len(blocks)} blocks, {len(images)} images) in {manifest['ingest_seconds']}s")
    return version_dir
