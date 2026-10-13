"""Index ingested document versions: sections, blocks, chunks, FTS rows and cached embeddings."""
import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path

import sqlite_vec

from gwdocs.index.chunking import chunk_blocks
from gwdocs.index.embed import Embedder
from gwdocs.index.schema import VEC_TABLE, check_model, create_vectors, transaction, vectors_ready
from gwdocs.index.text import embed_input, expand_identifiers
from gwdocs.index.versions import recompute_statuses

EMBED_BATCH = 256


def _log(message: str) -> None:
    print(f"[gwdocs.index] {message}", file=sys.stderr, flush=True)


def section_id(version_key: str, path) -> str:
    return hashlib.sha1(f"{version_key}\n{' > '.join(path)}".encode("utf-8")).hexdigest()[:16]


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_version(version_dir: Path) -> tuple[dict, list[dict]]:
    manifest = json.loads((version_dir / "manifest.json").read_text(encoding="utf-8"))
    lines = (version_dir / "blocks.jsonl").read_text(encoding="utf-8").splitlines()
    return manifest, [json.loads(line) for line in lines if line.strip()]


def _sections(version_key: str, blocks: list[dict]) -> dict[tuple, dict]:
    """One section per distinct section_path, ordered by first appearance."""
    sections: dict[tuple, dict] = {}
    for block in blocks:
        path = tuple(block["section_path"])
        section = sections.get(path)
        if section is None:
            sections[path] = {"id": section_id(version_key, path), "ord": len(sections), "start": block["page"], "end": block["page"]}
        else:
            section["start"], section["end"] = min(section["start"], block["page"]), max(section["end"], block["page"])
    return sections


def embed_cached(conn: sqlite3.Connection, embedder: Embedder, inputs: list[str]) -> tuple[list[bytes], dict[str, bytes]]:
    """Serialized vectors for `inputs`, embedding only texts missing from the cache.

    Returns the vectors and the new cache entries, which the caller writes in its transaction.
    """
    keys = [_sha256(f"{embedder.model_id}\n{text}") for text in inputs]
    known: dict[str, bytes] = {}
    unique = list(dict.fromkeys(keys))
    for i in range(0, len(unique), 500):
        batch = unique[i : i + 500]
        rows = conn.execute("SELECT key, vector FROM embedding_cache WHERE key IN (SELECT value FROM json_each(?))", (json.dumps(batch),))
        known.update((key, vector) for key, vector in rows)
    missing = {key: text for key, text in zip(keys, inputs) if key not in known}
    fresh: dict[str, bytes] = {}
    pending = list(missing.items())
    for i in range(0, len(pending), EMBED_BATCH):
        batch = pending[i : i + EMBED_BATCH]
        vectors = embedder.embed_documents([text for _, text in batch])
        fresh.update((key, sqlite_vec.serialize_float32(vector)) for (key, _), vector in zip(batch, vectors))
    known.update(fresh)
    return [known[key] for key in keys], fresh


def _store_cache(conn: sqlite3.Connection, entries: dict[str, bytes]) -> None:
    conn.executemany("INSERT OR IGNORE INTO embedding_cache(key, vector) VALUES (?, ?)", entries.items())


def _ensure_vectors(conn: sqlite3.Connection, embedder: Embedder) -> None:
    check_model(conn, embedder.model_id, embedder.dim)
    if not vectors_ready(conn):
        create_vectors(conn, embedder.model_id, embedder.dim)


def _delete_version(conn: sqlite3.Connection, version_key: str) -> None:
    ids = [(row[0],) for row in conn.execute("SELECT id FROM chunks WHERE version_key = ?", (version_key,))]
    conn.executemany("DELETE FROM chunks_fts WHERE rowid = ?", ids)
    if vectors_ready(conn):
        conn.executemany(f"DELETE FROM {VEC_TABLE} WHERE chunk_rowid = ?", ids)
    conn.execute("DELETE FROM documents WHERE version_key = ?", (version_key,))


def index_version(conn: sqlite3.Connection, version_dir, embedder: Embedder) -> dict:
    """Index one `<library>/<doc_id>/<version_id>/` directory, replacing any previous rows for it.

    Afterwards the newest version of the document (see `versions.version_rank`) is the current one.
    """
    started = time.perf_counter()
    version_dir = Path(version_dir).resolve()
    manifest, blocks = load_version(version_dir)
    version_key = f"{manifest['doc_id']}/{manifest['version_id']}"
    name = manifest["document_name"]
    sections = _sections(version_key, blocks)
    chunks = chunk_blocks(blocks)
    inputs = [embed_input(name, chunk.section_path, chunk.text) for chunk in chunks]

    check_model(conn, embedder.model_id, embedder.dim)
    vectors, fresh = embed_cached(conn, embedder, inputs)

    with transaction(conn):
        _ensure_vectors(conn, embedder)
        previous = conn.execute("SELECT products FROM documents WHERE version_key = ?", (version_key,)).fetchone()
        _delete_version(conn, version_key)
        # The manifest owns the product tags; a manifest without the key keeps the indexed ones.
        products = manifest["products"] if "products" in manifest else (json.loads(previous["products"]) if previous else [])
        conn.execute(
            "INSERT INTO documents(version_key, doc_id, version_id, document_name, release, revision, source_sha256,"
            " products, status, path, ingested_at, manifest) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                version_key, manifest["doc_id"], manifest["version_id"], name, manifest.get("release"),
                manifest.get("revision"), manifest.get("source_sha256"), json.dumps(products), "superseded",
                str(version_dir), manifest.get("ingested_at"), json.dumps(manifest, ensure_ascii=False),
            ),
        )
        conn.executemany(
            "INSERT INTO sections(section_id, version_key, path, title, depth, page_start, page_end, ord) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (s["id"], version_key, json.dumps(list(path), ensure_ascii=False), path[-1] if path else "", len(path), s["start"], s["end"], s["ord"])
                for path, s in sections.items()
            ],
        )
        conn.executemany(
            "INSERT INTO blocks(block_id, version_key, ord, page, kind, section_id, text) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (b.get("id") or str(i), version_key, i, b["page"], b["kind"], sections[tuple(b["section_path"])]["id"], b["text"])
                for i, b in enumerate(blocks)
            ],
        )
        per_section: dict[str, int] = {}
        for chunk, vector in zip(chunks, vectors):
            sid = sections[chunk.section_path]["id"]
            n = per_section[sid] = per_section.get(sid, -1) + 1
            chunk_id = hashlib.sha1(f"{version_key}\n{sid}\n{n}".encode("utf-8")).hexdigest()[:16]
            rowid = conn.execute(
                "INSERT INTO chunks(chunk_id, version_key, section_id, page_start, page_end, kinds, text, text_sha256)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (chunk_id, version_key, sid, chunk.page_start, chunk.page_end, json.dumps(chunk.kinds), chunk.text, _sha256(chunk.text)),
            ).lastrowid
            context = " > ".join([name, *chunk.section_path])
            conn.execute(
                "INSERT INTO chunks_fts(rowid, context, text, aux) VALUES (?, ?, ?, ?)",
                (rowid, context, chunk.text, expand_identifiers(chunk.text)),
            )
            conn.execute(f"INSERT INTO {VEC_TABLE}(chunk_rowid, embedding) VALUES (?, ?)", (rowid, vector))
        _store_cache(conn, fresh)
        recompute_statuses(conn, manifest["doc_id"])

    stats = {"version_key": version_key, "chunks": len(chunks), "embedded": len(fresh), "cached": len(chunks) - len(fresh)}
    _log(f"{version_key}: {stats['chunks']} chunks ({stats['embedded']} embedded) in {time.perf_counter() - started:.1f}s")
    return stats


def update_metadata(conn: sqlite3.Connection, version_dir, manifest: dict) -> bool:
    """Refresh an indexed version's manifest, products and path without touching its content rows."""
    version_key = f"{manifest['doc_id']}/{manifest['version_id']}"
    with transaction(conn):
        row = conn.execute("SELECT products FROM documents WHERE version_key = ?", (version_key,)).fetchone()
        if row is None:
            return False
        products = manifest["products"] if "products" in manifest else json.loads(row["products"])
        conn.execute(
            "UPDATE documents SET products = ?, path = ?, ingested_at = ?, manifest = ? WHERE version_key = ?",
            (json.dumps(products), str(Path(version_dir).resolve()), manifest.get("ingested_at"),
             json.dumps(manifest, ensure_ascii=False), version_key),
        )
        recompute_statuses(conn, manifest["doc_id"])
    return True


def remove_version(conn: sqlite3.Connection, version_key: str) -> bool:
    """Delete a version and all its rows, promoting the next newest; returns False when it was not indexed."""
    with transaction(conn):
        row = conn.execute("SELECT doc_id FROM documents WHERE version_key = ?", (version_key,)).fetchone()
        _delete_version(conn, version_key)
        if row is not None:
            recompute_statuses(conn, row["doc_id"])
    return row is not None


def rebuild_vectors(conn: sqlite3.Connection, embedder: Embedder) -> int:
    """Recreate every chunk vector with `embedder` (e.g. after changing the model); returns the chunk count."""
    rows = conn.execute(
        "SELECT c.id, c.text, d.document_name, s.path FROM chunks c"
        " JOIN documents d ON d.version_key = c.version_key JOIN sections s ON s.section_id = c.section_id ORDER BY c.id"
    ).fetchall()
    inputs = [embed_input(row["document_name"], json.loads(row["path"]), row["text"]) for row in rows]
    vectors, fresh = embed_cached(conn, embedder, inputs)
    with transaction(conn):
        create_vectors(conn, embedder.model_id, embedder.dim)
        conn.executemany(f"INSERT INTO {VEC_TABLE}(chunk_rowid, embedding) VALUES (?, ?)", [(row["id"], v) for row, v in zip(rows, vectors)])
        _store_cache(conn, fresh)
    return len(rows)
