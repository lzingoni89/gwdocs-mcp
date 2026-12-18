"""Hybrid search: FTS5 bm25 and sqlite-vec KNN fused with Reciprocal Rank Fusion."""

import json
import sqlite3
from dataclasses import dataclass

import sqlite_vec

from gwdocs.index.embed import Embedder
from gwdocs.index.schema import VEC_MAP, VEC_TABLE, check_format, check_model, vectors_ready
from gwdocs.index.text import fts_query, identifier_terms

CANDIDATES = 50
# Windows of one chunk compete for KNN slots, so the semantic leg fetches more vectors than it keeps chunks.
KNN_NEIGHBOURS = CANDIDATES * 4
RRF_K = 60
# bm25 column weights for (context, text, aux): body and section context outrank identifier expansions.
BM25_WEIGHTS = (2.0, 1.0, 0.5)


@dataclass(frozen=True)
class Hit:
    chunk_id: str
    version_key: str
    document_name: str
    release: str | None
    section_id: str
    section_path: list[str]
    page_start: int
    page_end: int
    score: float
    text: str


def rrf(rankings: list[list], k: int = RRF_K) -> dict:
    """Reciprocal Rank Fusion: sum of 1 / (k + rank) over every ranking an item appears in (rank from 1)."""
    scores: dict = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return scores


def _filters(doc_id, release, product, include_superseded) -> tuple[list[str], list]:
    """WHERE clauses on the `documents d` alias shared by both search legs."""
    clauses, params = [], []
    if doc_id:
        clauses.append("d.doc_id = ?")
        params.append(doc_id)
    if release:
        clauses.append("d.release = ?")
        params.append(release)
    if product:
        clauses.append("EXISTS (SELECT 1 FROM json_each(d.products) WHERE value = ?)")
        params.append(product)
    if not include_superseded:
        clauses.append("d.status = 'current'")
    return clauses, params


def _lexical(conn: sqlite3.Connection, query: str, clauses: list[str], params: list) -> list[int]:
    where = "".join(f" AND {c}" for c in clauses)
    sql = (
        f"SELECT c.id FROM chunks_fts f JOIN chunks c ON c.id = f.rowid JOIN documents d ON d.version_key = c.version_key"
        f" WHERE chunks_fts MATCH ?{where} ORDER BY bm25(chunks_fts, ?, ?, ?) LIMIT ?"
    )
    for mode in ("and", "or"):
        expression = fts_query(query, mode)
        if expression is None:
            return []
        ids = [row[0] for row in conn.execute(sql, (expression, *params, *BM25_WEIGHTS, CANDIDATES))]
        if ids:
            return ids
    return []


def _semantic(conn: sqlite3.Connection, vector: list[float], clauses: list[str], params: list, restrict: bool) -> list[int]:
    """Chunk ids nearest to `vector`, each ranked by its best (closest) window."""
    knn = f"SELECT rowid, distance FROM {VEC_TABLE} WHERE embedding MATCH ? AND k = ?"
    args: list = [sqlite_vec.serialize_float32(vector), KNN_NEIGHBOURS]
    if restrict:
        knn += (
            f" AND rowid IN (SELECT m.vector_rowid FROM {VEC_MAP} m JOIN chunks c ON c.id = m.chunk_rowid"
            " JOIN documents d ON d.version_key = c.version_key WHERE " + " AND ".join(clauses) + ")"
        )
        args += params
    sql = f"SELECT m.chunk_rowid FROM ({knn}) v JOIN {VEC_MAP} m ON m.vector_rowid = v.rowid GROUP BY m.chunk_rowid ORDER BY min(v.distance), m.chunk_rowid LIMIT ?"
    return [row[0] for row in conn.execute(sql, [*args, CANDIDATES])]


def search(
    conn: sqlite3.Connection,
    query: str,
    embedder: Embedder,
    *,
    doc_id: str | None = None,
    release: str | None = None,
    product: str | None = None,
    include_superseded: bool = False,
    limit: int = 8,
) -> list[Hit]:
    """Hybrid search over current versions (unless `include_superseded`), best first.

    Chunks containing the query's compound identifiers (camelCase, dotted, snake_case) verbatim are
    ranked above all others, so exact lookups such as `allowOverwrite` surface their definition.
    """
    check_format(conn)
    clauses, params = _filters(doc_id, release, product, include_superseded)
    lexical = _lexical(conn, query, clauses, params)
    semantic: list[int] = []
    if vectors_ready(conn):
        check_model(conn, embedder.model_id, embedder.dim)
        # Restrict KNN to allowed chunks only when a filter actually excludes something.
        restrict = bool(doc_id or release or product) or (
            not include_superseded and conn.execute("SELECT 1 FROM documents WHERE status != 'current' LIMIT 1").fetchone() is not None
        )
        semantic = _semantic(conn, embedder.embed_query(query), clauses, params, restrict)
    scores = rrf([lexical, semantic])
    if not scores:
        return []

    rows = conn.execute(
        "SELECT c.id, c.chunk_id, c.version_key, d.document_name, d.release, c.section_id, s.path, c.page_start,"
        " c.page_end, c.text FROM chunks c JOIN documents d ON d.version_key = c.version_key"
        " JOIN sections s ON s.section_id = c.section_id WHERE c.id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(scores)),),
    ).fetchall()
    identifiers = [term.lower() for term in identifier_terms(query)]
    hits = []
    for row in rows:
        text = row["text"]
        exact = sum(term in text.lower() for term in identifiers)
        hits.append(
            Hit(
                chunk_id=row["chunk_id"],
                version_key=row["version_key"],
                document_name=row["document_name"],
                release=row["release"],
                section_id=row["section_id"],
                section_path=json.loads(row["path"]),
                page_start=row["page_start"],
                page_end=row["page_end"],
                score=exact + scores[row["id"]],
                text=text,
            )
        )
    hits.sort(key=lambda hit: hit.score, reverse=True)
    return hits[:limit]
