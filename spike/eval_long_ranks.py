"""Real ranks of target chunks for head/tail queries on the index in use (works on any index format).

Usage: python spike/eval_long_ranks.py <queries.json>
queries.json: [{"part", "query", "section_id", "needle"}]; the target is the chunk of that section whose text
contains `needle`, so it survives re-chunking (chunk ids change when tables are compacted).
Prints the target's rank in hybrid search (top 50), the lexical (FTS) leg and the semantic leg, plus how many
targets land in the top 3 / top 8 (the MCP default limit). Never prints chunk text.
"""
import json
import sys
from contextlib import closing

from gwdocs.config import index_path
from gwdocs.index import open_index, search
from gwdocs.index.embed import SentenceTransformerEmbedder
from gwdocs.index.search import _filters, _lexical, _semantic


def rank(ids: list, target):
    return ids.index(target) + 1 if target in ids else None


def fmt(value) -> str:
    return "-" if value is None else f"#{value}"


cases = json.loads(open(sys.argv[1], encoding="utf-8").read())
embedder = SentenceTransformerEmbedder()
totals: dict[str, list] = {}
print(f"{'part':4}  {'hybrid':>6} {'lex':>5} {'sem':>5}  query")
with closing(open_index(index_path())) as conn:
    clauses, params = _filters(None, None, None, False)
    for case in cases:
        rowid = next((r["id"] for r in conn.execute("SELECT id, text FROM chunks WHERE section_id = ? ORDER BY id",
                                                     (case["section_id"],)) if case["needle"] in r["text"]), None)
        hits = search(conn, case["query"], embedder, limit=50)
        hybrid = next((i + 1 for i, h in enumerate(hits)
                       if h.section_id == case["section_id"] and case["needle"] in h.text), None)
        lex = rank(_lexical(conn, case["query"], clauses, params), rowid)
        sem = rank(_semantic(conn, embedder.embed_query(case["query"]), clauses, params, False), rowid)
        totals.setdefault(case["part"], []).append(hybrid)
        print(f"{case['part']:4}  {fmt(hybrid):>6} {fmt(lex):>5} {fmt(sem):>5}  {case['query'][:70]}")
for part, ranks in totals.items():
    top3 = sum(r is not None and r <= 3 for r in ranks)
    top8 = sum(r is not None and r <= 8 for r in ranks)
    print(f"{part}: hybrid top3 {top3}/{len(ranks)}  top8 {top8}/{len(ranks)}")
