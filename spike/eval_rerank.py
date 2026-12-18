"""Reranker trial: does a cross-encoder over the fused hybrid candidates rank the expected chunk higher?

Usage: python spike/eval_rerank.py [candidates] [model ...]
Defaults: 50 candidates; models cross-encoder/ms-marco-MiniLM-L-6-v2 and BAAI/bge-reranker-base, loaded from
spike/out/rerank/models/<org>__<name>/ when that directory exists (files fetched with curl), else by Hub id.
Eval files (both under the library): eval_queries.json ({"query", "expect", "release"?}, target = any hit whose
section path or text contains `expect`, as spike/eval_search.py) and eval_long_queries.json ({"query", "part",
"section_id", "needle"}, target = a hit of that section containing `needle`, as spike/eval_long_ranks.py).

Per case it ranks the target in
  - base:   the order `search()` returns today (RRF of the lexical and semantic legs plus the identifier bonus),
  - rerank: the cross-encoder score of (query, embed_input(document name, section path, chunk text)),
  - blend:  RRF (k=60) of the base order and the rerank order.
Also prints how many tokens the target pair has for the model and whether `needle` falls past its window.
Results (ranks, ids, timings, query prefixes only) go to spike/out/rerank/results.json. Never prints chunk text.
The index is opened without creating or migrating anything.
"""

import json
import sys
import time
from contextlib import closing
from pathlib import Path

from gwdocs.config import index_path, library_dir
from gwdocs.index import SentenceTransformerEmbedder, search
from gwdocs.index.schema import check_format, connect
from gwdocs.index.search import rrf
from gwdocs.index.text import embed_input

MODELS = ["cross-encoder/ms-marco-MiniLM-L-6-v2", "BAAI/bge-reranker-base"]
HEAD = 20
WEAK = ("compare versions", "acord", "graph schema")
OUT = Path(__file__).parent / "out" / "rerank"


def model_source(model_id: str) -> str:
    local = OUT / "models" / model_id.replace("/", "__")
    return str(local) if local.is_dir() else model_id


def matcher(case):
    if "expect" in case:
        needle = case["expect"].casefold()
        return lambda h: needle in " > ".join(h.section_path).casefold() or needle in h.text.casefold()
    return lambda h: h.section_id == case["section_id"] and case["needle"] in h.text


def rank(order: list[int], hits, match) -> int | None:
    return next((pos for pos, i in enumerate(order, start=1) if match(hits[i])), None)


def metrics(ranks: list) -> str:
    n = len(ranks)
    at = lambda k: sum(r is not None and r <= k for r in ranks)  # noqa: E731
    mrr = sum(1.0 / r for r in ranks if r) / n
    return f"hit@1 {at(1):2}/{n}  hit@3 {at(3):2}/{n}  hit@8 {at(8):2}/{n}  MRR {mrr:.3f}"


def fmt(value) -> str:
    return "-" if value is None else f"#{value}"


def load_cases(conn, embedder, candidates: int) -> dict[str, list[dict]]:
    sets = {}
    for name in ("eval_queries.json", "eval_long_queries.json"):
        cases = json.loads((library_dir() / name).read_text(encoding="utf-8"))
        rows = []
        for case in cases:
            start = time.perf_counter()
            hits = search(conn, case["query"], embedder, release=case.get("release"), limit=candidates)
            match = matcher(case)
            rows.append(
                {
                    "case": case,
                    "hits": hits,
                    "match": match,
                    "search_s": time.perf_counter() - start,
                    "base": rank(list(range(len(hits))), hits, match),
                    "weak": any(w in case["query"].casefold() for w in WEAK) and "needle" in case,
                }
            )
        sets[name] = rows
    return sets


def target_window(model, row, inputs: list[str]) -> tuple[int | None, bool | None]:
    """Token count of the (query, target) pair and whether the long-case needle lies past the model window."""
    order = list(range(len(row["hits"])))
    pos = rank(order, row["hits"], row["match"])
    if pos is None:
        return None, None
    tokenizer, query, doc = model.tokenizer, row["case"]["query"], inputs[pos - 1]
    tokens = len(tokenizer(query, doc, truncation=False)["input_ids"])
    needle = row["case"].get("needle")
    if not needle or needle not in doc:
        return tokens, None
    upto = doc[: doc.index(needle) + len(needle)]
    return tokens, len(tokenizer(query, upto, truncation=False)["input_ids"]) > model_window(model)


def model_window(model) -> int:
    return int(getattr(model, "max_seq_length", None) or model.tokenizer.model_max_length)


def run_model(model_id: str, sets: dict) -> dict:
    from sentence_transformers import CrossEncoder

    start = time.perf_counter()
    model = CrossEncoder(model_source(model_id), device="cpu")
    load_s = time.perf_counter() - start
    model.predict([("warm up", "warm up")])
    window = model_window(model)
    print(f"\n=== {model_id}  (load {load_s:.1f}s, window {window} tokens, CPU)")
    report = {"model": model_id, "load_s": round(load_s, 2), "window": window, "files": {}}
    for name, rows in sets.items():
        print(f"\n--- {name}")
        print(f"{'#':>2} {'part':4} {'base':>5} {'rerank':>6} {'blend':>5} {'ms':>6} {'tokens':>6} {'cut':>4} {'long':>4}  query")
        ranks = {"base": [], "rerank": [], "blend": [], f"rerank{HEAD}": [], f"blend{HEAD}": []}
        latencies, out_rows, long_candidates = [], [], 0
        for i, row in enumerate(rows):
            hits = row["hits"]
            inputs = [embed_input(h.document_name, h.section_path, h.text) for h in hits]
            pairs = [(row["case"]["query"], text) for text in inputs]
            start = time.perf_counter()
            scores = model.predict(pairs, batch_size=16, show_progress_bar=False) if pairs else []
            latency = time.perf_counter() - start
            latencies.append(latency)
            reranked = sorted(range(len(hits)), key=lambda j: (-float(scores[j]), j))
            fused = rrf([list(range(len(hits))), reranked])
            blended = sorted(range(len(hits)), key=lambda j: (-fused[j], j))
            r_rank, b_rank = rank(reranked, hits, row["match"]), rank(blended, hits, row["match"])
            head = list(range(min(HEAD, len(hits))))
            head_reranked = sorted(head, key=lambda j: (-float(scores[j]), j))
            head_fused = rrf([head, head_reranked])
            tail = list(range(len(head), len(hits)))
            ranks[f"rerank{HEAD}"].append(rank(head_reranked + tail, hits, row["match"]))
            ranks[f"blend{HEAD}"].append(rank(sorted(head, key=lambda j: (-head_fused[j], j)) + tail, hits, row["match"]))
            long_candidates += sum(len(model.tokenizer(row["case"]["query"], text, truncation=False)["input_ids"]) > window for text in inputs)
            tokens, cut = target_window(model, row, inputs)
            base = row["base"]
            for key, value in (("base", base), ("rerank", r_rank), ("blend", b_rank)):
                ranks[key].append(value)
            worse = [k for k, v in (("rerank", r_rank), ("blend", b_rank)) if base is not None and (v is None or v > base)]
            flag = ("*" if row["weak"] else " ") + ("v" if worse else " ")
            print(
                f"{i:2} {row['case'].get('part', '-'):4} {fmt(base):>5} {fmt(r_rank):>6} {fmt(b_rank):>5}"
                f" {latency * 1000:6.0f} {tokens if tokens is not None else '-':>6}"
                f" {'-' if cut is None else ('yes' if cut else 'no'):>4} {'':>2}{flag}  {row['case']['query'][:60]}"
            )
            out_rows.append(
                {
                    "i": i,
                    "query60": row["case"]["query"][:60],
                    "part": row["case"].get("part"),
                    "candidates": len(hits),
                    "base": base,
                    "rerank": r_rank,
                    "blend": b_rank,
                    "rerank_ms": round(latency * 1000, 1),
                    "target_tokens": tokens,
                    "needle_past_window": cut,
                    "weak": row["weak"],
                    "worse": worse,
                    "top_ids": {
                        "base": hits[0].chunk_id if hits else None,
                        "rerank": hits[reranked[0]].chunk_id if hits else None,
                        "blend": hits[blended[0]].chunk_id if hits else None,
                    },
                }
            )
        total = sum(len(row["hits"]) for row in rows)
        print(f"base   {metrics(ranks['base'])}")
        print(f"rerank {metrics(ranks['rerank'])}")
        print(f"blend  {metrics(ranks['blend'])}")
        print(f"rerank{HEAD} {metrics(ranks[f'rerank{HEAD}'])}  (only the first {HEAD} base candidates reordered)")
        print(f"blend{HEAD}  {metrics(ranks[f'blend{HEAD}'])}")
        print(f"rerank latency mean {1000 * sum(latencies) / len(latencies):.0f} ms  max {1000 * max(latencies):.0f} ms  (candidates {total}, over window {long_candidates})")
        report["files"][name] = {
            "metrics": {k: metrics(v) for k, v in ranks.items()},
            "latency_ms": {"mean": round(1000 * sum(latencies) / len(latencies), 1), "max": round(1000 * max(latencies), 1)},
            "candidates": total,
            "over_window": long_candidates,
            "rows": out_rows,
        }
    return report


def main() -> None:
    candidates = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    models = sys.argv[2:] or MODELS
    embedder = SentenceTransformerEmbedder()
    with closing(connect(index_path())) as conn:
        check_format(conn)
        start = time.perf_counter()
        sets = load_cases(conn, embedder, candidates)
        print(f"baseline search for {sum(map(len, sets.values()))} queries, top {candidates}: {time.perf_counter() - start:.1f}s")
    reports = []
    for model_id in models:
        try:
            reports.append(run_model(model_id, sets))
        except Exception as error:  # a failed download must not stop the other model
            print(f"\n=== {model_id}: FAILED {type(error).__name__}: {str(error)[:300]}")
            reports.append({"model": model_id, "error": f"{type(error).__name__}: {str(error)[:300]}"})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"results_top{candidates}.json").write_text(json.dumps(reports, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
