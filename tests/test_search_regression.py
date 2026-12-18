"""Ranking regression over the real library: every query in `<library>/eval_queries.json` must keep finding
its expected section or text at rank 1 (or at the case's `max_rank`). The queries quote licensed content, so
the file is never committed and the test skips without it or without a built index."""

import json
from contextlib import closing

import pytest

from gwdocs.config import index_path, library_dir
from gwdocs.index import SentenceTransformerEmbedder, search
from gwdocs.index.schema import check_format, connect

pytestmark = pytest.mark.slow


def rank_of(hits, expect: str) -> int | None:
    needle = expect.casefold()
    return next(
        (i for i, hit in enumerate(hits, start=1) if needle in " > ".join(hit.section_path).casefold() or needle in hit.text.casefold()),
        None,
    )


def test_eval_queries_keep_their_rank():
    queries, index = library_dir() / "eval_queries.json", index_path()
    if not queries.is_file() or not index.is_file():
        pytest.skip(f"needs {queries} and {index}")
    cases = json.loads(queries.read_text(encoding="utf-8"))
    embedder = SentenceTransformerEmbedder()
    failures = []
    with closing(connect(index)) as conn:
        check_format(conn)
        for case in cases:
            hits = search(conn, case["query"], embedder, release=case.get("release"), limit=10)
            rank, allowed = rank_of(hits, case["expect"]), case.get("max_rank", 1)
            if rank is None or rank > allowed:
                failures.append(f"{case['query'][:60]!r}: rank {rank or 'miss'} > {allowed}")
    assert cases and not failures, "\n".join(failures)
