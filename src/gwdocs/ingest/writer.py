"""Render blocks to markdown and write a document version directory atomically."""
import json
import shutil
import time
import uuid
from pathlib import Path

from gwdocs.ingest.extract import Block
from gwdocs.ingest.images import RenderedImage

# Seconds to wait before each retry of a swap rename that Windows denied: antivirus scanners and the
# search indexer briefly lock freshly written files.
RENAME_RETRY_DELAYS = (0.5, 1, 2, 4, 8)


def _rename(src: Path, dest: Path) -> None:
    for delay in (*RENAME_RETRY_DELAYS, None):
        try:
            src.rename(dest)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def render_markdown(blocks: list[Block]) -> str:
    parts, page = [], None
    for block in blocks:
        if block.page != page:
            parts.append(f"<!-- page {block.page} -->")
            page = block.page
        parts.append(block.text)
    return "\n\n".join(parts) + "\n"


def write_version(
    version_dir: Path, blocks: list[Block], images: list[RenderedImage], manifest: dict, source_pdf: Path | None = None
) -> Path:
    """Build the version in a temporary sibling and swap it in, replacing any previous copy.

    `source_pdf` is kept as `source.pdf` so the version can be re-ingested when the pipeline improves.
    """
    version_dir.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:8]
    tmp = version_dir.with_name(f".{version_dir.name}.tmp-{token}")
    try:
        (tmp / "images").mkdir(parents=True)
        if source_pdf is not None:
            shutil.copyfile(source_pdf, tmp / "source.pdf")
        for image in images:
            (tmp / "images" / image.filename).write_bytes(image.png)
        (tmp / "document.md").write_text(render_markdown(blocks), encoding="utf-8")
        with open(tmp / "blocks.jsonl", "w", encoding="utf-8", newline="\n") as fh:
            for block in blocks:
                fh.write(json.dumps(block.to_json(), ensure_ascii=False) + "\n")
        (tmp / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    # Windows cannot rename onto an existing directory, so move the old copy aside first.
    old = version_dir.with_name(f".{version_dir.name}.old-{token}")
    try:
        if version_dir.exists():
            _rename(version_dir, old)
        try:
            _rename(tmp, version_dir)
        except BaseException:
            if old.exists():
                _rename(old, version_dir)
            raise
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return version_dir
