"""Search quality check: for each query, is a hit whose section path or text matches `expect` in the top K?

Usage: python spike/eval_search.py <queries.json> [k]
queries.json: [{"query": "...", "expect": "substring of section path or chunk text", "release": optional}]
Prints one line per query (rank found or MISS) plus hit@1 / hit@K; never prints chunk text.
"""
import json
import sys
import time
from contextlib import closing

from gwdocs.config import index_path
from gwdocs.index import open_index, search
from gwdocs.index.embed import SentenceTransformerEmbedder

cases = json.loads(open(sys.argv[1], encoding="utf-8").read())
k = int(sys.argv[2]) if len(sys.argv) > 2 else 3
embedder = SentenceTransformerEmbedder()
hit1 = hitk = 0
with closing(open_index(index_path())) as conn:
    for case in cases:
        start = time.time()
        hits = search(conn, case["query"], embedder, release=case.get("release"), limit=10)
        needle = case["expect"].casefold()
        rank = next((i + 1 for i, h in enumerate(hits)
                     if needle in " > ".join(h.section_path).casefold() or needle in h.text.casefold()), None)
        hit1 += rank == 1
        hitk += rank is not None and rank <= k
        top = " > ".join(hits[0].section_path[-2:]) if hits else "-"
        print(f"{'MISS' if rank is None or rank > k else f'#{rank}':>5}  {time.time() - start:5.2f}s  {case['query'][:60]:<60}  top: {top[:70]}")
print(f"hit@1 {hit1}/{len(cases)}  hit@{k} {hitk}/{len(cases)}")
