"""Read back indexed content: sections, pages, documents and image files."""
import json
import sqlite3
from pathlib import Path, PureWindowsPath

from gwdocs.index.paths import from_stored_path
from gwdocs.index.versions import version_rank


def safe_join(base: Path, rel: str) -> Path:
    """Resolve `rel` under `base`, rejecting empty, absolute, drive-qualified and `..` paths."""
    win = PureWindowsPath(rel or "")
    if not rel or not rel.strip() or win.drive or win.root or ".." in win.parts:
        raise ValueError(f"invalid relative path: {rel!r}")
    root = Path(base).resolve()
    target = (root / win.as_posix()).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"path escapes {root}: {rel!r}")
    return target


def _section_summary(row: sqlite3.Row) -> dict:
    return {
        "section_id": row["section_id"],
        "title": row["title"],
        "path": json.loads(row["path"]),
        "page_start": row["page_start"],
        "page_end": row["page_end"],
    }


def get_section(conn: sqlite3.Connection, section_id: str, include_subsections: bool = True) -> dict:
    """Markdown of a section rebuilt from its blocks, optionally with all nested subsections."""
    row = conn.execute(
        "SELECT s.*, d.doc_id, d.document_name, d.release FROM sections s"
        " JOIN documents d ON d.version_key = s.version_key WHERE s.section_id = ?",
        (section_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"unknown section: {section_id}")
    path = json.loads(row["path"])
    others = conn.execute("SELECT * FROM sections WHERE version_key = ? ORDER BY ord", (row["version_key"],)).fetchall()
    descendants = [s for s in others if (p := json.loads(s["path"]))[: len(path)] == path and len(p) > len(path)]
    # Children are the nearest indexed descendants; partial ingests can leave gaps in the tree.
    paths = [json.loads(s["path"]) for s in descendants]
    children = [
        s for s, p in zip(descendants, paths) if not any(len(q) < len(p) and p[: len(q)] == q for q in paths)
    ]
    # The parent is the nearest indexed ancestor, so callers can widen a narrow hit.
    ancestors = [s for s in others if (p := json.loads(s["path"])) == path[: len(p)] and len(p) < len(path)]
    parent = max(ancestors, key=lambda s: len(json.loads(s["path"])), default=None)
    included = [row, *descendants] if include_subsections else [row]
    blocks = conn.execute(
        "SELECT text, page FROM blocks WHERE section_id IN (SELECT value FROM json_each(?)) ORDER BY ord",
        (json.dumps([s["section_id"] for s in included]),),
    ).fetchall()
    pages = [b["page"] for b in blocks] or [row["page_start"]]
    return {
        "section_id": section_id,
        "version_key": row["version_key"],
        "doc_id": row["doc_id"],
        "document_name": row["document_name"],
        "release": row["release"],
        "path": path,
        "title": row["title"],
        "depth": row["depth"],
        "page_start": min(pages),
        "page_end": max(pages),
        "markdown": "\n\n".join(b["text"] for b in blocks),
        "parent": _section_summary(parent) if parent is not None else None,
        "children": [_section_summary(s) for s in children],
    }


def get_page(conn: sqlite3.Connection, version_key: str, page: int) -> dict:
    """Markdown of one page's blocks, with a comment marking each section the page passes through."""
    doc = conn.execute("SELECT document_name FROM documents WHERE version_key = ?", (version_key,)).fetchone()
    if doc is None:
        raise KeyError(f"unknown document version: {version_key}")
    rows = conn.execute(
        "SELECT b.text, b.section_id, s.path FROM blocks b JOIN sections s ON s.section_id = b.section_id"
        " WHERE b.version_key = ? AND b.page = ? ORDER BY b.ord",
        (version_key, page),
    ).fetchall()
    parts, sections, current = [], [], None
    for row in rows:
        if row["section_id"] != current:
            current = row["section_id"]
            path = json.loads(row["path"])
            sections.append({"section_id": current, "path": path})
            parts.append(f"<!-- section: {' > '.join(path)} -->")
        parts.append(row["text"])
    return {
        "version_key": version_key,
        "document_name": doc["document_name"],
        "page": page,
        "markdown": "\n\n".join(parts),
        "sections": sections,
    }


def list_documents(conn: sqlite3.Connection) -> list[dict]:
    """Every indexed version, grouped by document and newest first."""
    rows = conn.execute(
        "SELECT d.version_key, d.doc_id, d.version_id, d.document_name, d.release, d.revision, d.products, d.status,"
        " d.source_sha256, d.path, d.ingested_at, COALESCE(json_extract(d.manifest, '$.imported_at'), d.ingested_at)"
        " AS imported_at, json_extract(d.manifest, '$.page_count') AS page_count,"
        " json_extract(d.manifest, '$.pipeline_version') AS pipeline_version,"
        " (SELECT count(*) FROM chunks c WHERE c.version_key = d.version_key) AS chunks"
        " FROM documents d ORDER BY d.doc_id"
    ).fetchall()
    docs = [{**dict(row), "products": json.loads(row["products"])} for row in rows]
    docs.sort(key=lambda d: version_rank(d["imported_at"], d["version_key"]), reverse=True)
    docs.sort(key=lambda d: d["doc_id"])
    return docs


def resolve_image(conn: sqlite3.Connection, version_key: str, image_rel_path: str) -> Path:
    """Absolute path of an image referenced from a version's markdown (e.g. `images/p13_1.png`)."""
    row = conn.execute("SELECT path FROM documents WHERE version_key = ?", (version_key,)).fetchone()
    if row is None:
        raise KeyError(f"unknown document version: {version_key}")
    path = safe_join(from_stored_path(conn, row["path"]), image_rel_path)
    if not path.is_file():
        raise FileNotFoundError(f"image not found: {image_rel_path}")
    return path
