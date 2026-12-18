"""SQLite schema: documents, sections, blocks, chunks, FTS5, sqlite-vec vectors and embedding cache."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

import sqlite_vec

from gwdocs.config import index_path

SCHEMA_VERSION = 1
# How content is derived at index time (format 2: compacted tables, one vector per window of a chunk).
# An index in another format is refused until `gwdocs reindex` rebuilds it.
INDEX_FORMAT = 2
VEC_TABLE = "chunk_vectors"
VEC_MAP = "chunk_vector_map"
REINDEX_PENDING = "reindex_pending"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    version_key TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    document_name TEXT NOT NULL,
    release TEXT,
    revision TEXT,
    source_sha256 TEXT,
    products TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'current' CHECK (status IN ('current', 'superseded')),
    path TEXT NOT NULL,
    ingested_at TEXT,
    manifest TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS documents_doc ON documents(doc_id, status);
CREATE TABLE IF NOT EXISTS sections (
    section_id TEXT PRIMARY KEY,
    version_key TEXT NOT NULL REFERENCES documents(version_key) ON DELETE CASCADE,
    path TEXT NOT NULL,
    title TEXT NOT NULL,
    depth INTEGER NOT NULL,
    page_start INTEGER NOT NULL,
    page_end INTEGER NOT NULL,
    ord INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sections_version ON sections(version_key, ord);
CREATE TABLE IF NOT EXISTS blocks (
    block_id TEXT NOT NULL,
    version_key TEXT NOT NULL REFERENCES documents(version_key) ON DELETE CASCADE,
    ord INTEGER NOT NULL,
    page INTEGER NOT NULL,
    kind TEXT NOT NULL,
    section_id TEXT NOT NULL REFERENCES sections(section_id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    PRIMARY KEY (version_key, ord)
);
CREATE INDEX IF NOT EXISTS blocks_section ON blocks(section_id, ord);
CREATE INDEX IF NOT EXISTS blocks_page ON blocks(version_key, page, ord);
-- `id` is the stable integer key shared with the FTS and vector tables.
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    chunk_id TEXT NOT NULL UNIQUE,
    version_key TEXT NOT NULL REFERENCES documents(version_key) ON DELETE CASCADE,
    section_id TEXT NOT NULL REFERENCES sections(section_id) ON DELETE CASCADE,
    page_start INTEGER NOT NULL,
    page_end INTEGER NOT NULL,
    kinds TEXT NOT NULL,
    text TEXT NOT NULL,
    text_sha256 TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_version ON chunks(version_key);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    context, text, aux,
    content='', contentless_delete=1,
    tokenize="unicode61 remove_diacritics 2 tokenchars '_'"
);
CREATE TABLE IF NOT EXISTS embedding_cache (
    key TEXT PRIMARY KEY,
    vector BLOB NOT NULL
);
"""


class SearchIndexError(RuntimeError):
    """Base class for index problems that need user action."""


class SchemaVersionError(SearchIndexError):
    pass


class EmbeddingModelMismatch(SearchIndexError):
    pass


class IndexFormatError(SearchIndexError):
    pass


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(path) if path else index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Autocommit mode: writes are grouped explicitly with `transaction()`.
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.enable_load_extension(True)
        try:
            sqlite_vec.load(conn)
        finally:
            conn.enable_load_extension(False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
    except BaseException:
        conn.close()
        raise
    return conn


def open_index(path: Path | str | None = None) -> sqlite3.Connection:
    """Open (creating if needed) the index database at `path` or `config.index_path()`."""
    conn = connect(path)
    try:
        with transaction(conn):
            _create(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _create(conn: sqlite3.Connection) -> None:
    for statement in _statements(SCHEMA):
        conn.execute(statement)
    version = get_meta(conn, "schema_version")
    if version is None:
        set_meta(conn, "schema_version", SCHEMA_VERSION)
    elif int(version) != SCHEMA_VERSION:
        raise SchemaVersionError(f"index schema v{version} != expected v{SCHEMA_VERSION}; rebuild the index")
    # An index without a format is new, or was built before formats existed (v1) if it holds content.
    if get_meta(conn, "index_format") is None and not vectors_ready(conn):
        if conn.execute("SELECT 1 FROM chunks LIMIT 1").fetchone() is None:
            set_meta(conn, "index_format", INDEX_FORMAT)


def _statements(script: str) -> list[str]:
    # executescript() would commit implicitly, so statements run one by one inside the transaction.
    lines = [line for line in script.splitlines() if not line.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


@contextmanager
def transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))


def delete_meta(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM meta WHERE key = ?", (key,))


def check_format(conn: sqlite3.Connection, *, allow_pending: bool = False) -> None:
    """Raise unless the index is in INDEX_FORMAT; `allow_pending` accepts an upgrade still re-indexing."""
    found = get_meta(conn, "index_format") or "1"
    if int(found) != INDEX_FORMAT:
        raise IndexFormatError(f"the index is in format v{found} but this gwdocs needs v{INDEX_FORMAT}; run `gwdocs reindex` to upgrade it")
    if not allow_pending and get_meta(conn, REINDEX_PENDING):
        raise IndexFormatError(f"the upgrade to index format v{INDEX_FORMAT} did not finish; run `gwdocs reindex` to complete it")


def vectors_ready(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (VEC_TABLE,)).fetchone() is not None


def check_model(conn: sqlite3.Connection, model_id: str, dim: int) -> None:
    """Raise if the index vectors were built with a different embedding model or dimension."""
    stored_model, stored_dim = get_meta(conn, "embed_model"), get_meta(conn, "embed_dim")
    if stored_model is None:
        return
    if stored_model != model_id or int(stored_dim) != dim:
        raise EmbeddingModelMismatch(
            f"index vectors were built with {stored_model} (dim {stored_dim}) but the configured model is {model_id} (dim {dim}); run a reindex to rebuild the vectors"
        )


def create_vectors(conn: sqlite3.Connection, model_id: str, dim: int) -> None:
    """(Re)create the vector storage for `model_id`; call inside a transaction.

    A chunk has one vector per embedded window: `VEC_MAP` gives the chunk of every vector rowid.
    """
    conn.execute(f"DROP TABLE IF EXISTS {VEC_MAP}")
    conn.execute(f"DROP TABLE IF EXISTS {VEC_TABLE}")
    conn.execute(f"CREATE VIRTUAL TABLE {VEC_TABLE} USING vec0(embedding float[{int(dim)}] distance_metric=cosine)")
    conn.execute(f"CREATE TABLE {VEC_MAP} (vector_rowid INTEGER PRIMARY KEY, chunk_rowid INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE)")
    conn.execute(f"CREATE INDEX {VEC_MAP}_chunk ON {VEC_MAP}(chunk_rowid)")
    set_meta(conn, "embed_model", model_id)
    set_meta(conn, "embed_dim", int(dim))
