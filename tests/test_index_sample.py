"""Hybrid search with the real embedding model over probe pages of the licensed sample PDF."""
import time
from pathlib import Path

import pytest

from gwdocs.index import SentenceTransformerEmbedder, index_version, open_index, search
from gwdocs.ingest import ingest_pdf

pytestmark = [pytest.mark.sample_pdf, pytest.mark.slow]


@pytest.fixture(scope="module")
def indexed(sample_pdf, tmp_path_factory):
    root: Path = tmp_path_factory.mktemp("sample_index")
    version_dir = ingest_pdf(sample_pdf, root / "library", pages=[37, 55])
    embedder = SentenceTransformerEmbedder()
    started = time.perf_counter()
    dim = embedder.dim
    loaded = time.perf_counter()
    conn = open_index(root / "index.sqlite")
    stats = index_version(conn, version_dir, embedder)
    elapsed = time.perf_counter() - loaded
    print(
        f"\n[{embedder.model_id}] dim={dim} load={loaded - started:.1f}s "
        f"chunks={stats['chunks']} embed+index={elapsed:.1f}s ({stats['chunks'] / elapsed:.1f} chunks/s)"
    )
    yield conn, embedder
    conn.close()


def test_identifier_query_finds_build_gradle_settings_table(indexed):
    conn, embedder = indexed
    top = search(conn, "allowOverwrite", embedder)[0]
    assert "allowOverwrite(" in top.text
    assert "Enables or disables overwriting of previously generated code" in top.text
    assert "| " in top.text and "specCopy(" in top.text


def test_semantic_query_finds_route_builder_code(indexed):
    conn, embedder = indexed
    hits = search(conn, "how to define a Camel route with RouteBuilder", embedder)[:3]
    assert any("RouteBuilder" in h.text and 'from("file:src/data?noop=true")' in h.text for h in hits)
