"""Long-chunk truncation check: where does a target chunk rank for queries about its head vs its tail?

Usage: python spike/eval_long_chunks.py <queries.json>
queries.json: [{"chunk_id": "...", "part": "head|tail", "query": "..."}]

Per query it prints the target's rank in hybrid search, in the lexical (FTS) leg and in the semantic leg
as indexed today, plus the semantic rank it would get if the chunk were embedded
  - compact: table separators and column padding collapsed before embedding (still one vector), or
  - windows: compact text split into overlapping windows, each prefixed with the document name and section
    path like the index does (`embed_input`), best window wins.
Simulated ranks compare the new similarity against the current vectors of every other chunk, so they are
an approximation (other chunks would change too). Never prints chunk text.
"""

import json
import re
import sys
from contextlib import closing

import numpy as np
import sqlite_vec

from gwdocs.config import index_path
from gwdocs.index import open_index, search
from gwdocs.index.embed import SentenceTransformerEmbedder
from gwdocs.index.schema import VEC_TABLE
from gwdocs.index.search import _filters, _lexical
from gwdocs.index.text import embed_input

WINDOW, STRIDE, NEIGHBORS = 510, 400, 4000


def compact(text: str) -> str:
    return re.sub(r"[ \t]{2,}", " ", re.sub(r"-{3,}", "---", text))


def windows(tokenizer, text: str, size: int) -> list[str]:
    offsets = tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)["offset_mapping"]
    if len(offsets) <= size:
        return [text]
    stride = max(1, size * STRIDE // WINDOW)
    starts = range(0, max(1, len(offsets) - size + stride), stride)
    return [text[offsets[s][0] : offsets[min(s + size, len(offsets)) - 1][1]] for s in starts]


def rank_of(sim: float, neighbor_sims: list[float]) -> str:
    better = sum(s > sim for s in neighbor_sims)
    return f"#{better + 1}" if better < len(neighbor_sims) else f">{NEIGHBORS}"


def fmt(rank) -> str:
    return "-" if rank is None else (rank if isinstance(rank, str) else f"#{rank}")


cases = json.loads(open(sys.argv[1], encoding="utf-8").read())
embedder = SentenceTransformerEmbedder()
tokenizer = embedder.model.tokenizer
print(f"{'part':4}  {'hybrid':>6} {'lex':>5} {'sem':>6} | {'compact':>7} {'windows':>7}  tokens  query")
with closing(open_index(index_path())) as conn:
    clauses, params = _filters(None, None, None, False)
    for case in cases:
        row = conn.execute(
            "SELECT c.id, c.text, s.path, d.document_name FROM chunks c JOIN sections s ON s.section_id = c.section_id"
            " JOIN documents d ON d.version_key = c.version_key WHERE c.chunk_id = ?",
            (case["chunk_id"],),
        ).fetchone()
        rowid, text = row["id"], row["text"]
        name, path = row["document_name"], json.loads(row["path"])
        query = case["query"]
        hits = search(conn, query, embedder, limit=50)
        hybrid = next((i + 1 for i, h in enumerate(hits) if h.chunk_id == case["chunk_id"]), None)
        lexical = _lexical(conn, query, clauses, params)
        lex = lexical.index(rowid) + 1 if rowid in lexical else None

        q = np.array(embedder.embed_query(query), dtype=np.float32)
        knn = conn.execute(
            f"SELECT chunk_rowid, distance FROM {VEC_TABLE} WHERE embedding MATCH ? AND k = ? ORDER BY distance",
            (sqlite_vec.serialize_float32(q.tolist()), NEIGHBORS),
        ).fetchall()
        others = [1.0 - r["distance"] for r in knn if r["chunk_rowid"] != rowid]
        current = next((i + 1 for i, r in enumerate(knn) if r["chunk_rowid"] == rowid), f">{NEIGHBORS}")

        packed = compact(text)
        one = np.array(embedder.embed_documents([embed_input(name, path, packed)])[0], dtype=np.float32)
        # Leave room for the context header in every window.
        header = len(tokenizer(embed_input(name, path, ""), add_special_tokens=False)["input_ids"])
        parts = np.array(embedder.embed_documents([embed_input(name, path, w) for w in windows(tokenizer, packed, WINDOW - header)]), dtype=np.float32)
        tokens = len(tokenizer(packed, add_special_tokens=False)["input_ids"])
        print(
            f"{case['part']:4}  {fmt(hybrid):>6} {fmt(lex):>5} {fmt(current):>6} | "
            f"{rank_of(float(one @ q), others):>7} {rank_of(float((parts @ q).max()), others):>7}  {tokens:6}  {query[:70]}"
        )
