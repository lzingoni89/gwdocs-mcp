"""Document version registry: dedup, product tags, library sync and removal of document versions.

The library directory is the source of truth; the index follows it. Statuses (current/superseded) are
derived by the index on every change, so the registry only decides what to (re)index or remove.
"""

import json
import os
import re
import shutil
import sqlite3
import uuid
from pathlib import Path

from gwdocs.fsretry import RENAME_RETRY_DELAYS, retry_on_permission_error
from gwdocs.index.embed import Embedder
from gwdocs.index.paths import from_stored_path
from gwdocs.index.retrieve import safe_join
from gwdocs.index.schema import REINDEX_PENDING, SearchIndexError, check_format, delete_meta, transaction
from gwdocs.index.store import index_version, remove_version, update_metadata, upgrade_index
from gwdocs.index.versions import recompute_statuses

KNOWN_PRODUCTS = ("PolicyCenter", "BillingCenter", "ClaimCenter", "IntegrationGateway", "AppEvents")
PRODUCT_MAP = "products.json"


def _product_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.casefold())


_CANONICAL_PRODUCTS = {_product_key(name): name for name in KNOWN_PRODUCTS}


def normalize_products(products) -> list[str]:
    """Known products in canonical spelling (`policy center` -> `PolicyCenter`), other tags with collapsed
    whitespace; blanks dropped, duplicates (ignoring case and punctuation) removed, order kept."""
    result: dict[str, str] = {}
    for product in products or []:
        name = " ".join(str(product).split())
        key = _product_key(name)
        if key and key not in result:
            result[key] = _CANONICAL_PRODUCTS.get(key, name)
    return list(result.values())


def read_manifest(version_dir) -> dict:
    return json.loads((Path(version_dir) / "manifest.json").read_text(encoding="utf-8"))


def _write_atomic(path: Path, text: str) -> None:
    """Replace `path` atomically so readers never see a partial file."""
    tmp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        tmp.write_text(text, encoding="utf-8")
        retry_on_permission_error(lambda: os.replace(tmp, path), RENAME_RETRY_DELAYS)
    finally:
        tmp.unlink(missing_ok=True)


def write_manifest(version_dir, manifest: dict) -> None:
    _write_atomic(Path(version_dir) / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))


def set_products(version_dir, products) -> list[str]:
    """Tag a version with products; the index picks them up on the next (re)index or sync."""
    manifest = read_manifest(version_dir)
    manifest["products"] = normalize_products(products)
    write_manifest(version_dir, manifest)
    return manifest["products"]


def read_product_map(library_dir) -> dict[str, list[str]]:
    """`<library>/products.json`: the product tags of each doc_id, applied to all its versions (also future
    ones). A missing file is an empty map; a malformed one raises ValueError instead of dropping tags."""
    path = Path(library_dir) / PRODUCT_MAP
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as exc:  # JSONDecodeError, UnicodeDecodeError
        raise ValueError(f"invalid product map {path}: {exc}") from None
    if not isinstance(data, dict) or not all(isinstance(products, list) for products in data.values()):
        raise ValueError(f'invalid product map {path}: expected {{"<doc_id>": ["<product>", ...]}}')
    return {doc_id: normalize_products(products) for doc_id, products in data.items()}


def write_product_map(library_dir, mapping: dict) -> None:
    path = Path(library_dir) / PRODUCT_MAP
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, json.dumps(mapping, ensure_ascii=False, indent=2, sort_keys=True))


def remember_products(library_dir, doc_id: str, products) -> list[str]:
    """Record a document's products in the product map; no products removes its entry."""
    mapping = read_product_map(library_dir)
    products = normalize_products(products)
    if products:
        mapping[doc_id] = products
    else:
        mapping.pop(doc_id, None)
    write_product_map(library_dir, mapping)
    return products


def apply_product_map(library_dir, version_dir, mapping: dict | None = None) -> bool:
    """Tag a version with its document's products from the map (read from the library unless given);
    documents not in the map keep their manifest tags. Returns whether the manifest changed."""
    mapping = read_product_map(library_dir) if mapping is None else mapping
    manifest = read_manifest(version_dir)
    products = mapping.get(manifest["doc_id"])
    if products is None or manifest.get("products") == products:
        return False
    manifest["products"] = products
    write_manifest(version_dir, manifest)
    return True


def _fingerprint(manifest: dict) -> tuple:
    # Same PDF, same pipeline and same pages produce the same blocks, so indexing again is wasted work.
    return (manifest.get("source_sha256"), manifest.get("pipeline_version"), manifest.get("pages_converted"))


def index_decision(manifest: dict, indexed: dict | None, duplicate_of: str | None, force: bool = False) -> str:
    """`indexed`, `reindexed`, `unchanged` or `duplicate` for an on-disk manifest.

    `indexed` is the manifest stored in the index for the same version key (None when absent) and
    `duplicate_of` another indexed version key with the same PDF hash.
    """
    if indexed is None:
        return "duplicate" if duplicate_of and not force else "indexed"
    if not force and manifest.get("source_sha256") and _fingerprint(manifest) == _fingerprint(indexed):
        return "unchanged"
    return "reindexed"


def register_version(conn: sqlite3.Connection, version_dir, embedder: Embedder, *, force: bool = False) -> dict:
    """Index a version directory unless it is already indexed as is or duplicates another version's PDF.

    Returns `{"version_key", "status"}` plus `duplicate_of` for duplicates and the index `stats` when it
    indexed. Unchanged versions still refresh their manifest metadata (e.g. products) without embedding.
    """
    check_format(conn, allow_pending=True)
    version_dir = Path(version_dir).resolve()
    manifest = read_manifest(version_dir)
    key = f"{manifest['doc_id']}/{manifest['version_id']}"
    row = conn.execute("SELECT manifest FROM documents WHERE version_key = ?", (key,)).fetchone()
    duplicate_of = None
    if row is None and manifest.get("source_sha256"):
        other = conn.execute(
            "SELECT version_key FROM documents WHERE source_sha256 = ? AND version_key != ? ORDER BY version_key LIMIT 1",
            (manifest["source_sha256"], key),
        ).fetchone()
        duplicate_of = other[0] if other else None
    status = index_decision(manifest, json.loads(row["manifest"]) if row else None, duplicate_of, force)
    result = {"version_key": key, "status": status}
    if status == "duplicate":
        result["duplicate_of"] = duplicate_of
    elif status == "unchanged":
        update_metadata(conn, version_dir, manifest)
    else:
        result["stats"] = index_version(conn, version_dir, embedder)
    return result


def scan_library(library_dir) -> list[Path]:
    """Version directories `<library>/<doc_id>/<version_id>/` holding a manifest, skipping hidden
    in-progress builds (`.<version>.tmp-*`) and set-aside copies (`.<version>.old-*`)."""
    root = Path(library_dir).resolve()
    if not root.is_dir():
        return []
    return sorted(
        manifest.parent for manifest in root.glob("*/*/manifest.json") if manifest.is_file() and not any(part.startswith(".") for part in manifest.parent.relative_to(root).parts)
    )


def sync_library(conn: sqlite3.Connection, library_dir, embedder: Embedder, *, force: bool = False) -> dict:
    """Make the index match the library: drop versions whose directory is gone, then register every
    version directory, tagged from the product map first. Unchanged versions cost no embedding;
    per-version failures (unreadable files, database errors, an embedding model other than the index's)
    are reported and the rest still sync, while a malformed product map fails the whole sync up front.

    `force` re-indexes every version and so also upgrades an index in an older format; without it such an
    index is refused (`IndexFormatError`)."""
    product_map = read_product_map(library_dir)
    if force:
        upgrade_index(conn, embedder)
    else:
        check_format(conn)
    report: dict[str, list] = {key: [] for key in ("indexed", "reindexed", "unchanged", "duplicate", "removed", "errors")}
    # Removing first lets a version that moved to a new key be indexed instead of flagged as duplicate.
    for row in conn.execute("SELECT version_key, path FROM documents ORDER BY version_key").fetchall():
        if not (from_stored_path(conn, row["path"]) / "manifest.json").is_file():
            remove_version(conn, row["version_key"])
            report["removed"].append(row["version_key"])
    for version_dir in scan_library(library_dir):
        try:
            apply_product_map(library_dir, version_dir, product_map)
            result = register_version(conn, version_dir, embedder, force=force)
        except (OSError, ValueError, KeyError, sqlite3.Error, SearchIndexError) as exc:
            report["errors"].append({"path": str(version_dir), "error": f"{type(exc).__name__}: {exc}"})
            continue
        if result["status"] == "duplicate":
            report["duplicate"].append({"version_key": result["version_key"], "duplicate_of": result["duplicate_of"]})
        else:
            report[result["status"]].append(result["version_key"])
    with transaction(conn):
        for (doc_id,) in conn.execute("SELECT DISTINCT doc_id FROM documents").fetchall():
            recompute_statuses(conn, doc_id)
        refreshed = set(report["indexed"]) | set(report["reindexed"])
        if force and all(key in refreshed for (key,) in conn.execute("SELECT version_key FROM documents")):
            delete_meta(conn, REINDEX_PENDING)  # every indexed version is now in the current index format
    return report


def _library_version_dir(library_dir, version_key: str) -> tuple[Path, str]:
    """Resolve `doc_id/version_id` strictly inside the library, rejecting traversal and other shapes."""
    root = Path(library_dir).resolve()
    target = safe_join(root, version_key)
    parts = target.relative_to(root).parts
    if len(parts) != 2 or any(part.startswith(".") for part in parts):
        raise ValueError(f"version key must be <doc_id>/<version_id>: {version_key!r}")
    return target, "/".join(parts)


def remove_document_version(conn: sqlite3.Connection, library_dir, version_key: str, delete_files: bool = False) -> dict:
    """Remove a version from the index (promoting the next newest) and, if asked, delete its directory."""
    target, key = _library_version_dir(library_dir, version_key)
    delete = delete_files and target.is_dir()
    if delete and not (target / "manifest.json").is_file():
        raise ValueError(f"not a document version directory: {key}")
    removed = remove_version(conn, key)
    if delete:
        shutil.rmtree(target)
        if not any(target.parent.iterdir()):
            target.parent.rmdir()
    return {"version_key": key, "removed_from_index": removed, "deleted_files": delete}


def stale_versions(library_dir, pipeline_version: str | None = None) -> list[dict]:
    """Versions ingested by another (or an unrecorded) pipeline version; re-ingest them from `source_pdf`.

    `pipeline_version` defaults to the current `gwdocs.ingest.pipeline.PIPELINE_VERSION`.
    """
    if pipeline_version is None:
        # Imported lazily: the ingestion pipeline pulls in Docling, which is slow to load.
        from gwdocs.ingest.version import PIPELINE_VERSION as pipeline_version
    root = Path(library_dir).resolve()
    stale = []
    for version_dir in scan_library(root):
        try:
            manifest = read_manifest(version_dir)
        except (OSError, ValueError):
            manifest = {}
        found = manifest.get("pipeline_version")
        if found == pipeline_version:
            continue
        key = f"{manifest['doc_id']}/{manifest['version_id']}" if {"doc_id", "version_id"} <= manifest.keys() else None
        source = version_dir / "source.pdf"
        stale.append(
            {
                "version_key": key or "/".join(version_dir.relative_to(root).parts),
                "version_dir": version_dir,
                "pipeline_version": found,
                "source_pdf": source if source.is_file() else None,
            }
        )
    return stale
